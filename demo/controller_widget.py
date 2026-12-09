from PySide6.QtCore import QRegularExpression, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QButtonGroup,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from PS import MODE_SERIAL

V1_MIN, V1_MAX = -1.000, -0.001
V2_MIN, V2_MAX = 0.001, 1.000
I_MAX_MIN, I_MAX_MAX = 1e-9, 0.1

# Информационная проверка концевика в реальном режиме PS. Ни одно из
# состояний не является разрешением/запретом измерения: это отдельная
# кнопка STATUS, а start всегда запускает измерение с первого клика.
LID_CHECK_TEXT = "Проверка концевика"
LID_INSTALLED_TEXT = "Верхняя крышка установлена"
LID_OPEN_TEXT = "Верхняя крышка открыта"
LID_UNKNOWN_TEXT = "Состояние крышки неизвестно"
START_TEXT = "start"
SERIAL_START_TEXT = "START"
STOP_TEXT = "stop"
PAUSE_TEXT = "pause"
RESUME_TEXT = "resume"


def parse_door_status(text: str) -> str | None:
    """Вернуть '0'/'1' только из корректного ответа STATUS, иначе None.

    Принимается ответ вида ``STATUS: An Bm DOOR={0|1}`` (как в прошивке).
    Токен DOOR обязан быть отдельным и иметь ровно значение 0 или 1:
    DOOR=10, DOOR=x и произвольный текст с DOOR=1 не считаются ответом.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    tokens = stripped.split()
    if tokens[0] not in ("STATUS", "STATUS:"):
        return None
    doors = [token[5:] for token in tokens[1:] if token.startswith("DOOR=")]
    if len(doors) != 1:
        return None
    value = doors[0]
    if value in ("0", "1"):
        return value
    return None


def _fit_editor(widget: QWidget) -> None:
    """Высота поля по fontMetrics + QSS padding, чтобы текст не обрезался."""
    needed = widget.fontMetrics().height() + 12
    if widget.minimumHeight() < needed:
        widget.setMinimumHeight(needed)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


def _toggle_button(text: str, accessible: str, tooltip: str) -> QPushButton:
    """Checkable QPushButton-переключатель: стиль задаётся QSS по property."""
    button = QPushButton(text)
    button.setCheckable(True)
    button.setProperty("segment", "true")
    button.setAccessibleName(accessible)
    button.setToolTip(tooltip)
    # Ширина по жирному начертанию: checked (bold) не должен менять layout.
    bold = QFont(button.font())
    bold.setBold(True)
    button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(text) + 24)
    return button


class ControllerWidget(QWidget):
    """Поля параметров измерения + кнопки start/pause/resume и stop.

    Значения и лимиты полей задаются config.json: подтягиваются при старте
    и по сигналу session.configChanged после правок файла из консоли.
    Из GUI в JSON не пишется ничего.
    """

    sig_start = Signal(dict)
    sampleStarted = Signal(str)
    sig_pause = Signal()
    sig_resume = Signal()
    sig_stop = Signal()

    chipTypeChanged = Signal(str)
    scaleChanged = Signal(bool)

    def __init__(self, ps_widget=None, session=None, parent=None):
        """Создать поля ввода и кнопки; ps_widget даёт контакты, session — конфиги."""
        super().__init__(parent)
        self._ps_widget = ps_widget
        self._session = session
        self._state = "idle"
        self._manual_busy = False
        self._pending_config: dict | None = None
        self._ps_mode: str | None = None
        self._lid_pending = False
        self._lid_generation = 0
        self._lid_request_generation = 0
        self._shutdown = False

        layout = QVBoxLayout(self)

        form = QFormLayout()

        self.sample_edit = QLineEdit()
        self.sample_edit.setPlaceholderText("до 15 симв.: A-Za-z 0-9 . _ -")
        self.sample_edit.setMaxLength(15)
        self.sample_edit.setValidator(
            QRegularExpressionValidator(QRegularExpression("^[A-Za-z0-9._-]{0,15}$"))
        )
        self.sample_edit.textChanged.connect(self._on_sample_changed)
        _fit_editor(self.sample_edit)
        form.addRow("Образец", self.sample_edit)

        self.v1_spin = QDoubleSpinBox()
        self.v1_spin.setRange(V1_MIN, V1_MAX)
        self.v1_spin.setDecimals(3)
        self.v1_spin.setSuffix(" В")
        self.v1_spin.setValue(-1.000)
        _fit_editor(self.v1_spin)
        form.addRow("V1 (начало)", self.v1_spin)

        self.v2_spin = QDoubleSpinBox()
        self.v2_spin.setRange(V2_MIN, V2_MAX)
        self.v2_spin.setDecimals(3)
        self.v2_spin.setSuffix(" В")
        self.v2_spin.setValue(1.000)
        _fit_editor(self.v2_spin)
        form.addRow("V2 (конец)", self.v2_spin)

        self.vs_spin = QDoubleSpinBox()
        self.vs_spin.setRange(0.001, 2.0)
        self.vs_spin.setDecimals(3)
        self.vs_spin.setSingleStep(0.05)
        self.vs_spin.setSuffix(" В")
        self.vs_spin.setValue(0.1)
        self.vs_spin.valueChanged.connect(self._on_vs_changed)
        _fit_editor(self.vs_spin)
        form.addRow("Шаг Vs", self.vs_spin)
        self._on_vs_changed(self.vs_spin.value())

        self.dt_spin = QDoubleSpinBox()
        self.dt_spin.setRange(0.0, 60.0)
        self.dt_spin.setDecimals(3)
        self.dt_spin.setSingleStep(0.05)
        self.dt_spin.setSuffix(" с")
        self.dt_spin.setValue(0.0)
        _fit_editor(self.dt_spin)
        form.addRow("Δt", self.dt_spin)

        self.i_max_spin = QDoubleSpinBox()
        self.i_max_spin.setRange(I_MAX_MIN, I_MAX_MAX)
        self.i_max_spin.setDecimals(9)
        self.i_max_spin.setSingleStep(0.001)
        self.i_max_spin.setSuffix(" А")
        self.i_max_spin.setValue(0.01)
        _fit_editor(self.i_max_spin)
        form.addRow("I_max", self.i_max_spin)

        layout.addLayout(form)

        # Две равные колонки в один ряд: подпись сверху, кнопки ниже.
        # Так плашки «Тип чипа» и «Масштаб» стоят параллельно и влезают
        # в правую панель ~300-320 px без уменьшения шрифта.
        self.toggles_widget = QWidget()
        toggles_row = QHBoxLayout(self.toggles_widget)
        toggles_row.setContentsMargins(0, 0, 0, 0)
        toggles_row.setSpacing(10)

        self.chip_column = QWidget()
        chip_column_layout = QVBoxLayout(self.chip_column)
        chip_column_layout.setContentsMargins(0, 0, 0, 0)
        chip_column_layout.setSpacing(4)
        chip_column_layout.addWidget(QLabel("Тип чипа:"))
        # Видимые checkable-кнопки; имена radio_* сохранены как совместимые
        # атрибуты (тесты/конфиг), но тип теперь QPushButton.
        self.radio_op2 = _toggle_button("OP2", "Тип чипа OP2",
                                        "Выбрать тип чипа OP2")
        self.radio_md2 = _toggle_button("MD2", "Тип чипа MD2",
                                        "Выбрать тип чипа MD2")
        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        self._chip_group.addButton(self.radio_op2)
        self._chip_group.addButton(self.radio_md2)
        self._chip_group.buttonClicked.connect(self._on_chip_clicked)
        chip_buttons = QHBoxLayout()
        chip_buttons.setSpacing(6)
        chip_buttons.addWidget(self.radio_op2)
        chip_buttons.addWidget(self.radio_md2)
        chip_buttons.addStretch(1)
        chip_column_layout.addLayout(chip_buttons)
        toggles_row.addWidget(self.chip_column, 1)

        self.scale_column = QWidget()
        scale_column_layout = QVBoxLayout(self.scale_column)
        scale_column_layout.setContentsMargins(0, 0, 0, 0)
        scale_column_layout.setSpacing(4)
        scale_column_layout.addWidget(QLabel("Масштаб:"))
        # Короткие подписи (полные «Линейный»/«Логарифмический» не влезают
        # в правую колонку 1024x768 без обрезания); полный текст — в tooltip.
        self.radio_lin = _toggle_button("Лин.", "Линейный масштаб",
                                        "Линейный масштаб графика")
        self.radio_log = _toggle_button("Лог.", "Логарифмический масштаб",
                                        "Логарифмический масштаб графика")
        self.radio_lin.setChecked(True)
        self._scale_group = QButtonGroup(self)
        self._scale_group.setExclusive(True)
        self._scale_group.addButton(self.radio_lin)
        self._scale_group.addButton(self.radio_log)
        self._scale_group.buttonClicked.connect(self._on_scale_clicked)
        scale_buttons = QHBoxLayout()
        scale_buttons.setSpacing(6)
        scale_buttons.addWidget(self.radio_lin)
        scale_buttons.addWidget(self.radio_log)
        scale_buttons.addStretch(1)
        scale_column_layout.addLayout(scale_buttons)
        toggles_row.addWidget(self.scale_column, 1)

        layout.addWidget(self.toggles_widget)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: red;")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        # Подпись о крышке занимает одну строку над всем рядом кнопок.
        buttons = QGridLayout()
        buttons.setHorizontalSpacing(6)
        buttons.setVerticalSpacing(2)
        self.lid_label = QLabel("")
        self.lid_label.setWordWrap(False)
        self.lid_label.setAlignment(
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        self.lid_label.setTextFormat(Qt.TextFormat.PlainText)
        self.lid_label.setAccessibleName("Состояние верхней крышки")
        lid_font = self.lid_label.font()
        lid_font.setPointSize(12)
        self.lid_label.setFont(lid_font)
        self.lid_label.hide()
        self.start_button = QPushButton("start")
        self.stop_button = QPushButton("stop")
        for button in (self.start_button, self.stop_button):
            # Кнопки заполняют свои колонки: подпись центрируется по колонке.
            button.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Fixed)
        self.start_button.clicked.connect(self._on_start_clicked)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        buttons.addWidget(self.lid_label, 0, 0, 1, 2)
        buttons.addWidget(self.start_button, 1, 0)
        buttons.addWidget(self.stop_button, 1, 1)
        buttons.setColumnStretch(0, 1)
        buttons.setColumnStretch(1, 1)
        layout.addLayout(buttons)
        layout.addStretch(1)

        self._update_buttons()

    def _collect_values(self) -> dict | None:
        """Собрать и провалидировать рабочие значения полей."""
        sample = self.sample_edit.text()
        if not sample or not sample.strip("."):
            self._show_error("Введите номер образца (латиница, цифры, . _ -; до 15 символов).")
            return None

        if self.radio_op2.isChecked():
            chip_type = "OP2"
        elif self.radio_md2.isChecked():
            chip_type = "MD2"
        else:
            self._show_error("Выберите тип чипа (OP2 или MD2).")
            return None

        values = {
            "sample": sample,
            "V1": self.v1_spin.value(),
            "V2": self.v2_spin.value(),
            "Vs": self.vs_spin.value(),
            "dt": self.dt_spin.value(),
            "chipType": chip_type,
            "i_max": self.i_max_spin.value(),
            "scale": "log" if self.radio_log.isChecked() else "lin",
        }
        if self._ps_widget is not None:
            a, b = self._ps_widget.get_contacts()
            values["contactA"] = a
            values["contactB"] = b
        return values

    def _collect_params(self) -> dict | None:
        """Собрать dict параметров для sig_start: values + папка образца и лимиты.

        Папка образца (<workdir>/<sample>/) создаётся здесь — при нажатии start.
        """
        params = self._collect_values()
        if params is None:
            return None
        if self._session is not None:
            params["session_dir"] = self._session.sample_dir(params["sample"])
            params["limits"] = self._session.read_config()["limits"]
        return params

    def _init_from_config(self) -> None:
        """Применить активный конфиг при запуске приложения."""
        if self._session is not None:
            self.apply_config(self._session.read_config())

    def apply_config_safe(self, cfg: dict) -> None:
        """Слот для session.configChanged: применить в idle, иначе — после stop."""
        if self._state == "idle":
            self.apply_config(cfg)
        else:
            self._pending_config = cfg

    def apply_config(self, cfg: dict) -> None:
        """Применить конфиг: limits — в диапазоны спинбоксов, values — в поля.

        Поле «Образец» конфигом не управляется (sample в конфигах нет).
        """
        limits, values = cfg["limits"], cfg["values"]
        self.v1_spin.setRange(limits["V_min"], -0.001)
        self.v2_spin.setRange(0.001, limits["V_max"])
        self.vs_spin.setRange(limits["Vs_min"], limits["Vs_max"])
        self.dt_spin.setRange(limits["dt_min"], limits["dt_max"])
        self.i_max_spin.setRange(1e-9, limits["i_max_limit"])

        self.v1_spin.setValue(float(values["V1"]))
        self.v2_spin.setValue(float(values["V2"]))
        self.vs_spin.setValue(float(values["Vs"]))
        self.dt_spin.setValue(float(values["dt"]))
        self.i_max_spin.setValue(float(values["i_max"]))

        chip = values.get("chipType")
        if chip in ("MD2", "OP2"):
            (self.radio_md2 if chip == "MD2" else self.radio_op2).setChecked(True)
            self.chipTypeChanged.emit(chip)
            if self._ps_widget is not None:
                self._ps_widget.set_contacts(values["contactA"],
                                             values["contactB"])

        log_scale = values.get("scale") == "log"
        (self.radio_log if log_scale else self.radio_lin).setChecked(True)
        self.scaleChanged.emit(log_scale)

    def _on_start_clicked(self) -> None:
        """Кнопка «start» по кругу: start -> pause -> resume -> pause ..."""
        if self._shutdown:
            return
        self._clear_error()
        if self._state == "idle":
            if self._manual_busy:
                self._show_error(
                    "Дождитесь завершения операции с зондовой станцией."
                )
                return
            params = self._collect_params()
            if params is not None:
                # Сначала закрыть ручные команды PS, не дожидаясь worker-потока:
                # иначе Apply мог бы встать в очередь перед/после старта.
                if self._ps_widget is not None:
                    self._ps_widget.set_enabled(False)
                self.sampleStarted.emit(params["sample"])
                self.sig_start.emit(params)
        elif self._state == "started":
            self.sig_pause.emit()
        elif self._state == "paused":
            self.sig_resume.emit()

    # ---- информационная проверка концевика ------------------------------------

    def _begin_lid_check(self) -> None:
        """Отправить STATUS через общий busy-замок PSWidget.

        pending выставляется синхронно до отправки запроса, поэтому
        диагностический STATUS (он не выставляет pending) не может
        перезаписать подпись результата. Если PSWidget отклонил запрос
        (идёт ручная операция), pending снимается. Пока запрос выполняется,
        правая кнопка недоступна из-за общего busy, а не из-за DOOR.
        """
        self._lid_generation += 1
        self._lid_request_generation = self._lid_generation
        self._lid_pending = True
        self._set_lid_text("")
        accepted = False
        if self._ps_widget is not None:
            accepted = self._ps_widget.request_lid_status()
        if not accepted:
            self._lid_pending = False
            self._show_error(
                "Дождитесь завершения операции с зондовой станцией."
            )

    def _finish_lid_check(self, text: str) -> None:
        """Завершить только актуальный запрос; запоздавший ответ игнорируется.

        Подпись правой кнопки не меняется: после ответа она снова готова
        к следующей проверке, а start остаётся обычным запуском.
        """
        if self._shutdown or not self._lid_pending:
            return
        if self._lid_request_generation != self._lid_generation:
            self._lid_pending = False
            return
        self._lid_pending = False
        self._set_lid_text(text)

    def _invalidate_lid_check(self) -> None:
        """Сбросить старый результат/pending, не трогая busy транспорта."""
        self._lid_generation += 1
        self._lid_pending = False
        self._set_lid_text("")

    def on_shutdown(self) -> None:
        """Завершение: поздние ответы PS не должны менять подписи/кнопки."""
        if self._shutdown:
            return
        self._shutdown = True
        self._invalidate_lid_check()
        self.setEnabled(False)

    def _reset_lid_check(self) -> None:
        """Новый запуск/остановка: старый результат крышки больше не актуален."""
        self._invalidate_lid_check()

    def _set_lid_text(self, text: str) -> None:
        self.lid_label.setText(text)
        self.lid_label.setVisible(bool(text))

    def _set_caption(self, button: QPushButton, text: str) -> None:
        """Сменить подпись кнопки и её минимальную ширину без обрезания."""
        button.setText(text)
        width = QFontMetrics(button.font()).horizontalAdvance(text)
        # QSS-паддинг добавляет QPushButton.minimumSizeHint(); запас нужен,
        # чтобы подпись «Проверка концевика» не обрезалась, но и не
        # растягивала панель 300 px сверх доступного места.
        needed = max(width + 20, button.minimumSizeHint().width())
        button.setMinimumWidth(needed)

    def _left_caption(self) -> str:
        if self._state == "started":
            return PAUSE_TEXT
        if self._state == "paused":
            return RESUME_TEXT
        if self._ps_mode == MODE_SERIAL:
            return SERIAL_START_TEXT
        return START_TEXT

    def _right_caption(self) -> str:
        if self._state != "idle":
            return STOP_TEXT
        if self._ps_mode == MODE_SERIAL:
            return LID_CHECK_TEXT
        return STOP_TEXT

    def on_ps_mode_changed(self, mode: str) -> None:
        """Режим PS из worker-потока: старый результат крышки недействителен."""
        if self._shutdown:
            return
        self._ps_mode = mode
        self._invalidate_lid_check()
        self._update_buttons()

    def on_ps_connection_changed(self, connected: bool) -> None:
        """Reconnect/disconnect, включая повтор same value: итог неактуален."""
        if self._shutdown:
            return
        self._invalidate_lid_check()
        self._update_buttons()

    def on_ps_status_received(self, text: str) -> None:
        """Ответ STATUS для проверки крышки; диагностический STATUS не трогает.

        По требованию пользователя DOOR=1 означает установленную крышку,
        DOOR=0 — открытую. Неверный/пустой DOOR — «состояние неизвестно».
        """
        if self._shutdown or not self._lid_pending:
            return
        if self._lid_request_generation != self._lid_generation:
            self._lid_pending = False
            return
        door = parse_door_status(text)
        if door == "1":
            self._finish_lid_check(LID_INSTALLED_TEXT)
        elif door == "0":
            self._finish_lid_check(LID_OPEN_TEXT)
        else:
            self._finish_lid_check(LID_UNKNOWN_TEXT)

    def on_ps_operation_finished(self, operation: str, ok: bool) -> None:
        """Завершение STATUS: при ошибке/без ответа — «состояние неизвестно».

        Если statusReceived уже обработал ответ, pending снят и повторной
        обработки нет. Диагностический STATUS (pending не выставлен) не
        перезаписывает подпись крышки.
        """
        if self._shutdown or not self._lid_pending or operation != "status":
            return
        self._finish_lid_check(LID_UNKNOWN_TEXT)

    def _on_stop_clicked(self) -> None:
        """Idle в SERIAL — информационная проверка; иначе — реальный stop."""
        if self._shutdown:
            return
        if self._state != "idle":
            self.sig_stop.emit()
            return
        if self._ps_mode == MODE_SERIAL and self._ps_widget is not None:
            self._begin_lid_check()

    def _on_chip_clicked(self, button) -> None:
        # Не полагаемся на текст кнопки: сигнал по идентичности.
        self.chipTypeChanged.emit(
            "MD2" if button is self.radio_md2 else "OP2")

    def _on_scale_clicked(self, button) -> None:
        self.scaleChanged.emit(button is self.radio_log)

    def _on_vs_changed(self, vs: float) -> None:
        """Шаг стрелок V1/V2 равен Vs: изменения кратны шагу развёртки."""
        self.v1_spin.setSingleStep(vs)
        self.v2_spin.setSingleStep(vs)

    def _on_sample_changed(self, sample: str) -> None:
        """Смена образца влияет только на доступность start."""
        self._update_buttons()

    def on_started(self) -> None:
        """Измерение запущено: заблокировать поля."""
        self._state = "started"
        self._set_inputs_enabled(False)
        self._update_buttons()

    def on_paused(self) -> None:
        self._state = "paused"
        self._update_buttons()

    def on_resumed(self) -> None:
        self._state = "started"
        self._update_buttons()

    def on_stopped(self) -> None:
        """Измерение остановлено: разблокировать поля и сбросить проверку крышки."""
        if self._shutdown:
            return
        self._state = "idle"
        self._set_inputs_enabled(True)
        self._reset_lid_check()
        self._update_buttons()
        if self._pending_config is not None:
            cfg, self._pending_config = self._pending_config, None
            self.apply_config(cfg)

    def on_start_failed(self, reason: str) -> None:
        """Старт отклонён (контроллер): показать причину, остаться в idle."""
        if self._shutdown:
            return
        self._state = "idle"
        self._set_inputs_enabled(True)
        self._reset_lid_check()
        self._update_buttons()
        self._show_error(reason)

    def set_manual_busy(self, busy: bool) -> None:
        """Ручная операция PS выполняется: не пускать start в очередь к порту."""
        self._manual_busy = bool(busy)
        self._update_buttons()

    def _update_buttons(self) -> None:
        """Подписи и доступность: start — запуск, правая — проверка/stop.

        Проверка концевика доступна в idle SERIAL даже без образца и типа
        чипа, но закрывается общим busy-замком PS. Stop во время измерения
        и паузы доступен независимо от busy-флага PS.
        """
        if self._shutdown:
            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            return
        self._set_caption(self.start_button, self._left_caption())
        self._set_caption(self.stop_button, self._right_caption())
        start_ready = self._state != "idle" or (
            bool(self.sample_edit.text()) and not self._manual_busy
        )
        self.start_button.setEnabled(start_ready)
        if self._state != "idle":
            stop_ready = True
        elif self._ps_mode == MODE_SERIAL:
            stop_ready = not self._manual_busy
        else:
            stop_ready = False
        self.stop_button.setEnabled(stop_ready)

    def _set_inputs_enabled(self, enabled: bool) -> None:
        """Блокировка/разблокировка всех полей ввода."""
        for w in (
            self.sample_edit,
            self.v1_spin,
            self.v2_spin,
            self.vs_spin,
            self.dt_spin,
            self.i_max_spin,
            self.radio_op2,
            self.radio_md2,
        ):
            w.setEnabled(enabled)
        if self._ps_widget is not None:
            self._ps_widget.set_enabled(enabled)

    def _show_error(self, text: str) -> None:
        self.status_label.setText(text)

    def _clear_error(self) -> None:
        self.status_label.setText("")
