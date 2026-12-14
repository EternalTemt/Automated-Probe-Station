import random
import math

import pyvisa
from PySide6.QtCore import QObject, Signal

try:
    import usb.core
except ImportError:
    usb = None

# Адрес конкретного прибора из рабочего примера true_K2636B.
# Строка сохранена без изменения, включая \x00 в серийном номере.
instr = "USB0::1510::9782::4627736\x00::0::INSTR"
VISA_TIMEOUT_MS = 25000


class K2636B(QObject):
    """Драйвер Keithley 2636B: два независимых SMU-канала (smua, smub)."""

    debug: bool
    opened: bool
    simulated: bool

    currentA: float
    voltageA: float
    outputA: bool
    currentB: float
    voltageB: float
    outputB: bool

    newIV_A = Signal(tuple)
    newIV_B = Signal(tuple)
    newOut_A = Signal(bool)
    newOut_B = Signal(bool)
    connectionLost = Signal()
    error = Signal(str)

    def __init__(self, parent=None, debug: bool = False):
        super().__init__(parent)
        self.debug = debug
        self.opened = False
        self.simulated = False
        self.rm = None
        self.k = None

        self.currentA = 0.0
        self.voltageA = 0.0
        self.outputA = False
        self.currentB = 0.0
        self.voltageB = 0.0
        self.outputB = False

        self._i_maxA = 0.1
        self._i_maxB = 0.1

        self._sim_last_u = {"A": 0.0, "B": 0.0}
        self._sim_dir = {"A": 1, "B": 1}

    def open(self) -> None:
        """Открыть заданный Keithley через pyvisa; при неудаче — симуляция."""
        if self.debug:
            print("# K2636B: open")

        try:
            self.rm = pyvisa.ResourceManager()
            self.k = self.rm.open_resource(instr)
            self.k.timeout = VISA_TIMEOUT_MS
            self._write_real("smua.source.output = smua.OUTPUT_OFF\n")
            self._write_real("smub.source.output = smub.OUTPUT_OFF\n")
            for ch in ("a", "b"):
                self._write_real(f"smu{ch}.source.func = smu{ch}.OUTPUT_DCVOLTS\n")
                self._write_real(f"smu{ch}.source.autorangev = smu{ch}.AUTORANGE_ON\n")
                self._write_real(f"smu{ch}.source.autorangei = smu{ch}.AUTORANGE_ON\n")
                self._write_real(f"smu{ch}.source.levelv = 0.0\n")
                self._write_real(f"smu{ch}.measure.filter.count = 3\n")
                self._write_real(f"smu{ch}.measure.filter.type = smu{ch}.FILTER_REPEAT_AVG\n")
                self._write_real(f"smu{ch}.measure.filter.enable = smu{ch}.FILTER_OFF\n")
                self._write_real(f"smu{ch}.measure.nplc = 1\n")
            self.opened = True
            self.simulated = False
            if self.debug:
                print(f"# K2636B: открыт {instr!r}")
        except Exception as e:
            self._close_resources()
            print(
                f"# K2636B: ошибка подключения/настройки {instr!r} ({e}); "
                "включён режим симуляции"
            )
            self.opened = True
            self.simulated = True
            self.outputA = False
            self.outputB = False

    def close(self) -> None:
        """Выключить output, обнулить напряжение и освободить ресурс pyvisa."""
        if self.debug:
            print("# K2636B: close")
        if not self.opened:
            print("# K2636B err: not opened")
            return

        if self.simulated:
            self.outputA = False
            self.outputB = False
            self.voltageA = 0.0
            self.voltageB = 0.0
            self.opened = False
            return

        try:
            self._write_real("smua.source.output = smua.OUTPUT_OFF\n")
            self._write_real("smub.source.output = smub.OUTPUT_OFF\n")
            self._write_real("smua.source.levelv = 0\n")
            self._write_real("smub.source.levelv = 0\n")
        except Exception as e:
            print(f"# K2636B err при закрытии: {e}")
        finally:
            self._close_resources()
            self._reattach_usb_driver()
            self.opened = False

    def _close_resources(self) -> None:
        """Освободить оба VISA-ресурса, даже если один не удалось закрыть."""
        for name in ("k", "rm"):
            resource = getattr(self, name)
            setattr(self, name, None)
            if resource is not None:
                try:
                    resource.close()
                except Exception as e:
                    print(f"# K2636B err при закрытии {name}: {e}")

    def _reattach_usb_driver(self) -> None:
        """Вернуть kernel-драйвер USBTMC (как в референсе) — только Linux."""
        if usb is None:
            return
        try:
            dev = usb.core.find(idVendor=0x05E6, idProduct=0x2636)
            if dev is not None:
                try:
                    dev.attach_kernel_driver(0)
                except Exception:
                    pass
        except Exception:
            pass

    def _write_real(self, cmd: str) -> None:
        """Запись команды в реальный прибор с контролем потери соединения."""
        try:
            if self.debug:
                print(f"# K2636B: write: {cmd.encode()}")
            self.k.write(cmd)
        except Exception:
            self.connectionLost.emit()
            raise

    def _read_real(self) -> str:
        """Чтение ответа реального прибора с контролем потери соединения."""
        try:
            r = self.k.read()
            if self.debug:
                print(f"# K2636B: read: {r.encode()}")
            return r
        except Exception:
            self.connectionLost.emit()
            raise

    def set_output_A(self, output: bool) -> bool:
        return self._set_output("A", output)

    def set_output_B(self, output: bool) -> bool:
        return self._set_output("B", output)

    def _set_output(self, ch: str, output: bool) -> bool:
        """Установить output и ПЕРЕПРОВЕРИТЬ фактический статус с прибора.

        Возвращает True только при подтверждённом совпадении состояния.
        """
        if self.debug:
            print(f"# K2636B: set_output_{ch}({output})")
        if not self.opened:
            print("# K2636B err: not opened")
            return False

        if not self.simulated:
            try:
                self._write_real(f"smu{ch.lower()}.source.output = {'1' if output else '0'}\n")
            except Exception:
                return False

        if ch == "A":
            self.outputA = output
        else:
            self.outputB = output

        actual = self.output_state(ch)
        if actual != output:
            self.error.emit(
                f"K2636B: канал {ch}: запрошен output={output}, прибор вернул {actual}"
            )
            return False
        return True

    def get_output_A(self) -> bool:
        return self._get_output("A")

    def get_output_B(self) -> bool:
        return self._get_output("B")

    def output_state(self, ch: str) -> bool | None:
        """Фактическое состояние output: True/False, либо None если неизвестно.

        В отличие от ``get_output_*`` не маскирует сбой связи/чтения значением
        False: вызывающий может отличить подтверждённое выключение от отказа.
        """
        if self.debug:
            print(f"# K2636B: output_state_{ch}")
        if not self.opened:
            print("# K2636B err: not opened")
            return None

        if self.simulated:
            actual = self.outputA if ch == "A" else self.outputB
        else:
            try:
                self._write_real(f"print(smu{ch.lower()}.source.output)\n")
                value = float(self._read_real())
                if value not in (0, 1):
                    return None
                actual = bool(value)
            except Exception:
                return None
            if ch == "A":
                self.outputA = actual
            else:
                self.outputB = actual

        if ch == "A":
            self.newOut_A.emit(actual)
        else:
            self.newOut_B.emit(actual)
        return actual

    def _get_output(self, ch: str) -> bool:
        actual = self.output_state(ch)
        return bool(actual)

    def set_voltage_A(self, voltage: float) -> bool:
        return self._set_voltage("A", voltage)

    def set_voltage_B(self, voltage: float) -> bool:
        return self._set_voltage("B", voltage)

    def _set_voltage(self, ch: str, voltage: float) -> bool:
        """Задать уровень напряжения на канале (источник DCV); True при записи."""
        if self.debug:
            print(f"# K2636B: set_voltage_{ch}({voltage})")
        if not self.opened:
            print("# K2636B err: not opened")
            return False

        if not self.simulated:
            try:
                self._write_real(f"smu{ch.lower()}.source.levelv = {voltage:.4f}\n")
            except Exception:
                return False

        if ch == "A":
            self.voltageA = voltage
        else:
            self.voltageB = voltage
        return True

    def get_iv_A(self) -> tuple[float, float]:
        return self._get_iv("A")

    def get_iv_B(self) -> tuple[float, float]:
        return self._get_iv("B")

    def get_iv_A_checked(self) -> tuple[float, float] | None:
        """Пара (i, v) канала A или None, если ответа/валидных данных нет."""
        return self._get_iv_checked("A")

    def get_iv_B_checked(self) -> tuple[float, float] | None:
        """Пара (i, v) канала B или None, если ответа/валидных данных нет."""
        return self._get_iv_checked("B")

    def _get_iv(self, ch: str) -> tuple[float, float]:
        iv = self._get_iv_checked(ch)
        return (0.0, 0.0) if iv is None else iv

    def _get_iv_checked(self, ch: str) -> tuple[float, float] | None:
        """Снять пару (i, v) и разослать подписчикам; None при сбое/мусоре."""
        if self.debug:
            print(f"# K2636B: get_iv_{ch}")
        if not self.opened:
            print("# K2636B err: not opened")
            return None

        if self.simulated:
            u = self.voltageA if ch == "A" else self.voltageB
            iv = self._sim_iv(ch, u)
        else:
            try:
                self._write_real(f"print(smu{ch.lower()}.measure.iv())\n")
                parts = self._read_real().split()
                if len(parts) != 2:
                    return None
                iv = (float(parts[0]), float(parts[1]))
            except Exception:
                return None

        if not all(math.isfinite(value) for value in iv):
            return None
        if ch == "A":
            self.currentA, self.voltageA = iv[0], iv[1]
            self.newIV_A.emit(iv)
        else:
            self.currentB, self.voltageB = iv[0], iv[1]
            self.newIV_B.emit(iv)
        return iv

    def set_i_max_A(self, limit: float) -> bool:
        return self._set_i_max("A", limit)

    def set_i_max_B(self, limit: float) -> bool:
        return self._set_i_max("B", limit)

    def _set_i_max(self, ch: str, limit: float) -> bool:
        """Установить ограничение тока (smuX.source.limiti); True при записи."""
        if self.debug:
            print(f"# K2636B: set_i_max_{ch}({limit})")
        if not self.opened:
            print("# K2636B err: not opened")
            return False

        if not self.simulated:
            try:
                self._write_real(f"smu{ch.lower()}.source.limiti = {limit:.6e}\n")
            except Exception:
                return False

        if ch == "A":
            self._i_maxA = limit
        else:
            self._i_maxB = limit
        return True

    def _sim_iv(self, ch: str, u: float) -> tuple[float, float]:
        """Правдоподобная модель ВАХ для работы без прибора."""
        if u > self._sim_last_u[ch] + 1e-12:
            self._sim_dir[ch] = 1
        elif u < self._sim_last_u[ch] - 1e-12:
            self._sim_dir[ch] = -1
        self._sim_last_u[ch] = u

        asym = 1.0 + 0.07 * self._sim_dir[ch]
        i = 0.05 * u * abs(u) * asym
        i += random.gauss(0.0, 1e-5 * max(abs(i), 1e-9))

        limit = self._i_maxA if ch == "A" else self._i_maxB
        if abs(i) > limit:
            i = math.copysign(limit, i)
        return (i, u)
