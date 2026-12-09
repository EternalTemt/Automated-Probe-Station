"""Focused offscreen tests for the informational lid check on the STOP button.

In the real PS mode the right button is an idle "Проверка концевика" that can
be pressed repeatedly before a measurement. It sends STATUS through the
existing PSWidget busy gate and only updates an informational label above the
right button. The left START button is a normal one-click start and never
performs a forced lid check. No serial or VISA operation is allowed here.
"""

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest import mock  # noqa: E402

from PySide6.QtCore import QObject, QRect, Qt, Signal  # noqa: E402
from PySide6.QtGui import QFontMetrics  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import PS as PS_module  # noqa: E402
import theme  # noqa: E402
from PS import MODE_SERIAL, MODE_SIMULATION  # noqa: E402
from ps_widget import PSWidget  # noqa: E402
from controller_widget import (  # noqa: E402
    LID_CHECK_TEXT,
    LID_INSTALLED_TEXT,
    LID_OPEN_TEXT,
    LID_UNKNOWN_TEXT,
    PAUSE_TEXT,
    SERIAL_START_TEXT,
    START_TEXT,
    STOP_TEXT,
    ControllerWidget,
    parse_door_status,
)
from session import Session  # noqa: E402

APP = None
QC = Qt.ConnectionType.QueuedConnection

_SERIAL_PATCH = None
_PYVISA_PATCH = None


def _forbidden_serial(*args, **kwargs):
    raise AssertionError("serial.Serial must not be called by lid-check UI tests")


def _forbidden_visa(*args, **kwargs):
    raise AssertionError("pyvisa.ResourceManager must not be called by UI tests")


def setUpModule() -> None:
    global APP, _SERIAL_PATCH, _PYVISA_PATCH
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)
    _SERIAL_PATCH = mock.patch.object(
        PS_module.serial, "Serial", side_effect=_forbidden_serial)
    _SERIAL_PATCH.start()
    try:
        import pyvisa
    except ImportError:
        pass
    else:
        _PYVISA_PATCH = mock.patch.object(
            pyvisa, "ResourceManager", side_effect=_forbidden_visa)
        _PYVISA_PATCH.start()


def tearDownModule() -> None:
    if _SERIAL_PATCH is not None:
        _SERIAL_PATCH.stop()
    if _PYVISA_PATCH is not None:
        _PYVISA_PATCH.stop()
    APP.setStyleSheet("")


class FakePS(QObject):
    """Only signals used by main.wire; no transport is present."""

    modeChanged = Signal(str)
    connectionChanged = Signal(bool)
    statusReceived = Signal(str)
    operationFinished = Signal(str, bool)
    error = Signal(str)


class ParseDoorTests(unittest.TestCase):
    def test_only_exact_status_door_tokens_are_known(self):
        self.assertEqual(parse_door_status("STATUS: A1 B2 DOOR=0"), "0")
        self.assertEqual(parse_door_status("STATUS: A1 B2 DOOR=1"), "1")
        self.assertEqual(parse_door_status("STATUS A1 B2 DOOR=1"), "1")
        for text in (
            "STATUS: A1 B2 DOOR=10",
            "STATUS: A1 B2 DOOR=x",
            "STATUS: A1 B2",
            "DOOR=1",
            "STATUSX: A1 B2 DOOR=1",
            "STATUS: A1 B2 DOOR=1 DOOR=0",
            "",
            None,
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_door_status(text))


class LidCheckFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.session = Session(self.tmp.name)
        self.ps_widget = PSWidget()
        self.cw = ControllerWidget(ps_widget=self.ps_widget,
                                   session=self.session)
        self.fake = FakePS()
        self.requests = []
        self.starts = []
        self.samples = []
        self.stops = []

        self.ps_widget.requestStatus.connect(
            lambda: self.requests.append("STATUS"))
        self.ps_widget.busyChanged.connect(self.cw.set_manual_busy)
        self.cw.sig_start.connect(self.starts.append)
        self.cw.sampleStarted.connect(self.samples.append)
        self.cw.sig_stop.connect(lambda: self.stops.append(True))

        # Порядок как в main.wire: сначала итог крышки, потом снятие busy.
        self.fake.statusReceived.connect(self.ps_widget.on_status, QC)
        self.fake.statusReceived.connect(self.cw.on_ps_status_received, QC)
        self.fake.operationFinished.connect(
            self.cw.on_ps_operation_finished, QC)
        self.fake.operationFinished.connect(
            self.ps_widget.on_operation_finished, QC)
        self.fake.modeChanged.connect(self.ps_widget.on_mode_changed, QC)
        self.fake.modeChanged.connect(self.cw.on_ps_mode_changed, QC)
        self.fake.connectionChanged.connect(
            self.ps_widget.on_connection_changed, QC)
        self.fake.connectionChanged.connect(
            self.cw.on_ps_connection_changed, QC)
        self.fake.error.connect(self.ps_widget.on_error, QC)

        # Тип чипа в PSWidget нужен только для контактов; в самом
        # ControllerWidget тип чипа намеренно НЕ выбран: проверка концевика
        # не должна требовать ни образца, ни типа чипа.
        self.ps_widget.set_chip_type("MD2")
        self.cw.sample_edit.setText("TEST")
        self.cw.show()
        self.ps_widget.show()
        self.pump()

    def tearDown(self):
        self.ps_widget.hide()
        self.cw.hide()
        self.cw.deleteLater()
        self.ps_widget.deleteLater()
        self.pump()
        self.tmp.cleanup()

    def pump(self, times: int = 4) -> None:
        for _ in range(times):
            QApplication.processEvents()

    def enter_serial(self) -> None:
        self.fake.modeChanged.emit(MODE_SERIAL)
        self.fake.connectionChanged.emit(True)
        self.pump()

    def enter_simulation(self) -> None:
        self.fake.modeChanged.emit(MODE_SIMULATION)
        self.fake.connectionChanged.emit(True)
        self.pump()

    def reset_serial_cycle(self) -> None:
        if self.cw._state != "idle":
            self.cw.on_stopped()
        self.ps_widget.set_enabled(True)
        self.cw.on_ps_mode_changed(MODE_SERIAL)
        self.cw._invalidate_lid_check()
        self.starts.clear()
        self.samples.clear()
        self.requests.clear()
        self.stops.clear()
        self.pump()

    def respond(self, text, ok: bool = True) -> None:
        if text is not None:
            self.fake.statusReceived.emit(text)
        self.fake.operationFinished.emit("status", ok)
        self.pump()

    def begin_check(self) -> None:
        self.cw.stop_button.click()
        self.pump()
        self.assertEqual(self.requests, ["STATUS"])
        self.assertEqual(self.starts, [])
        self.assertTrue(self.cw._lid_pending)
        self.assertFalse(self.cw.stop_button.isEnabled())

    def complete_check(self, text: str) -> None:
        self.begin_check()
        self.respond(text)
        self.assertFalse(self.cw._lid_pending)
        self.assertTrue(self.cw.stop_button.isEnabled())
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)

    # ---- start и проверка независимы -----------------------------------------

    def test_serial_idle_start_is_one_click_without_status(self):
        self.cw.radio_md2.click()
        self.enter_serial()
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())

        self.cw.start_button.click()
        self.pump()
        self.assertEqual(self.requests, [],
                         "start не должен отправлять STATUS")
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.starts[0]["sample"], "TEST")
        self.assertEqual(self.samples, ["TEST"])
        self.assertFalse(self.cw._lid_pending)

        self.cw.on_started()
        self.assertEqual(self.cw.start_button.text(), PAUSE_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())

    def test_check_available_before_sample_and_chip_without_side_effects(self):
        self.enter_serial()
        self.cw.sample_edit.clear()
        self.pump()
        self.assertFalse(self.cw.start_button.isEnabled(),
                         "start по-прежнему требует образец")
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled(),
                        "проверка не требует образца/типа чипа")

        self.complete_check("STATUS: A1 B1 DOOR=1")
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT)
        self.assertEqual(self.starts, [])
        self.assertEqual(self.samples, [])
        self.assertFalse(os.path.isdir(os.path.join(self.tmp.name, "TEST")),
                         "проверка не создаёт папку образца")

    # ---- отображение DOOR -----------------------------------------------------

    def test_door_one_is_installed_and_door_zero_is_open(self):
        self.enter_serial()
        self.complete_check("STATUS: A1 B1 DOOR=1")
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT)
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)

        self.requests.clear()
        self.complete_check("STATUS: A1 B1 DOOR=0")
        self.assertEqual(self.cw.lid_label.text(), LID_OPEN_TEXT)
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertEqual(self.starts, [])

    def test_right_button_repeats_check_unknown_does_not_block_start(self):
        self.enter_serial()
        cases = (
            ("STATUS: A1 B1 DOOR=0", LID_OPEN_TEXT),
            ("STATUS: A1 B1 DOOR=1", LID_INSTALLED_TEXT),
            ("STATUS: A1 B1 DOOR=x", LID_UNKNOWN_TEXT),
            ("STATUS: A1 B1", LID_UNKNOWN_TEXT),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.requests.clear()
                self.begin_check()
                self.respond(text)
                self.assertEqual(self.requests, ["STATUS"])
                self.assertEqual(self.cw.lid_label.text(), expected)
                self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
                self.assertTrue(self.cw.stop_button.isEnabled())
                self.assertEqual(self.cw.start_button.text(),
                                 SERIAL_START_TEXT)
                self.assertEqual(self.starts, [])
                self.assertEqual(self.samples, [])

    def test_timeout_and_driver_error_are_unknown_without_start(self):
        for name in ("timeout/no reply", "driver error"):
            with self.subTest(case=name):
                self.reset_serial_cycle()
                self.begin_check()
                self.fake.error.emit("PS: нет ответа")
                self.respond(None, False)
                self.assertEqual(self.cw.lid_label.text(), LID_UNKNOWN_TEXT)
                self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
                self.assertTrue(self.cw.stop_button.isEnabled())
                self.assertEqual(self.starts, [])
                self.assertEqual(self.samples, [])

    def test_diagnostic_status_does_not_overwrite_result(self):
        self.enter_serial()
        self.complete_check("STATUS: A1 B1 DOOR=1")
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT)

        self.requests.clear()
        self.ps_widget._on_status_clicked()
        self.pump()
        self.assertEqual(self.requests, ["STATUS"])
        self.fake.statusReceived.emit("STATUS: A1 B1 DOOR=0")
        self.fake.operationFinished.emit("status", True)
        self.pump()
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT,
                         "диагностический STATUS не трогает результат")
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertEqual(self.starts, [])

    def test_start_keeps_result_and_stop_clears_it(self):
        self.enter_serial()
        self.complete_check("STATUS: A1 B1 DOOR=0")
        self.assertEqual(self.cw.lid_label.text(), LID_OPEN_TEXT)
        self.cw.radio_md2.click()

        self.requests.clear()
        self.cw.start_button.click()
        self.pump()
        self.assertEqual(self.requests, [])
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.cw.lid_label.text(), LID_OPEN_TEXT,
                         "start не стирает последний информационный итог")

        self.cw.on_started()
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertEqual(self.cw.lid_label.text(), LID_OPEN_TEXT)

        self.cw.on_stopped()
        self.assertEqual(self.cw.lid_label.text(), "")
        self.assertFalse(self.cw.lid_label.isVisibleTo(self.cw))
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)

    # ---- stop во время измерения/паузы ---------------------------------------

    def test_right_button_stop_during_measurement_and_pause_emits_stop_only(self):
        self.enter_serial()
        self.cw.on_started()
        self.assertEqual(self.cw.start_button.text(), PAUSE_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())
        self.stops.clear()
        self.requests.clear()

        self.cw.stop_button.click()
        self.pump()
        self.assertEqual(self.stops, [True])
        self.assertEqual(self.requests, [],
                         "во время измерения правая кнопка не шлёт STATUS")

        self.cw.on_paused()
        self.assertEqual(self.cw.start_button.text(), "resume")
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())
        self.cw.stop_button.click()
        self.pump()
        self.assertEqual(self.stops, [True, True])
        self.assertEqual(self.requests, [])

    def test_stop_and_rejected_start_return_to_check_and_clear_stale(self):
        self.enter_serial()
        self.complete_check("STATUS: A1 B1 DOOR=1")
        self.cw.on_started()
        self.cw.on_stopped()
        self.assertEqual(self.cw.lid_label.text(), "")
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)

        self.complete_check("STATUS: A1 B1 DOOR=0")
        self.assertEqual(self.cw.lid_label.text(), LID_OPEN_TEXT)
        self.cw.on_start_failed("ошибка запуска")
        self.assertEqual(self.cw.lid_label.text(), "")
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)

    # ---- симуляция ------------------------------------------------------------

    def test_simulation_keeps_ordinary_start_and_disabled_idle_stop(self):
        self.enter_simulation()
        self.assertEqual(self.cw.start_button.text(), START_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertFalse(self.cw.stop_button.isEnabled())

        self.cw.radio_md2.click()
        self.cw.start_button.click()
        self.pump()
        self.assertEqual(self.requests, [])
        self.assertEqual(len(self.starts), 1)

        self.cw.on_started()
        self.assertEqual(self.cw.start_button.text(), PAUSE_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())
        self.stops.clear()
        self.cw.stop_button.click()
        self.pump()
        self.assertEqual(self.stops, [True])
        self.assertEqual(self.requests, [])

        self.cw.on_stopped()
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertFalse(self.cw.stop_button.isEnabled())

    # ---- смена режима/переподключение/поздние ответы -------------------------

    def test_mode_change_to_simulation_ignores_stale_reply(self):
        self.enter_serial()
        self.begin_check()
        self.fake.modeChanged.emit(MODE_SIMULATION)
        self.fake.connectionChanged.emit(True)
        self.pump()
        self.assertEqual(self.cw.start_button.text(), START_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertFalse(self.cw.stop_button.isEnabled())
        self.assertFalse(self.cw._lid_pending)

        self.respond("STATUS: A1 B1 DOOR=1", True)
        self.assertEqual(self.cw.lid_label.text(), "")
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)
        self.assertEqual(self.starts, [])

    def test_same_mode_reconnect_ignores_stale_reply_then_new_check(self):
        self.enter_serial()
        self.begin_check()
        self.fake.modeChanged.emit(MODE_SERIAL)
        self.fake.connectionChanged.emit(False)
        self.fake.connectionChanged.emit(True)
        self.pump()
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertFalse(self.cw._lid_pending)

        self.respond("STATUS: A1 B1 DOOR=1", True)
        self.assertEqual(self.cw.lid_label.text(), "",
                         "старый ответ не должен обновлять подпись")
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)

        # Старое завершение уже сняло busy; новый запрос допустим.
        self.requests.clear()
        self.begin_check()
        self.respond("STATUS: A1 B1 DOOR=1", True)
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT)
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)

    def test_status_received_alone_keeps_check_disabled_until_completion(self):
        self.enter_serial()
        self.begin_check()
        self.fake.statusReceived.emit("STATUS: A1 B1 DOOR=1")
        self.pump()

        self.assertFalse(self.cw._lid_pending)
        self.assertTrue(self.ps_widget.is_busy())
        self.assertEqual(self.cw.lid_label.text(), LID_INSTALLED_TEXT)
        self.assertFalse(self.cw.stop_button.isEnabled(),
                         "до operationFinished busy ещё держит кнопку")

        self.fake.operationFinished.emit("status", True)
        self.pump()
        self.assertFalse(self.ps_widget.is_busy())
        self.assertTrue(self.cw.stop_button.isEnabled())
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)

    def test_shutdown_during_pending_ignores_late_callbacks_and_handlers(self):
        self.enter_serial()
        self.begin_check()
        self.cw.on_shutdown()
        self.assertTrue(self.cw._shutdown)
        self.assertFalse(self.cw.isEnabled())
        self.assertFalse(self.cw._lid_pending)

        # Поздние ответ, завершение и busy=False не должны включить кнопки;
        # прямые вызовы слотов тоже ничего не шлют.
        self.fake.statusReceived.emit("STATUS: A1 B1 DOOR=1")
        self.fake.operationFinished.emit("status", True)
        self.ps_widget.busyChanged.emit(False)
        self.cw.on_stopped()
        self.cw._on_start_clicked()
        self.cw._on_stop_clicked()
        self.pump()

        self.assertFalse(self.cw._lid_pending)
        self.assertEqual(self.cw.lid_label.text(), "")
        self.assertFalse(self.cw.start_button.isEnabled())
        self.assertFalse(self.cw.stop_button.isEnabled())
        self.assertEqual(self.starts, [])
        self.assertEqual(self.stops, [])

    def test_manual_busy_blocks_start_and_check(self):
        self.enter_serial()
        self.ps_widget.combo_a.setCurrentText("0")
        self.ps_widget.combo_b.setCurrentText("1")
        self.ps_widget.apply_button.click()
        self.pump()
        self.assertTrue(self.ps_widget.is_busy())
        self.assertFalse(self.cw.start_button.isEnabled())
        self.assertFalse(self.cw.stop_button.isEnabled())

        self.cw._on_start_clicked()
        self.pump()
        self.assertEqual(self.requests, [],
                         "при занятом PS STATUS не отправляется")
        self.assertEqual(self.starts, [])
        self.assertFalse(self.cw._lid_pending)
        self.assertFalse(self.ps_widget.request_lid_status())

        self.ps_widget.on_operation_finished("apply", True)
        self.pump()
        self.assertTrue(self.cw.start_button.isEnabled())
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)
        self.assertTrue(self.cw.stop_button.isEnabled())


class LidLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ps_widget = PSWidget()
        self.cw = ControllerWidget(ps_widget=self.ps_widget,
                                   session=Session(self.tmp.name))
        self.ps_widget.set_chip_type("MD2")
        self.cw.radio_md2.click()
        self.cw.sample_edit.setText("TEST")
        self.cw.show()
        self.pump()

    def tearDown(self):
        self.cw.hide()
        self.cw.deleteLater()
        APP.setStyleSheet("")
        self.pump()
        self.tmp.cleanup()

    def pump(self) -> None:
        for _ in range(4):
            QApplication.processEvents()

    def _rect(self, widget) -> QRect:
        top_left = widget.mapTo(self.cw, widget.rect().topLeft())
        return QRect(top_left, widget.size())

    def _assert_captions_fit(self) -> None:
        for button in (self.cw.start_button, self.cw.stop_button):
            fm = QFontMetrics(button.font())
            self.assertGreaterEqual(
                button.width(),
                fm.horizontalAdvance(button.text()) + 20,
                f"подпись {button.text()!r} обрезана")

    def test_label_centered_over_stop_and_captions_fit_both_themes(self):
        self.cw.on_ps_mode_changed(MODE_SERIAL)
        self.cw._set_lid_text(LID_INSTALLED_TEXT)
        self.cw._update_buttons()
        self.assertEqual(self.cw.start_button.text(), SERIAL_START_TEXT)
        self.assertEqual(self.cw.stop_button.text(), LID_CHECK_TEXT)

        for theme_name in theme.THEMES:
            APP.setStyleSheet(theme.qss(theme_name))
            self.cw.ensurePolished()
            self.pump()
            for width in (300, 320):
                with self.subTest(theme=theme_name, width=width):
                    self.cw.resize(width, max(420, self.cw.sizeHint().height()))
                    self.pump()
                    self.assertEqual(self.cw.width(), width)

                    label = self._rect(self.cw.lid_label)
                    start = self._rect(self.cw.start_button)
                    stop = self._rect(self.cw.stop_button)
                    self.assertLessEqual(label.bottom(), stop.top() + 1,
                                         "подпись должна быть над stop")
                    self.assertLessEqual(
                        abs(label.center().x() - stop.center().x()), 2,
                        "подпись центрирована над правой кнопкой")
                    for rect in (label, start, stop):
                        self.assertGreaterEqual(rect.left(), 0)
                        self.assertLessEqual(rect.right(), self.cw.width())

                    self._assert_captions_fit()
                    self.assertGreaterEqual(
                        self.cw.lid_label.width(),
                        self.cw.lid_label.minimumSizeHint().width())
                    self.assertGreaterEqual(
                        self.cw.lid_label.height(),
                        self.cw.lid_label.heightForWidth(
                            self.cw.lid_label.width()))

        APP.setStyleSheet("")

    def test_measurement_captions_fit_300_320_both_themes(self):
        self.cw.on_ps_mode_changed(MODE_SERIAL)
        self.cw.on_started()
        self.assertEqual(self.cw.start_button.text(), PAUSE_TEXT)
        self.assertEqual(self.cw.stop_button.text(), STOP_TEXT)

        for theme_name in theme.THEMES:
            APP.setStyleSheet(theme.qss(theme_name))
            self.cw.ensurePolished()
            self.pump()
            for width in (300, 320):
                with self.subTest(theme=theme_name, width=width):
                    self.cw.resize(width, max(420, self.cw.sizeHint().height()))
                    self.pump()
                    self.assertEqual(self.cw.width(), width)
                    self._assert_captions_fit()
        APP.setStyleSheet("")


if __name__ == "__main__":
    unittest.main(verbosity=2)
