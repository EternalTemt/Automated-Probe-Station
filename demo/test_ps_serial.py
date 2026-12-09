import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import PS as PS_module  # noqa: E402
from PS import MODE_SERIAL, MODE_SIMULATION, PS  # noqa: E402
from ps_widget import PSWidget  # noqa: E402
from controller_widget import ControllerWidget  # noqa: E402
from session import Session  # noqa: E402
import theme  # noqa: E402

APP = None


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)


def fake_serial_class(replies):
    """Класс-замена serial.Serial с заранее заданными ответами readline."""
    class FakeSerial:
        instances = []
        reply_queue = list(replies)

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.writes = []
            self.closed = False
            self._replies = list(type(self).reply_queue)
            type(self).instances.append(self)

        def write(self, data):
            self.writes.append(data)
            return len(data)

        def flush(self):
            pass

        def readline(self):
            if not self._replies:
                return b""
            item = self._replies.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def close(self):
            self.closed = True

    return FakeSerial


class PSSerialTests(unittest.TestCase):
    def setUp(self):
        self.ps = PS(debug=False)
        self.errors = []
        self.contacts = []
        self.released = []
        self.status_lines = []
        self.logs = []
        self.finished = []
        self.ps.error.connect(self.errors.append)
        self.ps.contactsChanged.connect(
            lambda a, b: self.contacts.append((a, b)))
        self.ps.released.connect(lambda: self.released.append(True))
        self.ps.statusReceived.connect(self.status_lines.append)
        self.ps.logMessage.connect(self.logs.append)
        self.ps.operationFinished.connect(
            lambda op, ok: self.finished.append((op, ok)))

    def test_connect_handshake_settings_and_ping(self):
        serial_cls = fake_serial_class([b"PONG\r\n"])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")

        device = serial_cls.instances[0]
        self.assertEqual(device.kwargs["port"], "COM7")
        self.assertEqual(device.kwargs["baudrate"], 115200)
        self.assertEqual(device.kwargs["bytesize"], PS_module.serial.EIGHTBITS)
        self.assertEqual(device.kwargs["parity"], PS_module.serial.PARITY_NONE)
        self.assertEqual(device.kwargs["stopbits"], PS_module.serial.STOPBITS_ONE)
        self.assertEqual(device.kwargs["timeout"], 2.0)
        self.assertEqual(device.kwargs["write_timeout"], 2.0)
        self.assertEqual(device.writes, [b"PING\n"])
        self.assertTrue(self.ps.connected)
        self.assertEqual(self.ps.mode, MODE_SERIAL)
        self.assertIn(("connect", True), self.finished)

    def test_failed_handshake_never_becomes_simulation_success(self):
        serial_cls = fake_serial_class([b"NO-PONG\r\n"])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")

        device = serial_cls.instances[0]
        self.assertFalse(self.ps.connected)
        self.assertEqual(self.ps.mode, MODE_SERIAL)
        self.assertTrue(device.closed)
        self.assertIn(("connect", False), self.finished)

        ok = self.ps.set_contacts(1, 1)
        self.assertFalse(ok)
        self.assertEqual(device.writes, [b"PING\n"])
        self.assertEqual(self.contacts, [])
        self.assertTrue(self.errors)

    def test_set_command_and_ack_are_exact(self):
        serial_cls = fake_serial_class([b"PONG\n", b"OK: SET A1 B1\n"])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")
            ok = self.ps.set_contacts(1, 1)

        device = serial_cls.instances[0]
        self.assertTrue(ok)
        self.assertEqual(device.writes, [b"PING\n", b"SET 1 1\n"])
        self.assertEqual(self.contacts, [(1, 1)])
        self.assertFalse(self.errors)

    def test_set_ack_mismatch_fails(self):
        serial_cls = fake_serial_class([b"PONG\n", b"OK: SET A1 B2\n"])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")
            ok = self.ps.set_contacts(1, 1)

        self.assertFalse(ok)
        self.assertEqual(self.contacts, [])
        self.assertTrue(any("SET 1 1" in e for e in self.errors))

    def test_set_timeout_fails(self):
        serial_cls = fake_serial_class([b"PONG\n", b""])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")
            ok = self.ps.set_contacts(1, 1)

        self.assertFalse(ok)
        self.assertEqual(self.contacts, [])
        self.assertTrue(any("нет ответа" in e for e in self.errors))

    def test_serial_open_failure_stays_hardware_intent(self):
        class BrokenSerial:
            def __init__(self, **kwargs):
                raise PS_module.serial.SerialException("no port")

        with mock.patch.object(PS_module.serial, "Serial", BrokenSerial):
            self.ps.connect_port("COM7")

        self.assertFalse(self.ps.connected)
        self.assertEqual(self.ps.mode, MODE_SERIAL)
        self.assertIn(("connect", False), self.finished)
        self.assertFalse(self.ps.set_contacts(1, 1))
        self.assertEqual(self.contacts, [])
        self.assertTrue(self.errors)

    def test_status_is_passed_through_verbatim(self):
        line = "STATUS: A1 B1 DOOR=1"
        serial_cls = fake_serial_class([b"PONG\n", (line + "\r\n").encode()])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")
            self.ps.status()

        self.assertEqual(self.status_lines, [line])
        self.assertIn(("status", True), self.finished)
        self.assertEqual(serial_cls.instances[0].writes,
                         [b"PING\n", b"STATUS\n"])

    def test_real_release_does_not_fake_acknowledgement(self):
        serial_cls = fake_serial_class([b"PONG\n"])
        with mock.patch.object(PS_module.serial, "Serial", serial_cls):
            self.ps.connect_port("COM7")
            self.ps.release()
            self.ps.disconnect_port()

        device = serial_cls.instances[0]
        self.assertEqual(self.released, [])
        self.assertEqual(device.writes, [b"PING\n"])
        self.assertTrue(device.closed)
        self.assertTrue(any(
            "serial close does not release physical contacts; "
            "release command not configured" in line for line in self.logs))
        self.ps.close()
        self.assertEqual(self.released, [])

    def test_simulation_still_works(self):
        self.ps.connect()
        self.assertTrue(self.ps.connected)
        self.assertEqual(self.ps.mode, MODE_SIMULATION)
        self.assertTrue(self.ps.set_contacts(3, 4))
        self.assertEqual(self.contacts, [(3, 4)])
        self.ps.release()
        self.assertEqual(self.released, [True])


class PSWidgetGuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.session = Session(self.tmp.name)
        self.ps_widget = PSWidget()
        self.cw = ControllerWidget(ps_widget=self.ps_widget,
                                   session=self.session)
        self.ps_widget.busyChanged.connect(self.cw.set_manual_busy)
        self.ps_widget.set_chip_type("MD2")
        self.ps_widget.show()
        QApplication.processEvents()
        self.cw.radio_md2.click()
        self.cw.sample_edit.setText("TEST")
        self.requests = []
        self.ps_widget.requestApply.connect(
            lambda chip, a, b: self.requests.append(("apply", chip, a, b)))
        self.ps_widget.requestConnect.connect(
            lambda p: self.requests.append(("connect", p)))
        self.ps_widget.requestSimulation.connect(
            lambda: self.requests.append(("simulation",)))
        self.ps_widget.requestDisconnect.connect(
            lambda: self.requests.append(("disconnect",)))

    def tearDown(self):
        self.ps_widget.hide()
        self.cw.hide()
        self.cw.deleteLater()
        self.ps_widget.deleteLater()
        self.tmp.cleanup()

    def test_selection_emits_nothing_and_apply_sets_params(self):
        self.ps_widget.combo_a.setCurrentText("3")
        self.ps_widget.combo_b.setCurrentText("4")
        QApplication.processEvents()
        self.assertEqual(self.requests, [])
        self.assertTrue(self.cw.start_button.isEnabled())

        self.ps_widget.apply_button.click()
        self.assertEqual(self.requests, [("apply", "MD2", 3, 4)])
        self.assertTrue(self.ps_widget.is_busy())
        self.assertFalse(self.cw.start_button.isEnabled())
        self.assertFalse(self.ps_widget.apply_button.isEnabled())
        self.assertFalse(self.ps_widget.combo_a.isEnabled())

        self.ps_widget.on_operation_finished("apply", True)
        self.assertFalse(self.ps_widget.is_busy())
        self.assertTrue(self.cw.start_button.isEnabled())
        self.assertTrue(self.ps_widget.apply_button.isEnabled())

    def test_busy_connect_locks_start_and_failure_reenables(self):
        self.ps_widget.port_edit.setText("COM7")
        self.ps_widget.connect_button.click()
        self.assertEqual(self.requests, [("connect", "COM7")])
        self.assertFalse(self.cw.start_button.isEnabled())
        self.assertFalse(self.ps_widget.port_edit.isEnabled())
        self.ps_widget.on_operation_finished("connect", False)
        self.assertTrue(self.cw.start_button.isEnabled())
        self.assertTrue(self.ps_widget.port_edit.isEnabled())

    def test_measurement_disables_port_and_manual_commands(self):
        self.cw.on_started()
        self.cw.on_paused()
        for widget in (
            self.ps_widget.port_edit,
            self.ps_widget.connect_button,
            self.ps_widget.simulation_button,
            self.ps_widget.disconnect_button,
            self.ps_widget.ping_button,
            self.ps_widget.status_button,
            self.ps_widget.apply_button,
            self.ps_widget.combo_a,
            self.ps_widget.combo_b,
        ):
            self.assertFalse(widget.isEnabled())
        self.cw.on_stopped()
        for widget in (
            self.ps_widget.port_edit,
            self.ps_widget.connect_button,
            self.ps_widget.apply_button,
            self.ps_widget.combo_a,
        ):
            self.assertTrue(widget.isEnabled())

    def test_compact_panel_hides_port_and_diagnostics(self):
        psw = self.ps_widget
        check_row = (psw.combo_a, psw.combo_b, psw.apply_button)
        y_positions = {widget.geometry().center().y() for widget in check_row}
        self.assertEqual(len(y_positions), 1,
                         "A, B и «Применить» должны быть в одной строке")
        self.assertFalse(psw.diagnostics_content.isVisible(),
                         "диагностика закрыта по умолчанию")
        self.assertFalse(psw.port_edit.isVisibleTo(psw),
                         "поле порта не показывается на основной панели")
        self.assertFalse(psw.ping_button.isVisibleTo(psw),
                         "Ping не показывается на основной панели")
        self.assertIn("Настройки", psw.settings_button.toolTip())

        psw.on_mode_changed(MODE_SIMULATION)
        psw.on_connection_changed(True)
        self.assertEqual(psw.state_label.text(), "Симуляция")
        psw.on_connection_changed(False)
        self.assertEqual(psw.state_label.text(), "Не подключено")
        psw.on_mode_changed(MODE_SERIAL)
        psw.on_connection_changed(True)
        psw.port = "COM7"
        psw._refresh_status()
        self.assertEqual(psw.state_label.text(), "COM7 подключён")

    def test_confirmed_contacts_are_separate_from_selection(self):
        psw = self.ps_widget
        psw.on_mode_changed(MODE_SIMULATION)
        psw.on_connection_changed(True)
        psw.combo_a.setCurrentText("3")
        psw.combo_b.setCurrentText("4")
        self.assertFalse(psw.confirmed_label.isVisible(),
                         "выбор пары сам по себе не считается подтверждением")

        psw.on_chip_contacts_changed("MD2", 3, 4)
        self.assertTrue(psw.confirmed_label.isVisible())
        text = psw.confirmed_label.text()
        self.assertIn("Симуляция: A3", text)
        self.assertIn("не подтверждено оборудованием", text)

        psw.combo_a.setCurrentText("5")
        psw.combo_b.setCurrentText("6")
        self.assertIn("A3", psw.confirmed_label.text(),
                      "смена выбора не подменяет подтвержденную пару")
        self.assertEqual(self.requests, [], "выбор не отправляет команды SET")

        psw.on_mode_changed(MODE_SERIAL)
        self.assertFalse(psw.confirmed_label.isVisible(),
                         "смена режима сбрасывает подтверждение")
        psw.on_chip_contacts_changed("MD2", 5, 6)
        self.assertEqual(psw.confirmed_label.text(), "Применено: A5 — B6")
        psw.on_connection_changed(False)
        self.assertFalse(psw.confirmed_label.isVisible(),
                         "отключение сбрасывает подтверждение")

    def test_settings_dialog_busy_and_measurement_locks(self):
        psw = self.ps_widget
        psw.settings_button.click()
        QApplication.processEvents()
        self.assertTrue(psw.settings_dialog.isVisible(),
                        "кнопка ⚙ открывает диалог настроек")

        psw.port_edit.setText("COM7")
        psw.connect_button.click()
        self.assertEqual(self.requests, [("connect", "COM7")])
        self.assertTrue(psw.is_busy())
        self.assertFalse(psw.port_edit.isEnabled(),
                         "во время busy порт не меняется")
        self.assertFalse(psw.settings_button.isEnabled())
        self.assertFalse(self.cw.start_button.isEnabled(),
                         "busy PS сразу блокирует Start")
        psw.on_operation_finished("connect", False)
        self.assertTrue(psw.port_edit.isEnabled())

        self.cw.on_started()
        self.assertFalse(psw.settings_button.isEnabled(),
                         "во время измерения настройки заблокированы")
        self.assertFalse(psw.port_edit.isEnabled())
        self.assertFalse(psw.settings_dialog.isVisible(),
                         "открытый диалог скрывается при старте измерения")
        self.cw.on_stopped()
        self.assertTrue(psw.settings_button.isEnabled())

    def test_error_label_visible_with_closed_diagnostics(self):
        psw = self.ps_widget
        self.assertFalse(psw.diagnostics_content.isVisible())
        psw.on_error("нет связи с платой")
        self.assertTrue(psw.error_label.isVisible(),
                        "ошибка видна без раскрытия диагностики")
        self.assertIn("нет связи", psw.error_label.text())
        psw.on_status("STATUS: A1 B1 DOOR=1")
        self.assertEqual(psw.status_label.text(), "STATUS: A1 B1 DOOR=1")
        psw.on_log("RX: STATUS: A1 B1 DOOR=1")
        self.assertIn("STATUS: A1 B1 DOOR=1", psw.log.toPlainText())

    def test_shutdown_blocks_dialog_actions(self):
        psw = self.ps_widget
        psw.settings_button.click()
        QApplication.processEvents()
        self.assertTrue(psw.settings_dialog.isVisible())
        psw.port_edit.setText("COM7")
        psw.on_shutdown()
        self.assertFalse(psw.settings_dialog.isVisible())
        self.assertFalse(psw.settings_button.isEnabled())
        count = len(self.requests)
        psw._on_connect_clicked()
        psw._on_simulation_clicked()
        self.assertEqual(len(self.requests), count,
                         "после shutdown новые запросы не отправляются")

    def test_collected_params_carry_selected_contacts(self):
        self.ps_widget.combo_a.setCurrentText("5")
        self.ps_widget.combo_b.setCurrentText("6")
        params = self.cw._collect_params()
        self.assertIsNotNone(params)
        self.assertEqual(params["contactA"], 5)
        self.assertEqual(params["contactB"], 6)


class EditorHeightTests(unittest.TestCase):
    """Поля измерений не ниже потребности шрифта (в т.ч. с QSS-паддингом)."""

    def setUp(self):
        APP.setStyleSheet(theme.qss("Светлая"))
        self.widget = ControllerWidget()
        self.widget.show()
        QApplication.processEvents()

    def tearDown(self):
        self.widget.hide()
        self.widget.deleteLater()
        APP.setStyleSheet("")

    def test_editor_heights_cover_font_metrics(self):
        for widget in (
            self.widget.sample_edit,
            self.widget.v1_spin,
            self.widget.v2_spin,
            self.widget.vs_spin,
            self.widget.dt_spin,
            self.widget.i_max_spin,
        ):
            with self.subTest(widget=type(widget).__name__):
                self.assertGreaterEqual(widget.minimumHeight(),
                                        widget.fontMetrics().height())
                self.assertGreaterEqual(widget.height(),
                                        widget.fontMetrics().height())


if __name__ == "__main__":
    unittest.main(verbosity=2)
