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

    @Slot()
    def pause(self) -> None:
        """Команда «pause»: остановить цикл, снять напряжение (output=0)."""
        if self.state != MEASUREMENTS:
            return
        self._token += 1
        self.state = WAITING
        self._set_output(False)
        self.pauseDone.emit()

    @Slot()
    def resume(self) -> None:
        """Команда «resume»: вернуть напряжение, выждать delay, продолжить."""
        if self.state != WAITING:
            return
        self.state = MEASUREMENTS
        self._set_output(True)
        last_v = self._voltages[self._idx - 1] if self._idx > 0 else 0.0
        self._set_voltage(last_v)
        self.resumeDone.emit()
        self._schedule(self._dt_ms(), self._measure_point)

    @Slot()
    def stop(self) -> None:
        """Команда «stop»: остановить, сохранить данные, сброс в idle."""
        if self.state not in (MEASUREMENTS, WAITING):
            return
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
            self._halt(save=True)
            self.startFailed.emit("Потеряно соединение с K2636B — измерение прервано")

    @Slot(str)
    def on_device_error(self, message: str) -> None:
        """Ошибка драйвера: остановить прибор и сохранить накопленные точки."""
        print(f"# controller: ошибка прибора: {message}")
        if self.state in (MEASUREMENTS, WAITING):
            self._halt(save=True)
            self.startFailed.emit(f"Ошибка прибора: {message}")

    @Slot()
    def next_point(self) -> None:
        """Одна итерация цикла: выставить напряжение точки, запланировать измерение."""
        if self.state != MEASUREMENTS:
            return
        if self._idx >= len(self._voltages):
            self._finish_sweep()
            return
        v = self._voltages[self._idx]
        self._idx += 1
        self._set_voltage(v)
        self._schedule(self._dt_ms(), self._measure_point)

    def _measure_point(self) -> None:
        """Задержка истекла: снять (i, v), разослать точку, перепланировать."""
        if self.state != MEASUREMENTS:
            return
        i, u = self._get_iv()
        self._u.append(u)
        self._i.append(i)
        self.pointUpdated.emit(u, i)
        self.progressUpdated.emit(len(self._u) * 100 // len(self._voltages))
        if abs(i) >= 0.999 * self._params["i_max"]:
            print(f"# controller: авария — |I|={abs(i):.3e} А достиг i_max")
            self._halt(save=True)
            self.startFailed.emit(
                f"Экстренная остановка: |I| достиг i_max ({abs(i):.3e} А)"
            )
            return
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
        """Естественный конец развёртки — переход в idle с эмиссией finished."""
        self._halt(save=True, natural=True)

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

        limits = params.get("limits", {})
        v_min = limits.get("V_min", -40.0)
        v_max = limits.get("V_max", 40.0)
        vs_min = limits.get("Vs_min", 0.001)
        vs_max = limits.get("Vs_max", 2.0)
        dt_min = limits.get("dt_min", 0.0)
        dt_max = limits.get("dt_max", 60.0)
        i_max_limit = limits.get("i_max_limit", 0.1)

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

    def _set_output(self, on: bool) -> None:
        if self.channel == "A":
            self.k.set_output_A(on)
        else:
            self.k.set_output_B(on)

    def _get_output(self) -> bool:
        return self.k.get_output_A() if self.channel == "A" else self.k.get_output_B()

    def _set_voltage(self, v: float) -> None:
        if self.channel == "A":
            self.k.set_voltage_A(v)
        else:
            self.k.set_voltage_B(v)

    def _get_iv(self) -> tuple[float, float]:
        return self.k.get_iv_A() if self.channel == "A" else self.k.get_iv_B()

    def _set_i_max(self, limit: float) -> None:
        if self.channel == "A":
            self.k.set_i_max_A(limit)
        else:
            self.k.set_i_max_B(limit)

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
