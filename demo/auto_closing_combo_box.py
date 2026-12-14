from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox

# крч эта штука нужна для того, чтобы сделать автозакрывающимся выпадающий список изменения контактов 
class AutoClosingComboBox(QComboBox):
    """Выпадающий список, закрывающийся после пользовательского выбора."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.activated.connect(self._close_after_activation)

    def _close_after_activation(self) -> None:
        """Закрыть список после завершения обработки выбора."""
        QTimer.singleShot(0, self.hidePopup)
