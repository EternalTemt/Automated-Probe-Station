"""Focused visual/geometry test for history checkbox outlines.

No hardware, temporary sample under /tmp/opencode. The delegate only adds a
1 px contrast outline; indicator rect and row heights must not change.
Screenshots (dark/light, checked + unchecked leaves, selected row) are written
to /tmp/opencode/history-checkbox-{dark,light}.png for manual inspection.
"""

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from history_widget import History, _CheckOutlineDelegate  # noqa: E402
from measurement_file import build_document, write_measurement  # noqa: E402
import theme  # noqa: E402

TMP_ROOT = "/tmp/opencode"
DARK_PNG = os.path.join(TMP_ROOT, "history-checkbox-dark.png")
LIGHT_PNG = os.path.join(TMP_ROOT, "history-checkbox-light.png")
APP = None


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)


def tearDownModule() -> None:
    APP.setStyleSheet("")


def _document(sample: str, offset: float) -> dict:
    return build_document(
        sample=sample,
        chip_type="MD2",
        contacts={"A": 1, "B": 2},
        settings={
            "channel": "A",
            "start_voltage_V": -1.0,
            "end_voltage_V": 1.0,
            "voltage_step_V": 0.1,
            "delay_s": 0.0,
            "current_limit_A": 0.01,
        },
        timing={
            "started_since_app_launch_s": offset,
            "saved_since_app_launch_s": offset + 1.0,
        },
        voltages=(0.0, 0.1),
        currents=(1.0e-9, 2.0e-9),
    )


def _indicator_rect(tree, item):
    option = QStyleOptionViewItem()
    option.initFrom(tree)
    option.rect = tree.visualItemRect(item)
    tree.itemDelegate().initStyleOption(option, tree.indexFromItem(item))
    return tree.style().subElementRect(
        QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, tree)


class HistoryCheckboxOutlineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_cb_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        sample_dir = os.path.join(self.tmp, "SAMPLE")
        os.makedirs(sample_dir)
        self.checked_path = os.path.join(
            sample_dir, "2026-01-01_00-00-00_SAMPLE_A01_B02.json")
        self.unchecked_path = os.path.join(
            sample_dir, "2026-01-01_00-00-01_SAMPLE_A01_B02.json")
        write_measurement(self.checked_path, _document("SAMPLE", 1.0))
        write_measurement(self.unchecked_path, _document("SAMPLE", 2.0))

        self.history = History(workdir=self.tmp)
        self.history.resize(380, 220)
        self.history.show()
        QApplication.processEvents()
        self.block = self.history._blocks[sample_dir]
        self.history._scan_block(self.block)
        self.block.setExpanded(True)
        QApplication.processEvents()

        self.checked_item = self.history._items[self.checked_path]
        self.unchecked_item = self.history._items[self.unchecked_path]
        self.checked_item.setCheckState(0, self.checked_item.checkState(0))
        self.history._set_checked(self.unchecked_item, False)
        self.history.tree.setCurrentItem(self.unchecked_item)

    def tearDown(self):
        self.history.hide()
        self.history.deleteLater()
        QApplication.processEvents()

    def test_outline_delegate_keeps_indicator_rect_and_row_height(self):
        leaves = (self.checked_item, self.unchecked_item)

        # Baseline without the outline delegate.
        self.history.tree.setItemDelegate(QStyledItemDelegate(self.history.tree))
        QApplication.processEvents()
        before_rects = {item: _indicator_rect(self.history.tree, item)
                        for item in leaves}
        before_heights = {item: self.history.tree.visualItemRect(item).height()
                          for item in leaves}

        self.history.tree.setItemDelegate(self.history._check_outline_delegate)
        QApplication.processEvents()
        after_rects = {item: _indicator_rect(self.history.tree, item)
                       for item in leaves}
        after_heights = {item: self.history.tree.visualItemRect(item).height()
                         for item in leaves}

        self.assertEqual(before_rects, after_rects,
                         "indicator rect не изменился")
        self.assertEqual(before_heights, after_heights,
                         "rowHeight не изменился")
        self.assertTrue(all(rect.isValid() for rect in after_rects.values()))
        self.assertNotIn("sizeHint", _CheckOutlineDelegate.__dict__,
                         "делегат не переопределяет sizeHint")

    def test_check_state_preserved_and_screenshots_written(self):
        self.checked_item.setCheckState(0, self.checked_item.checkState(0))
        self.history._set_checked(self.checked_item, True)
        self.history._set_checked(self.unchecked_item, False)
        self.history.tree.setCurrentItem(self.unchecked_item)
        self.assertEqual(self.checked_item.checkState(0).value, 2)
        self.assertEqual(self.unchecked_item.checkState(0).value, 0)

        for name, path in (("Тёмная", DARK_PNG), ("Светлая", LIGHT_PNG)):
            with self.subTest(theme=name):
                APP.setStyleSheet(theme.qss(name))
                self.history.ensurePolished()
                self.history.tree.viewport().update()
                QApplication.processEvents()
                image = self.history.grab()
                self.assertFalse(image.isNull())
                self.assertTrue(image.save(path), f"не сохранён {path}")
                self.assertGreater(os.path.getsize(path), 1000)

        self.assertEqual(self.checked_item.checkState(0).value, 2)
        self.assertEqual(self.unchecked_item.checkState(0).value, 0)

    def test_context_menu_activation_emits_full_path_only_when_unlocked(self):
        sample_dir = os.path.join(self.tmp, "SAMPLE")
        emitted = []
        self.history.sampleActivated.connect(emitted.append)
        original = History._exec_menu
        History._exec_menu = lambda self, menu, pos: menu.actions()[0]
        try:
            self.history._on_context_menu(
                self.history.tree.visualItemRect(self.block).center())
            self.assertEqual(emitted, [sample_dir],
                             "активация передаёт полный путь, не basename")

            self.history.set_locked(True)
            emitted.clear()
            self.history._on_context_menu(
                self.history.tree.visualItemRect(self.block).center())
            self.assertEqual(emitted, [],
                             "во время измерения/паузы смена папки запрещена")
        finally:
            History._exec_menu = original
            self.history.set_locked(False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
