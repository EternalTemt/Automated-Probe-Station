from PySide6.QtWidgets import QFormLayout, QLabel, QVBoxLayout, QWidget

from auto_closing_combo_box import AutoClosingComboBox

CHIP_RANGES = {
    "MD2": (1, 15),
    "OP2": (1, 13),
}


class PSWidget(QWidget):
    """Выбор пары контактов (A, B) для проверки ВАХ на образце чипа."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._chip_type: str | None = None

        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.combo_a = AutoClosingComboBox()
        self.combo_b = AutoClosingComboBox()
        for combo in (self.combo_a, self.combo_b):
            combo.setEnabled(False)
        form.addRow(QLabel("A:"), self.combo_a)
        form.addRow(QLabel("B:"), self.combo_b)
        layout.addLayout(form)

        self.hint = QLabel("Выберите тип чипа выше")
        self.hint.setStyleSheet("color: gray;")
        layout.addWidget(self.hint)
        layout.addStretch(1)

    def set_chip_type(self, chip_type: str) -> None:
        """Обновить списки доступных контактов по типу чипа."""
        if chip_type not in CHIP_RANGES:
            self.hint.setText(f"Неизвестный тип чипа: {chip_type}")
            return

        self._chip_type = chip_type
        lo, hi = CHIP_RANGES[chip_type]
        for combo in (self.combo_a, self.combo_b):
            combo.clear()
            combo.addItems([str(n) for n in range(lo, hi + 1)])
            combo.setEnabled(True)
        self.hint.setText(f"Диапазон {chip_type}: {lo}..{hi}")

    def set_enabled(self, enabled: bool) -> None:
        """Блокировка/разблокировка ячеек извне."""
        available = enabled and self._chip_type is not None
        self.combo_a.setEnabled(available)
        self.combo_b.setEnabled(available)

    def get_contacts(self) -> tuple[int, int]:
        """Текущая выбранная пара контактов (a, b)."""
        return (int(self.combo_a.currentText()), int(self.combo_b.currentText()))

    def set_contacts(self, a: int, b: int) -> None:
        """Выставить пару контактов извне (load default из config.json)."""
        if self._chip_type is None:
            return
        lo, hi = CHIP_RANGES[self._chip_type]
        if lo <= a <= hi:
            self.combo_a.setCurrentText(str(a))
        if lo <= b <= hi:
            self.combo_b.setCurrentText(str(b))
