"""Focused tests for the Chip/Scale checkable toggle groups.

Covers: no initial Chip selection, exclusive groups, repeated clicks cannot
uncheck, signals/config roundtrip, checked styling in both themes, and
locked state during measurement/pause.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QRadioButton,
)

from controller_widget import ControllerWidget  # noqa: E402
from session import default_config  # noqa: E402
import theme  # noqa: E402

APP = None


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)


def tearDownModule() -> None:
    APP.setStyleSheet("")


def _pixel(button: QPushButton) -> tuple:
    """Цвет точки внутри кнопки (левее текста), чтобы сравнивать заливку."""
    image = button.grab().toImage()
    x = max(6, image.width() // 8)
    y = image.height() // 2
    return image.pixelColor(x, y).getRgb()


class ToggleGroupTests(unittest.TestCase):
    def setUp(self):
        APP.setStyleSheet("")
        self.cw = ControllerWidget()
        self.cw.show()
        QApplication.processEvents()

    def tearDown(self):
        self.cw.hide()
        self.cw.deleteLater()
        QApplication.processEvents()

    def test_buttons_are_checkable_pushbuttons_not_radios(self):
        for name in ("radio_op2", "radio_md2", "radio_lin", "radio_log"):
            button = getattr(self.cw, name)
            self.assertIsInstance(button, QPushButton, name)
            self.assertTrue(button.isCheckable(), name)
            self.assertEqual(button.property("segment"), "true", name)
            self.assertTrue(button.toolTip(), name)
            self.assertTrue(button.accessibleName(), name)
        self.assertEqual(self.cw.findChildren(QRadioButton), [],
                         "старых (в т.ч. невидимых) радиокнопок быть не должно")
        self.assertTrue(self.cw._chip_group.exclusive())
        self.assertTrue(self.cw._scale_group.exclusive())

    def test_chip_no_initial_selection_scale_default_linear(self):
        self.assertFalse(self.cw.radio_op2.isChecked())
        self.assertFalse(self.cw.radio_md2.isChecked())
        self.assertTrue(self.cw.radio_lin.isChecked())
        self.assertFalse(self.cw.radio_log.isChecked())

    def test_empty_config_leaves_chip_unselected(self):
        cfg = default_config()
        cfg["values"].pop("chipType", None)
        cfg["values"].pop("scale", None)
        self.cw.apply_config(cfg)
        self.assertFalse(self.cw.radio_op2.isChecked())
        self.assertFalse(self.cw.radio_md2.isChecked())
        self.assertTrue(self.cw.radio_lin.isChecked(),
                        "по умолчанию линейный масштаб")

    def test_chip_exclusive_and_repeat_click_cannot_uncheck(self):
        self.cw.radio_op2.click()
        self.assertTrue(self.cw.radio_op2.isChecked())
        self.assertFalse(self.cw.radio_md2.isChecked())

        self.cw.radio_md2.click()
        self.assertTrue(self.cw.radio_md2.isChecked())
        self.assertFalse(self.cw.radio_op2.isChecked())

        # Повторный клик по уже выбранной кнопке не снимает выбор.
        self.cw.radio_md2.click()
        self.assertTrue(self.cw.radio_md2.isChecked())

    def test_scale_exclusive_and_repeat_click_cannot_uncheck(self):
        self.cw.radio_log.click()
        self.assertTrue(self.cw.radio_log.isChecked())
        self.assertFalse(self.cw.radio_lin.isChecked())

        self.cw.radio_log.click()
        self.assertTrue(self.cw.radio_log.isChecked())

        self.cw.radio_lin.click()
        self.assertTrue(self.cw.radio_lin.isChecked())
        self.assertFalse(self.cw.radio_log.isChecked())
        self.cw.radio_lin.click()
        self.assertTrue(self.cw.radio_lin.isChecked())

    def test_signals_and_config_roundtrip(self):
        chip, scale = [], []
        self.cw.chipTypeChanged.connect(chip.append)
        self.cw.scaleChanged.connect(scale.append)

        self.cw.radio_op2.click()
        self.cw.radio_log.click()
        self.assertEqual(chip[-1], "OP2")
        self.assertIs(scale[-1], True)

        self.cw.radio_md2.click()
        self.cw.radio_lin.click()
        self.assertEqual(chip[-1], "MD2")
        self.assertIs(scale[-1], False)

        cfg = default_config()
        cfg["values"].update({"chipType": "OP2", "scale": "log"})
        self.cw.apply_config(cfg)
        self.assertTrue(self.cw.radio_op2.isChecked())
        self.assertTrue(self.cw.radio_log.isChecked())
        self.assertEqual(chip[-1], "OP2")
        self.assertIs(scale[-1], True)

        self.cw.sample_edit.setText("TEST")
        values = self.cw._collect_values()
        self.assertIsNotNone(values)
        self.assertEqual(values["chipType"], "OP2")
        self.assertEqual(values["scale"], "log")

    def test_locked_while_measurement_and_paused(self):
        self.cw.radio_md2.click()
        self.cw.on_started()
        self.assertFalse(self.cw.radio_op2.isEnabled())
        self.assertFalse(self.cw.radio_md2.isEnabled())
        self.assertTrue(self.cw.radio_md2.isChecked(),
                        "выбор сохраняется, пока кнопки заблокированы")
        self.assertTrue(self.cw.radio_lin.isEnabled(),
                        "масштаб остаётся доступным во время измерения")

        self.cw.on_paused()
        self.assertFalse(self.cw.radio_md2.isEnabled())
        self.cw.on_resumed()
        self.assertFalse(self.cw.radio_md2.isEnabled())

        self.cw.on_stopped()
        self.assertTrue(self.cw.radio_op2.isEnabled())
        self.assertTrue(self.cw.radio_md2.isEnabled())


class ToggleLayoutTests(unittest.TestCase):
    """Плашки «Тип чипа» и «Масштаб» стоят параллельно в правой панели."""

    def setUp(self):
        self.cw = ControllerWidget()
        self.cw.show()
        QApplication.processEvents()

    def tearDown(self):
        self.cw.hide()
        self.cw.deleteLater()
        QApplication.processEvents()

    def _rect(self, widget) -> QRect:
        top_left = widget.mapTo(self.cw, widget.rect().topLeft())
        return QRect(top_left, widget.size())

    def _label(self, column, text: str) -> QLabel:
        for label in column.findChildren(QLabel):
            if label.text() == text:
                return label
        self.fail(f"нет подписи {text!r} в колонке")

    def test_toggle_columns_side_by_side_300_320_no_overlap(self):
        names = ("radio_op2", "radio_md2", "radio_lin", "radio_log")
        for width in (300, 320):
            with self.subTest(width=width):
                self.cw.resize(width, self.cw.sizeHint().height())
                QApplication.processEvents()
                self.assertEqual(self.cw.width(), width,
                                 "контроллер должен ужиматься до ширины панели")
                rects = {name: self._rect(getattr(self.cw, name))
                         for name in names}

                # Внутри каждой группы кнопки в один ряд (общая горизонталь).
                self.assertLessEqual(
                    abs(rects["radio_op2"].center().y()
                        - rects["radio_md2"].center().y()), 1)
                self.assertLessEqual(
                    abs(rects["radio_lin"].center().y()
                        - rects["radio_log"].center().y()), 1)

                # Группа «Тип чипа» слева, «Масштаб» справа: плашки параллельны.
                chip_right = max(rects["radio_op2"].right(),
                                 rects["radio_md2"].right())
                scale_left = min(rects["radio_lin"].left(),
                                 rects["radio_log"].left())
                self.assertLess(chip_right, scale_left,
                                "колонки должны стоять рядом, не друг над другом")

                # Ни одна кнопка не пересекается с другой и не выходит за ширину.
                for i, first in enumerate(names):
                    self.assertLessEqual(rects[first].right(),
                                         self.cw.width(), first)
                    for second in names[i + 1:]:
                        self.assertFalse(rects[first].intersects(rects[second]),
                                         f"{first} перекрывает {second}")

                # Подписи над своими кнопками.
                for column, label_text, button_name in (
                    (self.cw.chip_column, "Тип чипа:", "radio_op2"),
                    (self.cw.scale_column, "Масштаб:", "radio_lin"),
                ):
                    label = self._label(column, label_text)
                    label_rect = self._rect(label)
                    self.assertLessEqual(label_rect.bottom(),
                                         rects[button_name].top(),
                                         f"{label_text} должна быть сверху")

                # Колонки одинаковой высоты.
                self.assertLessEqual(
                    abs(self.cw.chip_column.height()
                        - self.cw.scale_column.height()), 2,
                    "колонки должны иметь одинаковую высоту")


class ToggleStyleTests(unittest.TestCase):
    """Проверка, что checked/disabled выглядят иначе в обеих темах."""

    def setUp(self):
        self.cw = ControllerWidget()
        self.cw.show()

    def tearDown(self):
        self.cw.hide()
        self.cw.deleteLater()
        APP.setStyleSheet("")
        QApplication.processEvents()

    def _apply_theme(self, name: str) -> None:
        APP.setStyleSheet(theme.qss(name))
        self.cw.ensurePolished()
        QApplication.processEvents()

    def _assert_theme(self, name: str) -> None:
        qss = theme.qss(name)
        self.assertIn('QPushButton[segment="true"]:checked', qss)
        self.assertIn("font-weight: bold", qss)
        self.assertIn('QPushButton[segment="true"]:checked:disabled', qss)

        self._apply_theme(name)
        checked = _pixel(self.cw.radio_lin)      # линейный выбран по умолчанию
        unchecked = _pixel(self.cw.radio_log)
        self.assertNotEqual(checked, unchecked,
                            f"{name}: выбранная кнопка залита иначе")

        self.cw.radio_md2.click()
        self.cw.on_started()                     # chip disabled, MD2 selected
        disabled_checked = _pixel(self.cw.radio_md2)
        disabled_unchecked = _pixel(self.cw.radio_op2)
        self.assertNotEqual(disabled_checked, disabled_unchecked,
                            f"{name}: выбранная disabled-кнопка различима")

    def test_checked_styles_light(self):
        self._assert_theme("Светлая")

    def test_checked_styles_dark(self):
        self._assert_theme("Тёмная")


if __name__ == "__main__":
    unittest.main(verbosity=2)
