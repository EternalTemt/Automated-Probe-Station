"""Немодальное окно серии пар контактов.

Показывает логические контакты ровно в том порядке, который задаёт
``contact_mapping.chip_choices``: две горизонтальные строки маленьких
кликабельных плиток (A и B). Пара выбирается «A, затем B» и добавляется в
очередь. Очередь можно пополнять/чистить в idle и во время паузы серии;
текущая и уже выполненные пары неизменяемы.

Окно немодальное: кнопки Pause/Resume/Stop главного окна остаются
доступными. Физическую коммутацию выполняет только контроллер в worker-потоке.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import contact_mapping

KIND_ROLE = Qt.ItemDataRole.UserRole
PAIR_ROLE = Qt.ItemDataRole.UserRole + 1
KIND_COMPLETED = "completed"
KIND_CURRENT = "current"
KIND_PENDING = "pending"


def pair_label(a, b) -> str:
    """Подпись пары логических контактов: ``A3 — B4`` или ``AC1 — B4``."""
    return (f"{contact_mapping.format_contact('A', a)} — "
            f"{contact_mapping.format_contact('B', b)}")


class SeriesDialog(QDialog):
    """Немодальное окно очереди пар и запуска серии."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._chip_type: str | None = None
        self._sel_a = None
        self._sel_b = None
        self._group_a = None
        self._group_b = None
        self._completed: list = []
        self._current = None
        self._pending: list = []
        self._snapshot: dict = {"active": False, "paused": False}

        self.setWindowTitle("Серия пар контактов")
        self.setModal(False)
        self.setSizeGripEnabled(True)
        self.resize(780, 560)

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        hint = QLabel("Выберите контакт A, затем B и добавьте пару.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)

        self.a_holder = QHBoxLayout()
        self.a_holder.setSpacing(2)
        layout.addLayout(self.a_holder)
        self.b_holder = QHBoxLayout()
        self.b_holder.setSpacing(2)
        layout.addLayout(self.b_holder)

        add_row = QHBoxLayout()
        self.selected_label = QLabel("Пара не выбрана")
        self.selected_label.setWordWrap(True)
        self.add_button = QPushButton("Добавить пару")
        self.add_button.clicked.connect(self._on_add_clicked)
        self.select_all_button = QPushButton("Выбрать все")
        self.select_all_button.setToolTip(
            "Добавить все сочетания A×B (включая одинаковые номера), без повторов")
        self.select_all_button.clicked.connect(self._on_select_all_clicked)
        add_row.addWidget(self.selected_label, 1)
        add_row.addWidget(self.add_button)
        add_row.addWidget(self.select_all_button)
        layout.addLayout(add_row)

        self.current_label = QLabel("Текущей пары нет")
        self.current_label.setWordWrap(True)
        layout.addWidget(self.current_label)

        self.queue = QListWidget()
        self.queue.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.queue.setAlternatingRowColors(True)
        layout.addWidget(self.queue, 1)

        remove_row = QHBoxLayout()
        self.remove_button = QPushButton("Удалить выбранные")
        self.remove_button.clicked.connect(self._on_remove_clicked)
        remove_row.addWidget(self.remove_button)
        remove_row.addStretch(1)
        self.start_button = QPushButton("Запустить серию")
        self.start_button.clicked.connect(self._on_start_clicked)
        remove_row.addWidget(self.start_button)
        layout.addLayout(remove_row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: red;")
        layout.addWidget(self.status_label)

        self.show_message("")
        self.refresh_availability()

    # ---- данные и плитки -------------------------------------------------------

    def set_chip_type(self, chip_type: str | None) -> None:
        """Перестроить плитки под тип чипа; при смене чипа очередь сбрасывается."""
        if chip_type not in contact_mapping.CHIP_TYPES:
            chip_type = None
        if chip_type == self._chip_type:
            return
        if self._snapshot.get("active"):
            # Тип чипа во время серии не меняется (радиокнопки заблокированы).
            return
        self._chip_type = chip_type
        self._sel_a = self._sel_b = None
        self._pending = []
        self._completed = []
        self._current = None
        self._rebuild_row("A")
        self._rebuild_row("B")
        self._update_selected_label()
        self._render_queue()
        self.refresh_availability()

    def _rebuild_row(self, side: str) -> None:
        """Одна горизонтальная строка плиток стороны A или B."""
        holder = self.a_holder if side == "A" else self.b_holder
        self._clear_layout(holder)
        old_group = self._group_a if side == "A" else self._group_b
        if old_group is not None:
            old_group.deleteLater()
        group = QButtonGroup(self)
        group.setExclusive(True)
        if side == "A":
            self._group_a = group
        else:
            self._group_b = group

        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(2)
        row_layout.addWidget(QLabel(f"{side}:"))
        values = (contact_mapping.chip_choices(self._chip_type, side)
                  if self._chip_type else [])
        for value in values:
            button = QPushButton(contact_mapping.choice_label(value))
            button.setCheckable(True)
            button.setProperty("segment", "true")
            button.setSizePolicy(QSizePolicy.Policy.Fixed,
                                 QSizePolicy.Policy.Fixed)
            needed = button.fontMetrics().horizontalAdvance(button.text()) + 14
            button.setMinimumWidth(max(needed, 28))
            button.setToolTip(f"{side} = {contact_mapping.choice_label(value)}")
            button.clicked.connect(
                lambda checked=False, s=side, v=value: self._on_tile(s, v))
            group.addButton(button)
            row_layout.addWidget(button)
        if not values:
            row_layout.addWidget(QLabel("—"))
        row_layout.addStretch(1)
        holder.addWidget(row)

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _on_tile(self, side: str, value) -> None:
        if not self._editable():
            return
        if side == "A":
            self._sel_a = value
        else:
            self._sel_b = value
        self._update_selected_label()

    def _update_selected_label(self) -> None:
        if self._sel_a is None or self._sel_b is None:
            self.selected_label.setText("Пара не выбрана")
        else:
            self.selected_label.setText(
                "Выбрано: " + pair_label(self._sel_a, self._sel_b))
        self.refresh_availability()

    # ---- очередь ---------------------------------------------------------------

    def set_snapshot(self, snapshot: dict) -> None:
        """Применить снимок контроллера (active/paused/current/completed/pending)."""
        self._snapshot = dict(snapshot or {})
        if self._snapshot.get("active"):
            self._completed = list(self._snapshot.get("completed") or [])
            self._current = self._snapshot.get("current")
            self._pending = list(self._snapshot.get("pending") or [])
        else:
            # После завершения/остановки очищаем current/count/done; файлы
            # остаются в Истории. Очередь для новой серии набирается заново.
            self._completed = []
            self._current = None
            self._pending = []
        self._render_queue()
        self.refresh_availability()

    def _render_queue(self) -> None:
        self.queue.clear()
        for pair in self._completed:
            item = QListWidgetItem("Готово: " + pair_label(*pair))
            item.setData(KIND_ROLE, KIND_COMPLETED)
            item.setData(PAIR_ROLE, pair)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.queue.addItem(item)
        if self._current is not None:
            item = QListWidgetItem("Текущая: " + pair_label(*self._current))
            font = QFont(item.font())
            font.setBold(True)
            item.setFont(font)
            item.setData(KIND_ROLE, KIND_CURRENT)
            item.setData(PAIR_ROLE, self._current)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.queue.addItem(item)
        for pair in self._pending:
            item = QListWidgetItem("В очереди: " + pair_label(*pair))
            item.setData(KIND_ROLE, KIND_PENDING)
            item.setData(PAIR_ROLE, pair)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled
                          | Qt.ItemFlag.ItemIsSelectable)
            self.queue.addItem(item)

        active = bool(self._snapshot.get("active"))
        if active:
            if self._current is not None:
                index = len(self._completed) + 1
                total = index + len(self._pending)
                state = "пауза" if self._snapshot.get("paused") else "измерение"
                self.current_label.setText(
                    f"Текущая: {pair_label(*self._current)} "
                    f"({index} из {total}, {state})")
            else:
                self.current_label.setText("Серия завершается…")
        else:
            self.current_label.setText("Текущей пары нет (серия не запущена)")

    def _editable(self) -> bool:
        if self._snapshot.get("active"):
            return bool(self._snapshot.get("paused"))
        return bool(self._owner.series_edit_allowed())

    def refresh_availability(self) -> None:
        """Доступность кнопок: очередь locked во время измерения, открыта на паузе."""
        editable = self._editable()
        has_chip = self._chip_type is not None
        both = self._sel_a is not None and self._sel_b is not None
        for group in (self._group_a, self._group_b):
            if group is not None:
                for button in group.buttons():
                    button.setEnabled(editable and has_chip)
        self.add_button.setEnabled(editable and has_chip and both)
        self.select_all_button.setEnabled(editable and has_chip)
        self.remove_button.setEnabled(editable)
        can_launch = (
            not self._snapshot.get("active")
            and bool(self._pending)
            and self._owner.series_can_launch()
        )
        self.start_button.setEnabled(can_launch)

    def _on_add_clicked(self) -> None:
        if not (self._editable() and self._sel_a is not None
                and self._sel_b is not None):
            return
        pair = (self._sel_a, self._sel_b)
        fixed = list(self._completed)
        if self._current is not None:
            fixed.append(self._current)
        if pair in fixed or pair in self._pending:
            self.show_message("Эта пара уже есть в серии")
            return
        self._pending.append(pair)
        self.show_message("")
        self._pending_changed()

    def _on_select_all_clicked(self) -> None:
        """Все A×B (включая равные номера), кроме фиксированных пар."""
        if not (self._editable() and self._chip_type):
            return
        universe = [
            (a, b)
            for a in contact_mapping.chip_choices(self._chip_type, "A")
            for b in contact_mapping.chip_choices(self._chip_type, "B")
        ]
        fixed = set(self._completed)
        if self._current is not None:
            fixed.add(self._current)
        self._pending = [pair for pair in universe if pair not in fixed]
        self.show_message("")
        self._pending_changed()

    def _on_remove_clicked(self) -> None:
        if not self._editable():
            return
        removed = []
        for item in self.queue.selectedItems():
            if item.data(KIND_ROLE) != KIND_PENDING:
                continue
            removed.append(item.data(PAIR_ROLE))
        if not removed:
            self.show_message("Выберите пару из очереди")
            return
        self._pending = [pair for pair in self._pending if pair not in removed]
        self.show_message("")
        self._pending_changed()

    def _pending_changed(self) -> None:
        self._render_queue()
        self.refresh_availability()

    def flush_pending(self) -> None:
        """Зафиксировать правки и отправить очередь перед resume."""
        if self._snapshot.get("active") and self._snapshot.get("paused"):
            self._snapshot["paused"] = False
            self.refresh_availability()
            self._owner.apply_series_pending(list(self._pending))

    def _on_start_clicked(self) -> None:
        if self._snapshot.get("active"):
            self.show_message("Серия уже выполняется")
            return
        if not self._pending:
            self.show_message("Очередь серии пуста")
            return
        self.show_message("")
        if not self._owner.launch_series(list(self._pending)):
            self.show_message("Запуск серии недоступен: проверьте параметры")

    def show_message(self, text: str, error: bool = True) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: red;" if error else "gray;")
