import os
import time
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot

import contact_mapping
from K2636B import K2636B
from PS import PS
from measurement_file import DATA_EXT, build_document, write_measurement

IDLE = "idle"
MEASUREMENTS = "measurements"
WAITING = "waiting"

MAX_POINTS = 100_000

# Минимальная пауза после ACK команды SET, прежде чем включить output.
# Таймер PreciseTimer: обычный coarse-таймер мог бы сработать раньше срока.
SETTLE_AFTER_SET_MS = 125


class Controller(QObject):
    """Состояние измерения, цикл развёртки, сохранение данных."""

    startDone = Signal()
    startFailed = Signal(str)
    pauseDone = Signal()
    resumeDone = Signal()
    stopDone = Signal(str)
    pointUpdated = Signal(float, float)
    progressUpdated = Signal(int)
    finished = Signal()
    shutdownDone = Signal()

    # Серия пар: снимок очереди/текущей пары и отдельное событие сохранения
    # пары. pairSaved не разблокирует GUI (в отличие от stopDone).
    seriesUpdated = Signal(object)
    pairSaved = Signal(str)
    seriesError = Signal(str)

    sig_next_point = Signal()

    startup = Signal()

    def __init__(self, k2636b: K2636B, ps: PS, parent=None,
                 clock_origin: float | None = None):
        super().__init__(parent)
        self.k = k2636b
        self.ps = ps

        self.state = IDLE
        self.channel = "A"

        self._params: dict = {}
        self._voltages: list[float] = []
        self._idx = 0
        self._u: list[float] = []
        self._i: list[float] = []
        self._token = 0
        self._clock_origin = time.monotonic() if clock_origin is None else clock_origin
        self._started_at: float | None = None

        self._series_active = False
        self._series_pairs: list[tuple] = []
        self._series_index = 0
        self._series_settling = False
        self._series_between = False
        self._series_pair_measuring = False
        self._series_last_path = ""
        self._settle_timer: QTimer | None = None

        self.sig_next_point.connect(self.next_point, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def initialize(self) -> None:
        """Открыть приборы (worker-поток)."""
        self.k.open()
        self.ps.connect()

    @Slot()
    def shutdown(self) -> None:
        """Завершение программы: снять напряжение, закрыть приборы."""
        if self.state in (MEASUREMENTS, WAITING):
            if self._series_active:
                self._stop_series()
            else:
                self._halt(save=True)
        try:
            self.k.set_output_A(False)
            self.k.set_output_B(False)
            self.k.set_voltage_A(0.0)
            self.k.set_voltage_B(0.0)
        except Exception as e:
            print(f"# controller: ошибка снятия напряжения при выходе: {e}")
        self.k.close()
        self.ps.release()
        self.ps.close()
        self.shutdownDone.emit()

    @Slot(dict)
    def start(self, params: dict) -> None:
        """Команда «start»: проверка, коммутация, output=1, запуск цикла."""
        if self.state != IDLE:
            self.startFailed.emit("Измерение уже выполняется")
            return

        err = self._validate(params)
        if err is not None:
            self.startFailed.emit(err)
            return

        try:
            contact_a, contact_b = contact_mapping.normalize_pair(
                params["chipType"], params["contactA"], params["contactB"],
                legacy_16=True)
        except contact_mapping.ContactError as e:
            self.startFailed.emit(str(e))
            return
        # Снимок start хранит именно логическую пару чипа (без перестановки).
        params = dict(params)
        params["contactA"] = contact_a
        params["contactB"] = contact_b

        if not self.ps.set_contacts(contact_a, contact_b, params["chipType"]):
            self.startFailed.emit(
                "Зондовая станция не подтвердила коммутацию контактов "
                f"A={contact_mapping.format_contact('A', contact_a)}, "
                f"B={contact_mapping.format_contact('B', contact_b)}"
            )
            return

        self._set_i_max(params["i_max"])

        self._set_output(True)
        if not self._get_output():
            self._set_output(False)
            self.startFailed.emit("K2636B не подтвердил включение output")
            return

        self._params = params
        self._voltages = self._build_sweep(params["V1"], params["V2"], params["Vs"])
        self._idx = 0
        self._u, self._i = [], []
        self._started_at = time.monotonic() - self._clock_origin
        self.state = MEASUREMENTS
        self.startDone.emit()
        self.progressUpdated.emit(0)
        self.sig_next_point.emit()

    @Slot(dict)
    def start_series(self, params: dict) -> None:
        """Запуск серии: валидация всех пар, затем первый SET после output=0."""
        if self.state != IDLE or self._series_active:
            self.startFailed.emit("Измерение уже выполняется")
            return
        pairs = self._normalize_series_pairs(params)
        if pairs is None:
            return
        params = dict(params)
        params["contactA"], params["contactB"] = pairs[0]
        # Все пары уже проверены; параметры развёртки общие для серии.
        err = self._validate(params)
        if err is not None:
            self.startFailed.emit(err)
            return
        self._series_pairs = pairs
        self._series_index = 0
        self._series_active = True
        self._series_settling = False
        self._series_between = False
        self._series_pair_measuring = False
        self._series_last_path = ""
        self._params = params
        self._u, self._i = [], []
        self._idx = 0
        self._voltages = []

        # GUI блокируется сразу: 125 мс ожидания SET не должны оставлять
        # кнопку start доступной для повторного запуска.
        self.state = MEASUREMENTS
        self.startDone.emit()
        self.progressUpdated.emit(0)
        self._emit_series()
        self._begin_series_pair()

    def _normalize_series_pairs(self, params: dict) -> list[tuple] | None:
        """Нормализовать пары серии; None (с startFailed) при ошибке/дубликате."""
        raw = params.get("pairs")
        if not isinstance(raw, (list, tuple)) or not raw:
            self.startFailed.emit("Очередь серии пуста")
            return None
        chip = params.get("chipType")
        pairs, seen = [], set()
        for item in raw:
            try:
                a, b = item
                pair = contact_mapping.normalize_pair(
                    chip, a, b, legacy_16=True)
            except (TypeError, ValueError) as e:
                self.startFailed.emit(f"Недопустимая пара серии: {e}")
                return None
            if pair in seen:
                self.startFailed.emit(
                    "Пара серии повторяется: "
                    f"A={contact_mapping.format_contact('A', pair[0])}, "
                    f"B={contact_mapping.format_contact('B', pair[1])}")
                return None
            seen.add(pair)
            pairs.append(pair)
        return pairs

    @Slot(object)
    def set_series_pending(self, pending) -> None:
        """Заменить только ещё не измеренную часть очереди (на паузе)."""
        if not self._series_active or self.state != WAITING:
            self.seriesError.emit(
                "Очередь можно менять только на паузе во время серии")
            return
        fixed = self._series_pairs[:self._series_index + 1]
        allowed = set(fixed)
        chip = self._params.get("chipType")
        pairs, seen = [], set()
        try:
            items = list(pending)
        except TypeError:
            self.seriesError.emit("Некорректная очередь серии")
            return
        for item in items:
            try:
                a, b = item
                pair = contact_mapping.normalize_pair(
                    chip, a, b, legacy_16=True)
            except (TypeError, ValueError, contact_mapping.ContactError) as e:
                self.seriesError.emit(f"Недопустимая пара серии: {e}")
                return
            if pair in allowed:
                self.seriesError.emit(
                    "Текущую и уже выполненную пары менять нельзя")
                return
            if pair in seen:
                self.seriesError.emit("Пара серии повторяется")
                return
            seen.add(pair)
            pairs.append(pair)
        self._series_pairs = fixed + pairs

    def _emit_series(self) -> None:
        """Снимок серии для GUI: active/paused/current/completed/pending."""
        if self._series_active:
            index = self._series_index
            snapshot = {
                "active": True,
                "paused": self.state == WAITING,
                "settling": self._series_settling or self._series_between,
                "index": index,
                "total": len(self._series_pairs),
                "completed": list(self._series_pairs[:index]),
                "current": (self._series_pairs[index]
                            if index < len(self._series_pairs) else None),
                "pending": list(self._series_pairs[index + 1:]),
            }
        else:
            snapshot = {
                "active": False,
                "paused": False,
                "settling": False,
                "index": 0,
                "total": 0,
                "completed": [],
                "current": None,
                "pending": [],
            }
        self.seriesUpdated.emit(snapshot)

    @Slot()
    def pause(self) -> None:
        """Команда «pause»: остановить цикл, снять напряжение (output=0)."""
        if self.state != MEASUREMENTS:
            return
        self._token += 1
        self.state = WAITING
        if self._series_active:
            if self._settle_timer is not None:
                self._settle_timer.stop()
            if not self._ensure_output_off():
                self._abort_series(
                    "K2636B не подтвердил выключение output — серия остановлена")
                return
        else:
            self._set_output(False)
        self.pauseDone.emit()
        if self._series_active:
            self._emit_series()

    @Slot()
    def resume(self) -> None:
        """Команда «resume»: снять паузу и продолжить текущую пару."""
        if self.state != WAITING:
            return
        self.state = MEASUREMENTS
        if self._series_active:
            self._resume_series()
            return
        self._set_output(True)
        self.resumeDone.emit()
        self._resume_measurement()

    def _resume_measurement(self) -> None:
        """Продолжить развёртку без повторной точки.

        Если напряжение точки уже выставлено (``len(_u) < _idx``), повторяем
        его и ждём delay до измерения. Иначе (пауза до первой точки или между
        измеренной точкой и отложенным next_point) запускаем следующую точку:
        дубля уже измеренного значения не возникает.
        """
        if len(self._u) < self._idx:
            ok = self._set_voltage(self._voltages[self._idx - 1])
            if ok is False and self._series_active:
                self._abort_series(
                    "Не удалось восстановить напряжение после паузы")
                return
            self._schedule(self._dt_ms(), self._measure_point)
        else:
            self.sig_next_point.emit()

    def _resume_series(self) -> None:
        """Возобновление серии: settle/переключение/точки текущей пары."""
        if self._series_settling:
            # Физическая коммутация уже подтверждена; output всё ещё выключен,
            # поэтому безопасно заново выдержать 125 мс и только потом включить.
            self.resumeDone.emit()
            self._arm_settle()
            self._emit_series()
            return
        if self._series_between:
            self.resumeDone.emit()
            self._schedule(0, self._begin_series_pair)
            self._emit_series()
            return
        if not self._enable_output_verified():
            self._abort_series(
                "K2636B не подтвердил включение output — серия остановлена")
            return
        self.resumeDone.emit()
        self._resume_measurement()
        self._emit_series()

    @Slot()
    def stop(self) -> None:
        """Команда «stop»: остановить, сохранить данные, сброс в idle."""
        if self.state not in (MEASUREMENTS, WAITING):
            return
        if self._series_active:
            self._stop_series()
        else:
            self._halt(save=True)

    @Slot(str)
    def set_channel(self, channel: str) -> None:
        """Выбор канала развёртки (только в idle)."""
        if self.state == IDLE and channel in ("A", "B"):
            self.channel = channel

    @Slot()
    def on_connection_lost(self) -> None:
        """Потеря соединения: остановить прибор и сохранить накопленные точки."""
        print("# controller: потеряно соединение с K2636B — аварийная остановка")
        if self.state in (MEASUREMENTS, WAITING):
            if self._series_active:
                self._abort_series(
                    "Потеряно соединение с K2636B — серия прервана")
            else:
                self._halt(save=True)
                self.startFailed.emit(
                    "Потеряно соединение с K2636B — измерение прервано")

    @Slot(str)
    def on_device_error(self, message: str) -> None:
        """Ошибка драйвера: остановить прибор и сохранить накопленные точки."""
        print(f"# controller: ошибка прибора: {message}")
        if self.state in (MEASUREMENTS, WAITING):
            if self._series_active:
                self._abort_series(f"Ошибка прибора: {message}")
            else:
                self._halt(save=True)
                self.startFailed.emit(f"Ошибка прибора: {message}")

    @Slot()
    def next_point(self) -> None:
        """Одна итерация цикла: выставить напряжение точки, запланировать измерение."""
        if self.state != MEASUREMENTS:
            return
        if self._series_active and not self._series_pair_measuring:
            return
        if self._idx >= len(self._voltages):
            self._finish_sweep()
            return
        v = self._voltages[self._idx]
        self._idx += 1
        if self._set_voltage(v) is False and self._series_active:
            self._abort_series(
                f"Не удалось задать напряжение {v:g} В — серия остановлена")
            return
        self._schedule(self._dt_ms(), self._measure_point)

    def _measure_point(self) -> None:
        """Задержка истекла: снять (i, v), разослать точку, перепланировать."""
        if self.state != MEASUREMENTS:
            return
        if self._series_active:
            iv = self._get_iv_checked()
            if iv is None:
                self._abort_series(
                    "K2636B не вернул измерение точки — серия остановлена")
                return
            i, u = iv
        else:
            i, u = self._get_iv()
        self._u.append(u)
        self._i.append(i)
        self.pointUpdated.emit(u, i)
        self.progressUpdated.emit(len(self._u) * 100 // len(self._voltages))
        if abs(i) >= 0.999 * self._params["i_max"]:
            print(f"# controller: авария — |I|={abs(i):.3e} А достиг i_max")
            if self._series_active:
                self._abort_series(
                    f"Экстренная остановка: |I| достиг i_max ({abs(i):.3e} А)")
                return
            self._halt(save=True)
            self.startFailed.emit(
                f"Экстренная остановка: |I| достиг i_max ({abs(i):.3e} А)"
            )
            return
        # Пауза могла быть обработана синхронно внутри pointUpdated; не
        # оставляем в очереди устаревший шаг цикла.
        if self.state == MEASUREMENTS:
            self.sig_next_point.emit()

    @staticmethod
    def _build_sweep(v1: float, v2: float, vs: float) -> list[float]:
        """План развёртки: (0,0) -> V2 -> V1 -> (0,0) с шагом Vs."""
        n_up = round(v2 / vs)
        n_down = round(v1 / vs)
        plan = [round(i * vs, 6) for i in range(0, n_up + 1)]
        plan += [round(i * vs, 6) for i in range(n_up - 1, n_down - 1, -1)]
        plan += [round(i * vs, 6) for i in range(n_down + 1, 1)]
        return plan

    def _halt(self, save: bool, natural: bool = False) -> None:
        """Переход measurements/waiting -> idle: output=0, V=0, сохранение, сброс."""
        self._token += 1
        try:
            self._set_output(False)
        except Exception as e:
            print(f"# controller: ошибка снятия output: {e}")
        try:
            self._set_voltage(0.0)
        except Exception as e:
            print(f"# controller: ошибка сброса напряжения: {e}")

        path = ""
        if save:
            try:
                path = self._save()
            except Exception as e:
                print(f"# controller: ошибка сохранения: {e}")

        self._params = {}
        self._voltages = []
        self._idx = 0
        self.state = IDLE
        if not natural:
            self.progressUpdated.emit(0)
        self.stopDone.emit(path)
        if natural:
            self.finished.emit()

    def _finish_sweep(self) -> None:
        """Естественный конец развёртки — idle или следующая пара серии."""
        if self._series_active:
            self._finish_series_pair()
        else:
            self._halt(save=True, natural=True)

    # ---- серия пар -------------------------------------------------------------

    def _begin_series_pair(self) -> None:
        """Переключить станцию на текущую пару: output=0 -> SET -> 125 мс."""
        if not self._series_active or self.state != MEASUREMENTS:
            return
        self._series_between = False
        if not self._ensure_output_off() or not self._other_output_off():
            self._abort_series(
                "Output не подтверждён выключенным — переключение контактов "
                "не выполняется, серия остановлена")
            return
        a, b = self._series_pairs[self._series_index]
        if not self.ps.set_contacts(a, b, self._params["chipType"]):
            self._abort_series(
                "Зондовая станция не подтвердила коммутацию контактов "
                f"A={contact_mapping.format_contact('A', a)}, "
                f"B={contact_mapping.format_contact('B', b)} — серия остановлена")
            return
        self._series_pair_measuring = False
        self._series_settling = True
        self._emit_series()
        self._arm_settle()

    def _arm_settle(self) -> None:
        """Неблокирующая выдержка 125 мс после ACK SET (PreciseTimer)."""
        self._token += 1
        if self._settle_timer is None:
            self._settle_timer = QTimer(self)
            self._settle_timer.setSingleShot(True)
            self._settle_timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._settle_timer.timeout.connect(self._on_settle_timeout)
        self._settle_timer.start(SETTLE_AFTER_SET_MS)

    def _on_settle_timeout(self) -> None:
        """Выдержка истекла: включить output и начать развёртку текущей пары."""
        if (not self._series_active or self.state != MEASUREMENTS
                or not self._series_settling):
            return
        self._series_settling = False
        a, b = self._series_pairs[self._series_index]
        if self._set_i_max(self._params["i_max"]) is False:
            self._abort_series(
                "Не удалось задать i_max — серия остановлена")
            return
        if self._set_voltage(0.0) is False:
            self._abort_series(
                "Не удалось сбросить напряжение перед включением output")
            return
        if not self._enable_output_verified():
            self._abort_series(
                "K2636B не подтвердил включение output — серия остановлена")
            return
        self._series_pair_measuring = True
        self._prepare_pair(a, b)
        self.progressUpdated.emit(0)
        self._emit_series()
        self.sig_next_point.emit()

    def _prepare_pair(self, a, b) -> None:
        """Снимок параметров и план развёртки для одной пары серии."""
        self._params = dict(self._params)
        self._params["contactA"] = a
        self._params["contactB"] = b
        self._voltages = self._build_sweep(
            self._params["V1"], self._params["V2"], self._params["Vs"])
        self._idx = 0
        self._u, self._i = [], []
        self._started_at = time.monotonic() - self._clock_origin

    def _finish_series_pair(self) -> None:
        """Пара измерена: output off, сохранить файл, перейти к следующей."""
        self._token += 1
        off_ok = self._ensure_output_off()
        zero_ok = self._set_voltage(0.0) is not False
        path, save_ok = self._save_series_pair()
        self._series_pair_measuring = False
        self._series_settling = False
        last_path = path or self._series_last_path
        if not save_ok:
            self._series_active = False
            self._series_between = False
            self._reset_series_idle()
            self.progressUpdated.emit(0)
            self.stopDone.emit(last_path)
            self.startFailed.emit(
                "Ошибка сохранения пары серии — следующая пара не запускается")
            return
        self._series_last_path = last_path
        if path:
            self.pairSaved.emit(path)
        if not off_ok or not zero_ok:
            self._series_active = False
            self._series_between = False
            self._reset_series_idle()
            self.progressUpdated.emit(0)
            self.stopDone.emit(last_path)
            self.startFailed.emit(
                "output/напряжение не подтверждены безопасными — следующая "
                "пара не запускается, серия остановлена")
            return
        self._series_index += 1
        if self._series_index >= len(self._series_pairs):
            self._series_active = False
            self._reset_series_idle()
            self.stopDone.emit(last_path)
            self.finished.emit()
            return
        self._series_between = True
        self._emit_series()
        # Дать очереди обработать pause/stop/ошибки до физического SET.
        self._schedule(0, self._begin_series_pair)

    def _save_series_pair(self) -> tuple[str, bool]:
        """Сохранить текущую пару; (path, ok). Ошибка не роняет worker."""
        if not self._series_pair_measuring:
            return "", True
        try:
            return self._save(), True
        except Exception as e:
            print(f"# controller: ошибка сохранения пары серии: {e}")
            return "", False

    def _stop_series(self) -> None:
        """Stop серии: output=0, частичное сохранение текущей пары, idle."""
        self._token += 1
        off_ok = self._ensure_output_off()
        self._set_voltage(0.0)
        path, save_ok = self._save_series_pair()
        self._series_pair_measuring = False
        self._series_settling = False
        self._series_between = False
        self._series_active = False
        last_path = path or self._series_last_path
        if path:
            self.pairSaved.emit(path)
        self._reset_series_idle()
        self.progressUpdated.emit(0)
        self.stopDone.emit(last_path)
        if not off_ok:
            self.startFailed.emit(
                "Stop: output не подтверждён выключенным")
        elif not save_ok:
            self.startFailed.emit("Stop: ошибка сохранения текущей пары")

    def _abort_series(self, reason: str) -> None:
        """Аварийно остановить всю серию, сохранив текущую пару при старте."""
        print(f"# controller: серия остановлена: {reason}")
        self._token += 1
        off_ok = self._ensure_output_off()
        self._set_voltage(0.0)
        path, save_ok = self._save_series_pair()
        self._series_pair_measuring = False
        self._series_settling = False
        self._series_between = False
        self._series_active = False
        last_path = path or self._series_last_path
        if path:
            self.pairSaved.emit(path)
        self._reset_series_idle()
        self.progressUpdated.emit(0)
        self.stopDone.emit(last_path)
        message = reason
        if not off_ok:
            message += "; output не подтверждён выключенным"
        if not save_ok:
            message += "; сохранение текущей пары не удалось"
        self.startFailed.emit(message)

    def _reset_series_idle(self) -> None:
        """Полный сброс состояния серии и снимка для GUI (clear current/count)."""
        if self._settle_timer is not None:
            self._settle_timer.stop()
        self._series_active = False
        self._series_pairs = []
        self._series_index = 0
        self._series_last_path = ""
        self._params = {}
        self._voltages = []
        self._idx = 0
        self._u, self._i = [], []
        self.state = IDLE
        self._emit_series()

    def _ensure_output_off(self) -> bool:
        """Выключить output и подтвердить именно False (None — не подтверждено)."""
        try:
            if self._set_output(False) is False:
                return False
        except Exception as e:
            print(f"# controller: ошибка выключения output: {e}")
            return False
        return self._read_output_state() is False

    def _enable_output_verified(self) -> bool:
        """Включить output и подтвердить именно True; иначе False."""
        try:
            if self._set_output(True) is False:
                return False
        except Exception as e:
            print(f"# controller: ошибка включения output: {e}")
            return False
        return self._read_output_state() is True

    def _read_output_state(self) -> bool | None:
        """Подтверждённое состояние output или None, если прочитать нельзя."""
        reader = getattr(self.k, "output_state", None)
        if not callable(reader):
            print("# controller: драйвер не умеет подтверждать состояние output")
            return None
        try:
            return reader(self.channel)
        except Exception as e:
            print(f"# controller: ошибка чтения output: {e}")
            return None

    def _other_output_off(self) -> bool:
        """Перед SET убедиться, что второй канал Keithley тоже выключен."""
        other = "B" if self.channel == "A" else "A"
        try:
            if self.k.output_state(other) is False:
                return True
            set_output = (self.k.set_output_B if other == "B"
                          else self.k.set_output_A)
            return set_output(False) is True and self.k.output_state(other) is False
        except Exception as e:
            print(f"# controller: не удалось подтвердить выключение канала {other}: {e}")
            return False

    def _get_iv_checked(self) -> tuple[float, float] | None:
        """(i, v) с проверкой сбоя для серии; None — измерение недостоверно."""
        reader = getattr(self.k, "get_iv_A_checked" if self.channel == "A"
                         else "get_iv_B_checked", None)
        if not callable(reader):
            print("# controller: драйвер не подтверждает результат измерения")
            return None
        try:
            return reader()
        except Exception as e:
            print(f"# controller: ошибка измерения: {e}")
            return None

    def _save(self) -> str:
        """Сохранить снимок параметров, время и пары V/I в canonical .json."""
        session_dir = self._params["session_dir"]
        base = (
            f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{self._params['sample']}"
            f"_{contact_mapping.filename_token('A', self._params['contactA'])}"
            f"_{contact_mapping.filename_token('B', self._params['contactB'])}")

        path = os.path.join(session_dir, base + DATA_EXT)
        n = 0
        while os.path.exists(path):
            n += 1
            path = os.path.join(session_dir, f"{base}_{n}{DATA_EXT}")

        saved_since_app_launch = time.monotonic() - self._clock_origin
        document = build_document(
            sample=self._params["sample"],
            chip_type=self._params["chipType"],
            contacts={
                "A": self._params["contactA"],
                "B": self._params["contactB"],
            },
            settings={
                "channel": self.channel,
                "start_voltage_V": self._params["V1"],
                "end_voltage_V": self._params["V2"],
                "voltage_step_V": self._params["Vs"],
                "delay_s": self._params["dt"],
                "current_limit_A": self._params["i_max"],
            },
            timing={
                "started_since_app_launch_s": self._started_at,
                "saved_since_app_launch_s": saved_since_app_launch,
            },
            voltages=self._u,
            currents=self._i,
        )
        write_measurement(path, document)
        return path

    @staticmethod
    def _validate(params: dict) -> str | None:
        """Вернуть текст ошибки проверки параметров или None."""
        try:
            v1, v2, vs = params["V1"], params["V2"], params["Vs"]
            dt, i_max = params["dt"], params["i_max"]
            chip = params["chipType"]
            a, b = params["contactA"], params["contactB"]
            sample = params["sample"]
        except KeyError as e:
            return f"Неполные параметры измерения: нет поля {e}"

        limits = params.get("limits")
        if not isinstance(limits, dict):
            return "Нет лимитов безопасности (limits) в параметрах запуска"
        try:
            v_min = limits["V_min"]
            v_max = limits["V_max"]
            vs_min = limits["Vs_min"]
            vs_max = limits["Vs_max"]
            dt_min = limits["dt_min"]
            dt_max = limits["dt_max"]
            i_max_limit = limits["i_max_limit"]
        except KeyError as e:
            return f"Неполные лимиты безопасности: нет поля {e}"
        numeric = (v_min, v_max, vs_min, vs_max, dt_min, dt_max, i_max_limit)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               for value in numeric):
            return "Некорректные лимиты безопасности: ожидались числа"

        if not params.get("session_dir"):
            return "Нет папки запуска для сохранения данных"
        if not sample or not str(sample).strip("."):
            return "Номер образца пуст или недопустим"
        if len(sample) > 15:
            return f"Номер образца длиннее 15 символов ({len(sample)})"
        if not (v_min <= v1 < 0.0):
            return f"V1={v1} вне допустимого диапазона [{v_min}; 0) В"
        if not (0.0 < v2 <= v_max):
            return f"V2={v2} вне допустимого диапазона (0; {v_max}] В"
        if not (vs_min <= vs <= vs_max):
            return f"Vs={vs} вне диапазона [{vs_min}; {vs_max}] В"
        if not (dt_min <= dt <= dt_max):
            return f"Δt={dt} вне диапазона [{dt_min}; {dt_max}] с"
        if not (1e-9 <= i_max <= i_max_limit):
            return f"i_max={i_max} вне диапазона 1 нА…{i_max_limit} А"
        try:
            contact_mapping.normalize_pair(chip, a, b, legacy_16=True)
        except contact_mapping.ContactError as e:
            return str(e)
        if len(Controller._build_sweep(v1, v2, vs)) > MAX_POINTS:
            return "Слишком много точек развёртки — увеличьте Vs"
        return None

    def _set_output(self, on: bool) -> bool:
        if self.channel == "A":
            return self.k.set_output_A(on)
        return self.k.set_output_B(on)

    def _get_output(self) -> bool:
        return self.k.get_output_A() if self.channel == "A" else self.k.get_output_B()

    def _set_voltage(self, v: float) -> bool:
        if self.channel == "A":
            return self.k.set_voltage_A(v)
        return self.k.set_voltage_B(v)

    def _get_iv(self) -> tuple[float, float]:
        return self.k.get_iv_A() if self.channel == "A" else self.k.get_iv_B()

    def _set_i_max(self, limit: float) -> bool:
        if self.channel == "A":
            return self.k.set_i_max_A(limit)
        return self.k.set_i_max_B(limit)

    def _dt_ms(self) -> int:
        return int(round(self._params.get("dt", 0.0) * 1000))

    def _schedule(self, delay_ms: int, func) -> None:
        """Запланировать вызов в очереди событий через delay_ms (проверка поколения)."""
        self._token += 1
        token = self._token

        def wrapper():
            if token != self._token:
                return
            func()

        QTimer.singleShot(delay_ms, wrapper)
