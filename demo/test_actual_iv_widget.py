"""Focused tests for the ActualIV channel toggle and measurement cards.

No hardware: everything runs offscreen. Covers default channel A, exclusive
checkable QPushButtons with the existing ``segment`` property, signal-per-click
semantics, no caching when switching channels, existing number formats,
lock/unlock, placeholders, single-row (title | value unit) measurement cards,
layout without clipping/overlap at 300/320 px and light/dark QSS application to
the local measurement card.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontInfo  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFrame,
    QLabel,
    QPushButton,
    QRadioButton,
)

from K2636B_widget import ActualIV  # noqa: E402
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


class ActualIVChannelTests(unittest.TestCase):
    def setUp(self):
        APP.setStyleSheet("")
        self.aiv = ActualIV()
        self.aiv.show()
        QApplication.processEvents()

    def tearDown(self):
        self.aiv.hide()
        self.aiv.deleteLater()
        QApplication.processEvents()

    def test_toggle_buttons_not_radios(self):
        for name in ("radio_a", "radio_b"):
            button = getattr(self.aiv, name)
            self.assertIsInstance(button, QPushButton, name)
            self.assertTrue(button.isCheckable(), name)
            self.assertEqual(button.property("segment"), "true", name)
            self.assertTrue(button.accessibleName(), name)
            self.assertTrue(button.toolTip(), name)
        self.assertEqual(self.aiv.findChildren(QRadioButton), [],
                         "старых радиокнопок быть не должно")
        self.assertTrue(self.aiv._group.exclusive())

    def test_default_channel_a_with_placeholders(self):
        self.assertEqual(self.aiv.current_channel(), "A")
        self.assertTrue(self.aiv.radio_a.isChecked())
        self.assertFalse(self.aiv.radio_b.isChecked())
        self.assertEqual(self.aiv.u_value.text(), "—")
        self.assertEqual(self.aiv.i_value.text(), "—")
        self.assertEqual(self.aiv.u_unit.text(), "В")
        self.assertEqual(self.aiv.i_unit.text(), "А")

    def test_exclusive_and_repeated_click_cannot_uncheck(self):
        self.aiv.radio_b.click()
        self.assertTrue(self.aiv.radio_b.isChecked())
        self.assertFalse(self.aiv.radio_a.isChecked())

        # Повторный клик по выбранной кнопке не снимает выбор.
        self.aiv.radio_b.click()
        self.assertTrue(self.aiv.radio_b.isChecked())
        self.assertFalse(self.aiv.radio_a.isChecked())

        self.aiv.radio_a.click()
        self.assertTrue(self.aiv.radio_a.isChecked())
        self.assertFalse(self.aiv.radio_b.isChecked())
        self.aiv.radio_a.click()
        self.assertTrue(self.aiv.radio_a.isChecked())

    def test_channel_changed_exactly_per_click(self):
        events = []
        self.aiv.channelChanged.connect(events.append)

        self.aiv.radio_b.click()
        self.assertEqual(events, ["B"])
        self.assertEqual(self.aiv.current_channel(), "B")

        # Каждый клик даёт ровно одно событие, даже по уже выбранной кнопке.
        self.aiv.radio_b.click()
        self.assertEqual(events, ["B", "B"])

        self.aiv.radio_a.click()
        self.assertEqual(events, ["B", "B", "A"])
        self.assertEqual(self.aiv.current_channel(), "A")

    def test_selected_channel_values_and_no_cache_on_switch(self):
        # Данные невыбранного канала B игнорируются и не кэшируются.
        self.aiv.on_iv_B((-2.000e-9, 0.25))
        self.assertEqual(self.aiv.u_value.text(), "—")
        self.assertEqual(self.aiv.i_value.text(), "—")

        self.aiv.on_iv_A((-1.234e-9, -0.123))
        self.assertEqual(self.aiv.u_value.text(), "-0.123")
        self.assertEqual(self.aiv.i_value.text(), "-1.234e-09")

        # Сразу после смены канала — прочерки, а не старое значение B.
        self.aiv.radio_b.click()
        self.assertEqual(self.aiv.u_value.text(), "—")
        self.assertEqual(self.aiv.i_value.text(), "—")

        self.aiv.on_iv_B((4.560e-6, 0.789))
        self.assertEqual(self.aiv.u_value.text(), "+0.789")
        self.assertEqual(self.aiv.i_value.text(), "4.560e-06")

        # Данные невыбранного A не перетирают показания B.
        self.aiv.on_iv_A((-9.999e-3, -0.5))
        self.assertEqual(self.aiv.u_value.text(), "+0.789")
        self.assertEqual(self.aiv.i_value.text(), "4.560e-06")

        # Возврат на A: снова прочерки, затем корректное новое значение A.
        self.aiv.radio_a.click()
        self.assertEqual(self.aiv.u_value.text(), "—")
        self.aiv.on_iv_A((1.500e-6, 0.500))
        self.assertEqual(self.aiv.u_value.text(), "+0.500")
        self.assertEqual(self.aiv.i_value.text(), "1.500e-06")

    def test_negative_and_small_number_format_unchanged(self):
        self.aiv.on_iv_A((-1.234e-9, -0.123))
        self.assertEqual(self.aiv.u_value.text(), "-0.123")   # "+.3f"
        self.assertEqual(self.aiv.i_value.text(), "-1.234e-09")  # ".3e"
        # Единицы не входят в value labels (совместимость), они рядом.
        self.assertNotIn("В", self.aiv.u_value.text())
        self.assertNotIn("А", self.aiv.i_value.text())

        self.aiv.on_iv_A((1.5e-6, 0.5))
        self.assertEqual(self.aiv.u_value.text(), "+0.500")
        self.assertEqual(self.aiv.i_value.text(), "1.500e-06")

    def test_lock_unlock_preserves_checked_visible_selection(self):
        self.aiv.radio_b.click()
        self.aiv.lock()
        self.assertFalse(self.aiv.radio_a.isEnabled())
        self.assertFalse(self.aiv.radio_b.isEnabled())
        self.assertTrue(self.aiv.radio_b.isChecked(),
                        "выбор сохраняется, пока кнопки заблокированы")
        self.assertTrue(self.aiv.radio_b.isVisible(),
                        "выбранная disabled-кнопка остаётся видимой")

        self.aiv.unlock()
        self.assertTrue(self.aiv.radio_a.isEnabled())
        self.assertTrue(self.aiv.radio_b.isEnabled())


class ActualIVLayoutTests(unittest.TestCase):
    """Одна строка на карточку; числа крупные, на 300/320 px нет обрезки/наложений."""

    def setUp(self):
        APP.setStyleSheet(theme.qss("Светлая"))
        self.aiv = ActualIV()
        self.aiv.on_iv_A((-1.234e-9, -0.123))
        self.aiv.show()
        QApplication.processEvents()

    def tearDown(self):
        self.aiv.hide()
        self.aiv.deleteLater()
        APP.setStyleSheet("")
        QApplication.processEvents()

    def test_value_font_is_larger_monospace(self):
        base = APP.font().pointSizeF()
        for value in (self.aiv.u_value, self.aiv.i_value):
            self.assertGreaterEqual(value.font().pointSizeF(), base + 3)
            info = QFontInfo(value.font())
            self.assertTrue(info.fixedPitch(),
                            "числа используют моноширинный шрифт")
        for title in self.aiv.findChildren(QLabel, "measurementTitle"):
            self.assertEqual(title.font().pointSizeF(), base)

    def test_value_font_follows_base_font_change(self):
        original = APP.font().pointSizeF()
        try:
            enlarged = APP.font()
            enlarged.setPointSizeF(original + 2.0)
            APP.setFont(enlarged)
            QApplication.processEvents()
            expected = max(original + 2.0 + 4.0, 15.0)
            self.assertAlmostEqual(
                self.aiv.u_value.font().pointSizeF(), expected)
            self.assertAlmostEqual(
                self.aiv.i_value.font().pointSizeF(), expected)
            self.assertAlmostEqual(
                self.aiv.u_unit.font().pointSizeF(), expected)
        finally:
            restored = APP.font()
            restored.setPointSizeF(original)
            APP.setFont(restored)
            QApplication.processEvents()

    def test_no_clipping_at_right_panel_widths(self):
        for width in (300, 320):
            with self.subTest(width=width):
                self.aiv.setFixedWidth(width)
                QApplication.processEvents()
                self.assertLessEqual(self.aiv.minimumSizeHint().width(), width,
                                     "минимальная ширина не выталкивает панель")
                labels = self.aiv.findChildren(QLabel)
                self.assertTrue(labels)
                for label in labels:
                    need = label.fontMetrics().horizontalAdvance(label.text())
                    self.assertGreaterEqual(
                        label.contentsRect().width(), need,
                        f"обрезка текста {label.text()!r} на {width}px")
                    self.assertGreaterEqual(
                        label.contentsRect().height(),
                        label.fontMetrics().height(),
                        f"обрезка по высоте {label.text()!r}")

    def _labels_of(self, card):
        """(title, value, unit) внутри карточки."""
        return (
            card.findChild(QLabel, "measurementTitle"),
            card.findChild(QLabel, "measurementValue"),
            card.findChild(QLabel, "measurementUnit"),
        )

    @staticmethod
    def _center_y_in(label, ancestor) -> float:
        return label.mapTo(ancestor, label.rect().center()).y()

    def test_cards_are_single_horizontal_rows(self):
        cards = self.aiv.findChildren(QFrame, "measurementCard")
        self.assertEqual(len(cards), 2, "две карточки: U и I")
        cards.sort(key=lambda card: card.geometry().top())
        self.assertLess(cards[0].geometry().bottom(),
                        cards[1].geometry().top(),
                        "карточка U расположена над карточкой I")
        for card in cards:
            title, value, unit = self._labels_of(card)
            for label in (title, value, unit):
                self.assertIsNotNone(label, "все элементы карточки на месте")
            # Одна горизонтальная строка: число правее подписи, единица правее числа.
            self.assertGreater(value.geometry().left(),
                               title.geometry().right(),
                               "число правее подписи")
            self.assertGreater(unit.geometry().left(),
                               value.geometry().right(),
                               "единица правее числа")
            # Центры по Y на одном уровне (допуск — половина высоты шрифта).
            centers = [self._center_y_in(w, card)
                       for w in (title, value, unit)]
            allowance = 0.5 * max(w.fontMetrics().height()
                                  for w in (title, value, unit))
            self.assertLessEqual(max(centers) - min(centers), allowance,
                                 "подпись/число/единица на одном уровне")
            # Подпись не сжата stretch-ем: не уже метрик шрифта.
            self.assertGreaterEqual(
                title.contentsRect().width(),
                title.fontMetrics().horizontalAdvance(title.text()),
                "подпись не сжимается")

    def test_card_height_is_one_row_not_vertical_stack(self):
        cards = self.aiv.findChildren(QFrame, "measurementCard")
        for card in cards:
            title, value, _ = self._labels_of(card)
            margins = card.layout().contentsMargins()
            one_row = (margins.top() + margins.bottom()
                       + max(title.sizeHint().height(),
                             value.sizeHint().height()))
            # Прежний вертикальный шаблон складывал подпись и число по высоте.
            self.assertLess(card.height(),
                            title.sizeHint().height()
                            + value.sizeHint().height(),
                            "карточка ниже прежнего вертикального шаблона")
            self.assertLessEqual(card.height(), one_row + 6,
                                 "высота карточки — примерно одна строка")

    def test_no_overlap_for_existing_readings_at_panel_widths(self):
        readings = [
            ("-0.123", "-1.234e-09"),
            ("+0.789", "4.560e-06"),
            ("+0.500", "1.500e-06"),
            ("—", "—"),
        ]
        for width in (300, 320):
            self.aiv.setFixedWidth(width)
            for u_text, i_text in readings:
                with self.subTest(width=width, u=u_text, i=i_text):
                    self.aiv.u_value.setText(u_text)
                    self.aiv.i_value.setText(i_text)
                    QApplication.processEvents()
                    for card in self.aiv.findChildren(QFrame,
                                                      "measurementCard"):
                        title, value, unit = self._labels_of(card)
                        self.assertLess(title.geometry().right(),
                                        value.geometry().left(),
                                        "подпись и число не накладываются")
                        self.assertLess(value.geometry().right(),
                                        unit.geometry().left(),
                                        "число и единица не накладываются")
                        self.assertGreaterEqual(
                            value.contentsRect().width(),
                            value.fontMetrics().horizontalAdvance(
                                value.text()),
                            "число не обрезается")
                        self.assertGreaterEqual(
                            unit.contentsRect().width(),
                            unit.fontMetrics().horizontalAdvance(unit.text()),
                            "единица не обрезается")


class ActualIVStyleTests(unittest.TestCase):
    """Светлая/тёмная темы перекрашивают карточку, не трогая всю кнопочную тему."""

    def setUp(self):
        self.aiv = ActualIV()
        self.aiv.show()
        QApplication.processEvents()

    def tearDown(self):
        self.aiv.hide()
        self.aiv.deleteLater()
        APP.setStyleSheet("")
        QApplication.processEvents()

    def _apply_theme(self, name: str) -> None:
        APP.setStyleSheet(theme.qss(name))
        self.aiv.ensurePolished()
        QApplication.processEvents()

    def _card_background(self) -> tuple:
        card = self.aiv.findChild(QFrame, "measurementCard")
        image = card.grab().toImage()
        # Нижняя полоса карточки — фон без текста.
        x = image.width() // 2
        y = image.height() - 4
        return image.pixelColor(x, y).getRgb()[:3]

    def test_local_selectors_present_in_both_themes(self):
        for name in theme.THEMES:
            qss = theme.qss(name)
            self.assertIn("QFrame#measurementCard", qss, name)
            self.assertIn("QLabel#measurementValue", qss, name)
            # Общая тема segment-кнопок не должна исчезнуть.
            self.assertIn('QPushButton[segment="true"]:checked', qss, name)

    def test_card_background_differs_light_dark(self):
        self._apply_theme("Светлая")
        light = self._card_background()
        self._apply_theme("Тёмная")
        dark = self._card_background()
        self.assertNotEqual(light, dark, "фон карточки зависит от темы")
        self.assertGreater(sum(light), sum(dark),
                           "светлая карточка светлее тёмной")


if __name__ == "__main__":
    unittest.main(verbosity=2)
