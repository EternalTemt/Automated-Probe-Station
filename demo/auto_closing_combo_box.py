from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QComboBox

# крч эта штука нужна для того, чтобы сделать автозакрывающимся выпадающий список изменения контактов 
class AutoClosingComboBox(QComboBox):
    """Выпадающий список, закрывающийся после пользовательского выбора."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.activated.connect(self._close_after_activation)

    def _close_after_activation(self, index: int) -> None:
        """Закрыть список после завершения обработки выбора."""
        print(f"# combo: activated, index={index}")
        QTimer.singleShot(0, self._hide_and_report)

    def _hide_and_report(self) -> None:
        """Скрыть список и сообщить видимость его окна."""
        self.hidePopup()
        print(f"# combo: popup visible={self.view().window().isVisible()}")
