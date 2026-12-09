from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import contact_mapping
from auto_closing_combo_box import AutoClosingComboBox
from PS import MODE_SERIAL, MODE_SIMULATION


def _ensure_editor_height(widget: QWidget) -> None:
    """Минимальная высота поля по метрикам шрифта, без жёстких пикселей.

    QSS задаёт padding/border; высота текста берётся из fontMetrics, чтобы
    поля измерений не обрезались при базовом шрифте 12 pt.
    """
    needed = widget.fontMetrics().height() + 12
    if widget.minimumHeight() < needed:
        widget.setMinimumHeight(needed)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class ConnectionDialog(QDialog):
    """Немодальные настройки подключения: порт, режим, connect/disconnect."""

    def __init__(self, owner: "PSWidget", parent=None):
        super().__init__(parent)
        self._owner = owner
        self.setWindowTitle("Настройки подключения")
        self.setModal(False)
        self.setSizeGripEnabled(False)

        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Реальная плата (serial)", MODE_SERIAL)
        self.mode_combo.addItem("Симуляция", MODE_SIMULATION)
        form.addRow("Режим:", self.mode_combo)

        self.port_edit = QLineEdit()
        self.port_edit.setPlaceholderText("COM7 или /dev/ttyACM0")
        form.addRow("Порт:", self.port_edit)
        layout.addLayout(form)

        hint = QLabel("Подключение проверяет связь командой PING в worker-потоке.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)

        mode_row = QHBoxLayout()
        self.apply_mode_button = QPushButton("Применить режим")
        self.connect_button = QPushButton("Подключить")
        mode_row.addWidget(self.apply_mode_button)
        mode_row.addWidget(self.connect_button)
        layout.addLayout(mode_row)

        port_row = QHBoxLayout()
        self.simulation_button = QPushButton("Симуляция")
        self.disconnect_button = QPushButton("Отключить")
        port_row.addWidget(self.simulation_button)
        port_row.addWidget(self.disconnect_button)
        layout.addLayout(port_row)

        for widget in (self.mode_combo, self.port_edit):
            _ensure_editor_height(widget)

        self.apply_mode_button.clicked.connect(owner._on_apply_mode_clicked)
        self.connect_button.clicked.connect(owner._on_connect_clicked)
        self.simulation_button.clicked.connect(owner._on_simulation_clicked)
        self.disconnect_button.clicked.connect(owner._on_disconnect_clicked)

    def sync_from_owner(self) -> None:
        """Показать в диалоге фактический режим и последний введённый порт."""
        index = self.mode_combo.findData(self._owner.mode)
        if index >= 0:
            self.mode_combo.setCurrentIndex(index)
        own_port = self._owner.port
        if own_port:
            self.port_edit.setText(own_port)


class PSWidget(QWidget):
    """Компактный выбор пары контактов (A, B) и настройки подключения PS.

    Все запросы уходят сигналами в worker-поток; serial I/O выполняет PS.
    Основная панель не показывает порт, Ping, STATUS и журнал: они находятся
    в немодальном диалоге настроек и в закрытой по умолчанию «Диагностике».
    """

    requestConnect = Signal(str)
    requestSimulation = Signal()
    requestDisconnect = Signal()
    requestPing = Signal()
    requestStatus = Signal()
    requestApply = Signal(str, object, object)
    busyChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._chip_type: str | None = None
        self._measurement_enabled = True
        self._busy = False
        self._pending_op: str | None = None
        self.mode = MODE_SIMULATION
        self.port = ""
        self._connected = False
        self._confirmed: tuple | None = None
        self._confirmed_chip: str | None = None
        self._confirmed_mode: str | None = None
        self._status_text = ""
        self._shutdown = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        header_row = QHBoxLayout()
        header_row.setSpacing(4)
        self.state_label = QLabel("Не подключено")
        state_font = self.state_label.font()
        state_font.setBold(True)
        self.state_label.setFont(state_font)
        header_row.addWidget(self.state_label, 1)
        self.settings_button = QToolButton()
        self.settings_button.setText("⚙")
        self.settings_button.setToolTip("Настройки подключения")
        self.settings_button.setAccessibleName("Настройки подключения")
        header_row.addWidget(self.settings_button)
        layout.addLayout(header_row)

        contacts_row = QHBoxLayout()
        contacts_row.setSpacing(4)
        self.combo_a = AutoClosingComboBox()
        self.combo_b = AutoClosingComboBox()
        for combo in (self.combo_a, self.combo_b):
            combo.setEnabled(False)
            combo.setMinimumWidth(54)
            _ensure_editor_height(combo)
        self.apply_button = QPushButton("Применить")
        contacts_row.addWidget(QLabel("A:"))
        contacts_row.addWidget(self.combo_a, 1)
        contacts_row.addWidget(QLabel("B:"))
        contacts_row.addWidget(self.combo_b, 1)
        contacts_row.addWidget(self.apply_button)
        layout.addLayout(contacts_row)

        self.hint = QLabel("Выберите тип чипа выше")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: gray;")
        layout.addWidget(self.hint)

        self.confirmed_label = QLabel("")
        self.confirmed_label.setWordWrap(True)
        self.confirmed_label.hide()
        layout.addWidget(self.confirmed_label)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: red;")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        self.diagnostics_button = QToolButton()
        self.diagnostics_button.setText("Диагностика")
        self.diagnostics_button.setCheckable(True)
        self.diagnostics_button.setArrowType(Qt.ArrowType.RightArrow)
        self.diagnostics_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        layout.addWidget(self.diagnostics_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self.diagnostics_content = QWidget()
        diagnostics_layout = QVBoxLayout(self.diagnostics_content)
        diagnostics_layout.setContentsMargins(0, 0, 0, 0)
        diagnostics_layout.setSpacing(4)

        diagnostics_buttons = QHBoxLayout()
        self.ping_button = QPushButton("Ping")
        self.status_button = QPushButton("STATUS")
        diagnostics_buttons.addWidget(self.ping_button)
        diagnostics_buttons.addWidget(self.status_button)
        diagnostics_buttons.addStretch(1)
        diagnostics_layout.addLayout(diagnostics_buttons)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: gray;")
        diagnostics_layout.addWidget(self.status_label)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(96)
        self.log.setMaximumBlockCount(200)
        self.log.setPlaceholderText("TX/RX/ошибки")
        diagnostics_layout.addWidget(self.log)
        self.diagnostics_content.hide()
        layout.addWidget(self.diagnostics_content)

        self.settings_dialog = ConnectionDialog(self, self)
        # Совместимые атрибуты: порт и кнопки подключения живут в диалоге.
        self.port_edit = self.settings_dialog.port_edit
        self.connect_button = self.settings_dialog.connect_button
        self.simulation_button = self.settings_dialog.simulation_button
        self.disconnect_button = self.settings_dialog.disconnect_button

        self.settings_button.clicked.connect(self.open_settings)
        self.diagnostics_button.toggled.connect(self._on_diagnostics_toggled)
        self.ping_button.clicked.connect(self._on_ping_clicked)
        self.status_button.clicked.connect(self._on_status_clicked)
        self.apply_button.clicked.connect(self._on_apply_clicked)

        self._refresh_status()
        self._update_controls()

    # ---- доступность элементов -------------------------------------------------

    def set_chip_type(self, chip_type: str) -> None:
        """Обновить списки доступных контактов по типу чипа."""
        if chip_type not in contact_mapping.CHIP_TYPES:
            self.hint.setText(f"Неизвестный тип чипа: {chip_type}")
            return

        if chip_type != self._chip_type:
            # Другой чип означает другую трактовку подтверждённой пары.
            self._reset_confirmed()
        self._chip_type = chip_type
        for side, combo in (("A", self.combo_a), ("B", self.combo_b)):
            combo.clear()
            combo.addItems([contact_mapping.choice_label(value)
                            for value in contact_mapping.chip_choices(
                                chip_type, side)])
        if chip_type == "OP2":
            self.hint.setText("OP2: A — AC1 или 1..15; B — BC2 или 1..15")
        else:
            self.hint.setText("Диапазон MD2: 0..14")
        self._update_controls()

    def set_enabled(self, enabled: bool) -> None:
        """Блокировка на время измерения/паузы (вызывает controller_widget)."""
        self._measurement_enabled = enabled
        if not enabled and self.settings_dialog.isVisible():
            self.settings_dialog.hide()
        self._update_controls()

    def _update_controls(self) -> None:
        chip_ready = self._chip_type is not None
        available = (
            chip_ready
            and self._measurement_enabled
            and not self._busy
            and not self._shutdown
        )
        self.combo_a.setEnabled(available)
        self.combo_b.setEnabled(available)
        self.apply_button.setEnabled(available)

        manual = self._measurement_enabled and not self._busy and not self._shutdown
        self.settings_button.setEnabled(manual)
        for widget in (
            self.settings_dialog.mode_combo,
            self.port_edit,
            self.settings_dialog.apply_mode_button,
            self.connect_button,
            self.simulation_button,
            self.disconnect_button,
            self.ping_button,
            self.status_button,
        ):
            widget.setEnabled(manual)

    def is_busy(self) -> bool:
        return self._busy

    def _begin(self, operation: str) -> bool:
        """Сразу пометить операцию pending, чтобы Start заблокировался до worker."""
        if self._shutdown or self._busy or not self._measurement_enabled:
            return False
        self._busy = True
        self._pending_op = operation
        self._clear_error()
        self.busyChanged.emit(True)
        self._refresh_status()
        self._update_controls()
        return True

    def _end(self, operation: str) -> None:
        if self._pending_op != operation:
            return
        self._busy = False
        self._pending_op = None
        self.busyChanged.emit(False)
        self._refresh_status()
        self._update_controls()

    # ---- настройки подключения ------------------------------------------------

    def open_settings(self) -> None:
        """Открыть немодальный диалог настроек (в idle и без busy)."""
        if self._shutdown or self._busy or not self._measurement_enabled:
            return
        self.settings_dialog.sync_from_owner()
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def on_shutdown(self) -> None:
        """Закрыть настройки и запретить любые действия после shutdown."""
        self._shutdown = True
        self.settings_dialog.hide()
        self.settings_dialog.setEnabled(False)
        self.setEnabled(False)

    def _on_diagnostics_toggled(self, checked: bool) -> None:
        self.diagnostics_content.setVisible(bool(checked))
        self.diagnostics_button.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

    # ---- действия GUI ----------------------------------------------------------

    def _on_apply_mode_clicked(self) -> None:
        mode = self.settings_dialog.mode_combo.currentData()
        if mode == MODE_SIMULATION:
            self._on_simulation_clicked()
        else:
            self._on_connect_clicked()

    def _on_connect_clicked(self) -> None:
        if self._shutdown:
            return
        port = self.port_edit.text().strip()
        if not port:
            self._set_error("Укажите COM-порт (например COM7)")
            return
        if self._begin("connect"):
            self.port = port
            self._reset_confirmed()
            self.requestConnect.emit(port)

    def _on_simulation_clicked(self) -> None:
        if self._shutdown:
            return
        if self._begin("simulation"):
            self._reset_confirmed()
            self.requestSimulation.emit()

    def _on_disconnect_clicked(self) -> None:
        if self._shutdown:
            return
        if self._begin("disconnect"):
            self._reset_confirmed()
            self.requestDisconnect.emit()

    def _on_ping_clicked(self) -> None:
        if self._shutdown:
            return
        if self._begin("ping"):
            self.requestPing.emit()

    def request_lid_status(self) -> bool:
        """STATUS для проверки концевика через общий busy-замок PSWidget.

        Возвращает False, если запрос не принят (идёт ручная операция или
        shutdown): тогда ответа не будет и pending у вызывающего снимается.
        """
        if self._shutdown:
            return False
        if not self._begin("status"):
            return False
        self.requestStatus.emit()
        return True

    def _on_status_clicked(self) -> None:
        if self._shutdown:
            return
        if self._begin("status"):
            self.requestStatus.emit()

    def _on_apply_clicked(self) -> None:
        if self._shutdown:
            return
        if self._chip_type is None:
            self._set_error("Сначала выберите тип чипа")
            return
        try:
            a, b = self.get_contacts()
        except ValueError:
            self._set_error("Контакты A/B не выбраны")
            return
        if self._begin("apply"):
            # Снимок типа чипа: ответ относится именно к этой трактовке пары.
            self.requestApply.emit(self._chip_type, a, b)

    # ---- ответы worker-потока --------------------------------------------------

    def on_mode_changed(self, mode: str) -> None:
        if mode != self.mode:
            self._reset_confirmed()
        self.mode = mode
        self._refresh_status()

    def on_connection_changed(self, connected: bool) -> None:
        self._connected = bool(connected)
        if not self._connected:
            self._reset_confirmed()
        self._refresh_status()

    def on_chip_contacts_changed(self, chip_type: str, a, b) -> None:
        """Подтверждённая коммутация: показать ЛОГИЧЕСКУЮ пару этого чипа."""
        if chip_type != self._chip_type:
            # Устаревший ответ другого чипа: подписи были бы неверными.
            return
        try:
            a, b = contact_mapping.validate_pair(
                chip_type, a, b, legacy_16=True)
        except contact_mapping.ContactError as e:
            self.on_error(str(e))
            return
        self._confirmed = (a, b)
        self._confirmed_chip = chip_type
        self._confirmed_mode = self.mode
        self._refresh_confirmed()

    def on_contacts_changed(self, a: int, b: int) -> None:
        """Совместимый физический сигнал: для MD2 он же и логический."""
        if self._chip_type == "MD2":
            self.on_chip_contacts_changed("MD2", a, b)

    def on_log(self, line: str) -> None:
        self.log.appendPlainText(line)

    def on_error(self, message: str) -> None:
        self._set_error(f"Ошибка: {message}")

    def on_status(self, text: str) -> None:
        """Показать ответ STATUS дословно, без трактовки DOOR."""
        self._status_text = text
        self.status_label.setText(text)

    def on_operation_finished(self, operation: str, ok: bool) -> None:
        if not ok and not self.error_label.text():
            self._set_error(f"{operation}: ошибка (подробности в «Диагностике»)")
        self._end(operation)

    def _refresh_status(self) -> None:
        if self._connected and self.mode == MODE_SERIAL:
            self.state_label.setText(f"{self.port or 'Порт'} подключён")
        elif self._connected and self.mode == MODE_SIMULATION:
            self.state_label.setText("Симуляция")
        else:
            self.state_label.setText("Не подключено")

    def _refresh_confirmed(self) -> None:
        if self._confirmed is None:
            self.confirmed_label.hide()
            return
        a, b = self._confirmed
        ta = contact_mapping.format_contact("A", a)
        tb = contact_mapping.format_contact("B", b)
        if self._confirmed_mode == MODE_SIMULATION:
            text = (f"Симуляция: {ta} — {tb} "
                    "(не подтверждено оборудованием)")
        else:
            text = f"Применено: {ta} — {tb}"
        self.confirmed_label.setText(text)
        self.confirmed_label.show()

    def _reset_confirmed(self) -> None:
        self._confirmed = None
        self._confirmed_chip = None
        self._confirmed_mode = None
        self.confirmed_label.clear()
        self.confirmed_label.hide()

    def _set_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.show()

    def _clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()

    # ---- контакты --------------------------------------------------------------

    def _parse_choice(self, side: str, text: str):
        """Текст пункта списка -> логический контакт (int или 'AC1'/'BC2')."""
        if self._chip_type is None:
            raise ValueError("тип чипа не выбран")
        if text == contact_mapping.SPECIAL_LABELS[side]:
            value = text
        else:
            try:
                value = int(text)
            except (TypeError, ValueError) as e:
                raise ValueError(f"неверный контакт {side}: {text!r}") from e
        try:
            return contact_mapping.normalize_chip_contact(
                self._chip_type, side, value, legacy_16=False)
        except contact_mapping.ContactError as e:
            raise ValueError(str(e)) from e

    def get_contacts(self):
        """Текущая выбранная ЛОГИЧЕСКАЯ пара (a, b): int или 'AC1'/'BC2'."""
        return (self._parse_choice("A", self.combo_a.currentText()),
                self._parse_choice("B", self.combo_b.currentText()))

    def set_contacts(self, a, b) -> None:
        """Выставить логическую пару извне (config.json), без команд в порт.

        Принимаются правильные подписи чипа, а также старое обозначение
        общего контакта OP2 целым ``16`` (A -> AC1, B -> BC2).
        """
        if self._chip_type is None:
            return
        for side, combo, value in (("A", self.combo_a, a),
                                   ("B", self.combo_b, b)):
            try:
                logical = contact_mapping.normalize_chip_contact(
                    self._chip_type, side, value, legacy_16=True)
            except contact_mapping.ContactError:
                continue
            combo.setCurrentText(contact_mapping.choice_label(logical))
