from PySide6.QtCore import QEvent, Qt, Signal, Slot
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


def _channel_button(text: str, accessible: str, tooltip: str) -> QPushButton:
    """Checkable QPushButton канала: стиль задаётся QSS по property segment."""
    button = QPushButton(text)
    button.setCheckable(True)
    button.setProperty("segment", "true")
    button.setAccessibleName(accessible)
    button.setToolTip(tooltip)
    # Ширина по жирному начертанию: checked (bold) не должен менять layout.
    bold = QFont(button.font())
    bold.setBold(True)
    button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(text) + 24)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return button


class ActualIV(QWidget):
    """Живые значения U и I канала A или B + выбор канала.

    Значения канала, который не выбран, игнорируются. Переключение канала
    сразу возвращает прочерки: старые/чужие показания не кэшируются.
    """

    channelChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._channel = "A"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.u_value = QLabel("—")
        self.i_value = QLabel("—")
        self.u_unit = QLabel("В")
        self.i_unit = QLabel("А")
        for value in (self.u_value, self.i_value):
            value.setObjectName("measurementValue")
            value.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            value.setSizePolicy(QSizePolicy.Policy.Fixed,
                                QSizePolicy.Policy.Fixed)
        for unit in (self.u_unit, self.i_unit):
            unit.setObjectName("measurementUnit")
            unit.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._apply_value_fonts()

        layout.addWidget(self._measurement_card(
            "Напряжение U", self.u_value, self.u_unit))
        layout.addWidget(self._measurement_card(
            "Ток I", self.i_value, self.i_unit))

        channels = QHBoxLayout()
        channels.setSpacing(4)
        channels.addWidget(QLabel("Канал:"))
        self.radio_a = _channel_button(
            "A", "Канал A", "Показывать значения канала A")
        self.radio_b = _channel_button(
            "B", "Канал B", "Показывать значения канала B")
        self.radio_a.setChecked(True)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.addButton(self.radio_a)
        self._group.addButton(self.radio_b)
        self._group.buttonClicked.connect(self._on_channel_clicked)
        channels.addWidget(self.radio_a)
        channels.addWidget(self.radio_b)
        channels.addStretch(1)
        layout.addLayout(channels)
        layout.addStretch(1)

    def _apply_value_fonts(self) -> None:
        """Крупный моноширинный шрифт чисел, производный от базового шрифта."""
        base_size = self.font().pointSizeF()
        if base_size <= 0:
            base_size = 16.0
        value_size = max(base_size + 4.0, 15.0)

        value_font = QFontDatabase.systemFont(
            QFontDatabase.SystemFont.FixedFont)
        value_font.setPointSizeF(value_size)
        unit_font = QFont(self.font())
        unit_font.setPointSizeF(value_size)

        for value in (self.u_value, self.i_value):
            value.setFont(value_font)
        for unit in (self.u_unit, self.i_unit):
            unit.setFont(unit_font)

    def changeEvent(self, event) -> None:
        """Смена базового шрифта приложения масштабирует числа и единицы."""
        if (event.type() == QEvent.Type.FontChange
                and hasattr(self, "u_value")):
            self._apply_value_fonts()
            # Минимальная ширина подписей следует за базовым шрифтом.
            for title in self.findChildren(QLabel, "measurementTitle"):
                title.setMinimumWidth(
                    title.fontMetrics().horizontalAdvance(title.text()))
        super().changeEvent(event)

    def _measurement_card(self, title: str, value: QLabel,
                          unit: QLabel) -> QFrame:
        """Компактная карточка в одну строку: подпись слева, число и единица справа."""
        card = QFrame(self)
        card.setObjectName("measurementCard")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)

        card_layout = QHBoxLayout(card)
        card_layout.setContentsMargins(10, 5, 10, 6)
        card_layout.setSpacing(4)

        title_label = QLabel(title)
        title_label.setObjectName("measurementTitle")
        # Подпись не сжимается stretch-ем: ширина по метрикам шрифта.
        title_label.setSizePolicy(QSizePolicy.Policy.Minimum,
                                  QSizePolicy.Policy.Preferred)
        title_label.setMinimumWidth(
            title_label.fontMetrics().horizontalAdvance(title))
        card_layout.addWidget(title_label, 0,
                              Qt.AlignmentFlag.AlignLeft
                              | Qt.AlignmentFlag.AlignVCenter)
        card_layout.addStretch(1)
        card_layout.addWidget(value, 0, Qt.AlignmentFlag.AlignRight
                              | Qt.AlignmentFlag.AlignVCenter)
        card_layout.addWidget(unit, 0, Qt.AlignmentFlag.AlignRight
                              | Qt.AlignmentFlag.AlignVCenter)
        return card

    def on_iv_A(self, iv: tuple) -> None:
        """Свежая пара (i, v) канала A — показываем, только если канал A выбран."""
        if self._channel == "A":
            self._show(iv)

    def on_iv_B(self, iv: tuple) -> None:
        """Свежая пара (i, v) канала B — показываем, только если канал B выбран."""
        if self._channel == "B":
            self._show(iv)

    def _show(self, iv: tuple) -> None:
        i, v = iv[0], iv[1]
        self.u_value.setText(f"{v:+.3f}")
        self.i_value.setText(f"{i:.3e}")

    def _on_channel_clicked(self, button) -> None:
        # Сигнал по идентичности, а не по тексту кнопки.
        self._channel = "B" if button is self.radio_b else "A"
        self.u_value.setText("—")
        self.i_value.setText("—")
        self.channelChanged.emit(self._channel)

    def current_channel(self) -> str:
        return self._channel

    @Slot()
    def lock(self) -> None:
        """Заблокировать выбор канала на время измерения."""
        self.radio_a.setEnabled(False)
        self.radio_b.setEnabled(False)

    @Slot()
    def unlock(self) -> None:
        """Разблокировать выбор канала."""
        self.radio_a.setEnabled(True)
        self.radio_b.setEnabled(True)
