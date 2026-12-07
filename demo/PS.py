import serial
from PySide6.QtCore import QObject, Signal, Slot

# Явные режимы: SIMULATION не трогает порты, SERIAL работает с реальной платой.
MODE_SIMULATION = "SIMULATION"
MODE_SERIAL = "SERIAL"

BAUDRATE = 115200
TIMEOUT_S = 2.0


class PS(QObject):
    """Драйвер зондовой станции: коммутация пары контактов (a, b).

    Реальный транспорт — pyserial: 115200 8N1, ASCII, команда + «\\n».
    По умолчанию включён явный SIMULATION: порт не открывается автоматически.
    """

    contactsChanged = Signal(int, int)
    released = Signal()
    error = Signal(str)

    modeChanged = Signal(str)
    connectionChanged = Signal(bool)
    logMessage = Signal(str)
    statusReceived = Signal(str)
    operationFinished = Signal(str, bool)

    MAX_CONTACT = 15

    def __init__(self, parent=None, debug: bool = False):
        super().__init__(parent)
        self.debug = debug
        self.mode = MODE_SIMULATION
        self.connected = False
        self._contacts: tuple[int, int] | None = None
        self._serial = None

    def _log(self, message: str) -> None:
        """Показать строку журнала в GUI (через queued-сигнал)."""
        if self.debug:
            print(f"# PS: {message}")
        self.logMessage.emit(message)

    def _error(self, message: str) -> None:
        """Ошибка: и в журнал, и отдельным сигналом error."""
        self._log(f"ERROR: {message}")
        self.error.emit(message)

    def _close_serial(self) -> None:
        """Закрыть serial-порт, не выдавая себя за размыкание реле."""
        device, self._serial = self._serial, None
        if device is None:
            return
        try:
            device.close()
        except Exception as e:  # noqa: BLE001 — закрытие не должно ронять worker
            self._log(f"PS: ошибка закрытия serial: {e}")

    @Slot()
    def connect(self) -> None:
        """Стартовый режим без железа: явный SIMULATION, ни один порт не открыт."""
        self._close_serial()
        self.mode = MODE_SIMULATION
        self.connected = True
        self._contacts = None
        self._log("PS: режим SIMULATION (порт не открывается)")
        self.modeChanged.emit(self.mode)
        self.connectionChanged.emit(self.connected)

    @Slot()
    def select_simulation(self) -> None:
        """Явный выбор симуляции после реального режима или ошибки."""
        self._close_serial()
        self.mode = MODE_SIMULATION
        self.connected = True
        self._contacts = None
        self._log("PS: явно выбран режим SIMULATION")
        self.modeChanged.emit(self.mode)
        self.connectionChanged.emit(self.connected)
        self.operationFinished.emit("simulation", True)

    @Slot(str)
    def connect_port(self, port: str) -> None:
        """Открыть реальный порт и подтвердить связь точным ответом PONG."""
        port = (port or "").strip()
        self._close_serial()
        # Намерение работать с железом сохраняется даже при ошибке: никакого
        # тихого перехода в «успешную» симуляцию.
        self.mode = MODE_SERIAL
        self.connected = False
        self.modeChanged.emit(self.mode)
        self.connectionChanged.emit(False)

        if not port:
            self._error("PS: не задан COM-порт")
            self.operationFinished.emit("connect", False)
            return

        self._log(
            f"PS: открытие {port} ({BAUDRATE} 8N1, timeout {TIMEOUT_S:g} с)"
        )
        ok = False
        try:
            self._serial = serial.Serial(
                port=port,
                baudrate=BAUDRATE,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=TIMEOUT_S,
                write_timeout=TIMEOUT_S,
            )
            response = self._transact("PING")
            ok = response == "PONG"
            if not ok:
                self._error(
                    f"PS: PING вернул {response!r}, ожидалось 'PONG'"
                )
        except Exception as e:  # noqa: BLE001 — сбой порта не должен вешать busy
            self._error(f"PS: не удалось открыть/проверить {port}: {e}")

        if ok:
            self.connected = True
            self._log(f"PS: подключено {port}, PING -> PONG")
        else:
            self._close_serial()
            self.connected = False
            self.mode = MODE_SERIAL
        self.connectionChanged.emit(self.connected)
        self.operationFinished.emit("connect", ok)

    @Slot()
    def disconnect_port(self) -> None:
        """Закрыть serial-порт. Это НЕ команда размыкания физических реле."""
        self._close_serial()
        self.connected = False
        self._log(
            "PS: соединение закрыто; физические реле этой командой не размыкаются"
        )
        self.connectionChanged.emit(False)
        self.operationFinished.emit("disconnect", True)

    def _transact(self, command: str) -> str:
        """Одна ASCII-команда + '\\n' одним write и необязательный ответ."""
        if self._serial is None:
            raise serial.SerialException("serial-порт не открыт")
        payload = (command + "\n").encode("ascii")
        self._log(f"TX: {command}")
        written = self._serial.write(payload)
        if written != len(payload):
            raise serial.SerialTimeoutException(
                f"записано {written} из {len(payload)} байт"
            )
        self._serial.flush()
        raw = self._serial.readline()
        if not raw:
            raise TimeoutError(f"нет ответа за {TIMEOUT_S:g} с")
        text = raw.decode("ascii", errors="replace").rstrip("\r\n")
        self._log(f"RX: {text}")
        return text

    def _parse_contacts(self, a, b) -> tuple[int, int] | None:
        try:
            a, b = int(a), int(b)
        except (TypeError, ValueError):
            self._error(f"PS: неверные номера контактов: a={a!r}, b={b!r}")
            return None
        if not (1 <= a <= self.MAX_CONTACT and 1 <= b <= self.MAX_CONTACT):
            self._error(
                f"PS: контакты вне диапазона 1..{self.MAX_CONTACT}: a={a}, b={b}"
            )
            return None
        return a, b

    def set_contacts(self, a: int, b: int) -> bool:
        """Скоммутировать контакты a/b; True только после подтверждения."""
        parsed = self._parse_contacts(a, b)
        if parsed is None:
            return False
        a, b = parsed

        if self.mode == MODE_SIMULATION:
            if not self.connected:
                self._error("PS: станция не подключена (SIMULATION отключён)")
                return False
            self._contacts = (a, b)
            self._log(f"PS: SIMULATION, контакты A={a} B={b}")
            self.contactsChanged.emit(a, b)
            return True

        if not self.connected or self._serial is None:
            self._error(
                f"PS: serial-порт не подключён; ROUTE {a} {b} не отправлена"
            )
            return False

        command = f"ROUTE {a} {b}"
        expected = f"OK: ROUTE A{a} B{b}"
        try:
            response = self._transact(command)
        except Exception as e:  # noqa: BLE001 — сбой порта не должен вешать busy
            self._error(f"PS: ошибка команды {command}: {e}")
            return False

        if response != expected:
            self._error(
                f"PS: {command}: ответ {response!r}, ожидалось {expected!r}"
            )
            return False

        self._contacts = (a, b)
        self._log(f"PS: коммутация подтверждена A={a} B={b}")
        self.contactsChanged.emit(a, b)
        return True

    @Slot(int, int)
    def apply_contacts(self, a: int, b: int) -> None:
        """Ручное применение выбранной пары из GUI."""
        ok = self.set_contacts(a, b)
        self.operationFinished.emit("apply", ok)

    @Slot()
    def ping(self) -> None:
        """Проверка связи: ровно PONG в реальном режиме."""
        if self.mode == MODE_SIMULATION:
            if not self.connected:
                self._error("PS: SIMULATION отключён")
                self.operationFinished.emit("ping", False)
                return
            self._log("PS: PING (SIMULATION) -> PONG")
            self.operationFinished.emit("ping", True)
            return

        if not self.connected or self._serial is None:
            self._error("PS: serial-порт не подключён; PING не отправлен")
            self.operationFinished.emit("ping", False)
            return
        try:
            response = self._transact("PING")
        except Exception as e:  # noqa: BLE001 — сбой порта не должен вешать busy
            self._error(f"PS: ошибка PING: {e}")
            self.operationFinished.emit("ping", False)
            return
        ok = response == "PONG"
        if not ok:
            self._error(f"PS: PING вернул {response!r}, ожидалось 'PONG'")
        self.operationFinished.emit("ping", ok)

    @Slot()
    def status(self) -> None:
        """Прочитать STATUS и показать строку дословно, без разбора DOOR."""
        if self.mode == MODE_SIMULATION:
            self._log("PS: STATUS недоступен в режиме SIMULATION")
            self.operationFinished.emit("status", False)
            return
        if not self.connected or self._serial is None:
            self._error("PS: serial-порт не подключён; STATUS не отправлен")
            self.operationFinished.emit("status", False)
            return
        try:
            text = self._transact("STATUS")
        except Exception as e:  # noqa: BLE001 — сбой порта не должен вешать busy
            self._error(f"PS: ошибка STATUS: {e}")
            self.operationFinished.emit("status", False)
            return
        self.statusReceived.emit(text)
        self.operationFinished.emit("status", True)

    def release(self) -> None:
        """Безопасное завершение: в симуляции сброс, в реальном режиме — без лжи."""
        if self.mode == MODE_SIMULATION:
            if self.debug:
                print("# PS: release (симуляция)")
            self._contacts = None
            self._log("PS: SIMULATION, контакты сброшены")
            self.released.emit()
            return

        self._log(
            "serial close does not release physical contacts; "
            "release command not configured"
        )

    def close(self) -> None:
        """Закрыть serial при выходе; реле физически не размыкаются."""
        self._close_serial()
        self.connected = False
        self._contacts = None
        self._log("PS: close — serial-порт закрыт; реле не размыкаются")
