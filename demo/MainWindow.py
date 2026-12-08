from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGroupBox,
    QMainWindow,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from theme import THEMES


class MainWindow(QMainWindow):
    """Окно: график слева, прокручиваемый столбец виджетов справа.

    Каждый виджет — в рамке QGroupBox. Тема выбирается в меню «Вид -> Тема»
    (exclusive QActionGroup); отдельной рамки «Оформление» больше нет.
    """

    shutdownRequested = Signal()
    themeChanged = Signal(str)

    def __init__(self, graph, controller_widget, actual_iv, ps_widget, history,
                 deviceThread, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Автоматизированная зондовая станция — ВАХ")
        self._deviceThread = deviceThread
        self._shutdown_accepted = False
        self._shutdown_requested = False
        self.ps_widget = ps_widget

        self._current_theme = THEMES[0]
        self._build_theme_menu()

        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.addWidget(self._boxed("Параметры измерения", controller_widget))
        column_layout.addWidget(self._boxed("Текущие значения", actual_iv))
        column_layout.addWidget(self._boxed("Контакты зондовой станции", ps_widget))
        # История должна получать свободное место, а не схлопываться под
        # давлением полей параметров.
        history.setMinimumHeight(180)
        column_layout.addWidget(self._boxed("История измерений", history), stretch=1)
        column.setMinimumWidth(300)

        self.right_scroll = QScrollArea()
        self.right_scroll.setObjectName("right_panel_scroll")
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.right_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.right_scroll.setWidget(column)
        self.right_scroll.setMinimumWidth(300)

        graph.setMinimumSize(500, 400)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._boxed("ВАХ", graph))
        splitter.addWidget(self.right_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([700, 324])
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        self.setCentralWidget(splitter)

        self.resize(1024, 640)

    def _build_theme_menu(self) -> None:
        view_menu = self.menuBar().addMenu("Вид")
        theme_menu = view_menu.addMenu("Тема")
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_actions: dict[str, QAction] = {}
        for name in THEMES:
            action = QAction(name, self)
            action.setCheckable(True)
            action.setData(name)
            action.setChecked(name == self._current_theme)
            action.triggered.connect(
                lambda checked=False, theme_name=name:
                self.set_theme(theme_name))
            self.theme_group.addAction(action)
            theme_menu.addAction(action)
            self.theme_actions[name] = action

    @property
    def current_theme(self) -> str:
        """Текущая тема (для начального apply_theme в main)."""
        return self._current_theme

    @current_theme.setter
    def current_theme(self, name: str) -> None:
        self.set_theme(name)

    def set_theme(self, name: str) -> None:
        """Выбрать тему, синхронизировать QAction и известить подписчиков."""
        if name not in THEMES:
            name = THEMES[0]
        changed = name != self._current_theme
        self._current_theme = name
        action = self.theme_actions.get(name)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        if changed:
            self.themeChanged.emit(name)

    @staticmethod
    def _boxed(title: str, widget: QWidget) -> QGroupBox:
        """Виджет в рамке с заголовком."""
        box = QGroupBox(title)
        box_layout = QVBoxLayout(box)
        box_layout.addWidget(widget)
        return box

    def closeEvent(self, event) -> None:
        """Первый closeEvent — начать асинхронное завершение, повторный — закрыться."""
        if self._shutdown_accepted:
            event.accept()
            return
        event.ignore()
        if not self._shutdown_requested:
            self._shutdown_requested = True
            self.ps_widget.on_shutdown()
            for dialog in self.findChildren(QDialog):
                dialog.close()
            self.shutdownRequested.emit()

    def on_shutdown_done(self) -> None:
        """Слот завершения: дождаться потока устройства и закрыть окно."""
        deviceThread = self._deviceThread
        deviceThread.quit()
        if not deviceThread.wait(5000):
            print("# main: deviceThread не завершился штатно — terminate()")
            deviceThread.terminate()
            deviceThread.wait(2000)
        self._shutdown_accepted = True
        self.close()
