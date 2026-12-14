import serial
from PySide6.QtCore import QObject, Signal, Slot

import contact_mapping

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

    contactsChanged = Signal(int, int)  # физические контакты платы
    chipContactsChanged = Signal(str, object, object)  # тип чипа + логическая пара
    released = Signal()
    error = Signal(str)

    modeChanged = Signal(str)
    connectionChanged = Signal(bool)
    logMessage = Signal(str)
    statusReceived = Signal(str)
    operationFinished = Signal(str, bool)

    MAX_CONTACT = contact_mapping.BOARD_MAX

    def __init__(self, parent=None, debug: bool = False):
        super().__init__(parent)
        self.debug = debug
        self.mode = MODE_SIMULATION
        self.connected = False
        self._contacts: tuple[int, int] | None = None
        self._serial = None

    def _log(self, message: str, *, terminal: bool = True) -> None:
        """Отправить строку в журнал GUI и при необходимости в терминал."""
        if self.debug and terminal:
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

    def _transact(self, command: str, *, terminal: bool = True) -> str:
        """Одна ASCII-команда + '\\n' одним write и необязательный ответ."""
        if self._serial is None:
            raise serial.SerialException("serial-порт не открыт")
        payload = (command + "\n").encode("ascii")
        self._log(f"TX: {command}", terminal=terminal)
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
        self._log(f"RX: {text}", terminal=terminal)
        return text

    def set_contacts(self, a, b, chip_type: str = "MD2") -> bool:
        """Скоммутировать логические контакты чипа; True после SET-ACK.

        Логическая пара проверяется и один раз переводится в физические
        контакты платы через ``contact_mapping``.  В порт уходит именно
        физическая команда ``SET <board_a> <board_b>``; GUI получает обратно
        логическую пару сигналом ``chipContactsChanged``.
        """
        try:
            logical_a, logical_b = contact_mapping.normalize_pair(
                chip_type, a, b, legacy_16=True)
            board_a, board_b = contact_mapping.to_board(
                chip_type, a, b, legacy_16=True)
        except contact_mapping.ContactError as e:
            self._error(f"PS: {e}")
            return False

        if not (self.MAX_CONTACT >= board_a >= 1
                and self.MAX_CONTACT >= board_b >= 1):
            self._error(
                f"PS: физические контакты вне диапазона 1..{self.MAX_CONTACT}: "
                f"a={board_a}, b={board_b}"
            )
            return False

        if self.mode == MODE_SIMULATION:
            if not self.connected:
                self._error("PS: станция не подключена (SIMULATION отключён)")
                return False
            self._contacts = (board_a, board_b)
            self._log(
                f"PS: SIMULATION, {chip_type} "
                f"A={contact_mapping.format_contact('A', logical_a)} "
                f"B={contact_mapping.format_contact('B', logical_b)} -> "
                f"board A={board_a} B={board_b}",
                terminal=False)
            self.contactsChanged.emit(board_a, board_b)
            self.chipContactsChanged.emit(chip_type, logical_a, logical_b)
            return True

        if not self.connected or self._serial is None:
            self._error(
                f"PS: serial-порт не подключён; SET {board_a} {board_b} "
                "не отправлена"
            )
            return False

        command = f"SET {board_a} {board_b}"
        expected = f"OK: SET A{board_a} B{board_b}"
        try:
            response = self._transact(command, terminal=False)
        except Exception as e:  # noqa: BLE001 — сбой порта не должен вешать busy
            self._error(f"PS: ошибка команды {command}: {e}")
            return False

        if response != expected:
            self._error(
                f"PS: {command}: ответ {response!r}, ожидалось {expected!r}"
            )
            return False

        self._contacts = (board_a, board_b)
        self._log(
            f"PS: коммутация подтверждена {chip_type} "
            f"A={contact_mapping.format_contact('A', logical_a)} "
            f"B={contact_mapping.format_contact('B', logical_b)} "
            f"(board A={board_a} B={board_b})",
            terminal=False)
        self.contactsChanged.emit(board_a, board_b)
        self.chipContactsChanged.emit(chip_type, logical_a, logical_b)
        return True

    @Slot(str, object, object)
    def apply_contacts(self, chip_type: str, a, b) -> None:
        """Ручное применение выбранной логической пары из GUI."""
        ok = self.set_contacts(a, b, chip_type)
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
