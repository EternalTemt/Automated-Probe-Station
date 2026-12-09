"""Focused tests for chip-contact semantics and the single OP2 swap point.

No hardware: serial is mocked, GUI runs offscreen, all files are temporary.
Covers the full OP2 16x16 logical space, MD2 without swap, exact physical SET
bytes and ACK for manual Apply and measurement start, blocking of the Keithley
output on a mismatched ACK, invalid side/range/bool/fractional rejection before
I/O, logical confirmations, config roundtrip with AC1/BC2 and legacy 16,
special filename tokens, and JSON roundtrip / historic numeric read.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import contact_mapping  # noqa: E402
import PS as PS_module  # noqa: E402
from PS import MODE_SERIAL, PS  # noqa: E402
from ps_widget import PSWidget  # noqa: E402
from controller import Controller  # noqa: E402
from controller_widget import ControllerWidget  # noqa: E402
from measurement_file import (  # noqa: E402
    MeasurementError,
    build_document,
    is_measurement_candidate,
    read_measurement,
    write_measurement,
)

TMP_ROOT = "/tmp/opencode"
APP = None
OP2_A = ["AC1"] + list(range(1, 16))
OP2_B = ["BC2"] + list(range(1, 16))


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)


def tearDownModule() -> None:
    APP.setStyleSheet("")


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


class FakeKeithley:
    """Минимальный K2636B: запоминает включение/выключение output."""

    def __init__(self):
        self.outputA = False
        self.outputs = []
        self.voltages = []
        self.iv = (0.0, 0.0)

    def set_i_max_A(self, value):
        pass

    def set_output_A(self, on):
        self.outputs.append(bool(on))
        self.outputA = bool(on)

    def get_output_A(self):
        return self.outputA

    def set_voltage_A(self, value):
        self.voltages.append(value)

    def get_iv_A(self):
        return self.iv

    def set_output_B(self, on):
        self.outputs.append(bool(on))

    def get_output_B(self):
        return self.outputA

    def set_voltage_B(self, value):
        self.voltages.append(value)

    def get_iv_B(self):
        return self.iv


def start_params(tmp, chip="OP2", a="AC1", b=3):
    return {
        "sample": "S",
        "V1": -0.2,
        "V2": 0.2,
        "Vs": 0.2,
        "dt": 0.0,
        "i_max": 0.01,
        "scale": "lin",
        "chipType": chip,
        "contactA": a,
        "contactB": b,
        "session_dir": tmp,
    }


class TmpDirMixin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_cm_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)


class MappingTests(unittest.TestCase):
    def test_full_op2_cross_space_maps_to_board(self):
        for a in OP2_A:
            for b in OP2_B:
                expected_a = 16 if b == "BC2" else b
                expected_b = 16 if a == "AC1" else a
                with self.subTest(a=a, b=b):
                    self.assertEqual(
                        contact_mapping.to_board("OP2", a, b),
                        (expected_a, expected_b))

    def test_md2_never_swaps_and_allows_16(self):
        for a in range(1, 17):
            for b in range(1, 17):
                with self.subTest(a=a, b=b):
                    self.assertEqual(
                        contact_mapping.to_board("MD2", a, b), (a, b))

    def test_documented_examples(self):
        self.assertEqual(contact_mapping.to_board("OP2", "AC1", 3), (3, 16))
        self.assertEqual(contact_mapping.to_board("OP2", 3, "BC2"), (16, 3))
        self.assertEqual(contact_mapping.to_board("OP2", "AC1", "BC2"), (16, 16))
        self.assertEqual(contact_mapping.to_board("OP2", 3, 7), (7, 3))
        self.assertEqual(contact_mapping.to_board("MD2", 3, 7), (3, 7))

    def test_choices_and_legacy_16_normalization(self):
        self.assertEqual(contact_mapping.chip_choices("MD2", "A"),
                         list(range(1, 17)))
        self.assertEqual(contact_mapping.chip_choices("OP2", "A"), OP2_A)
        self.assertEqual(contact_mapping.chip_choices("OP2", "B"), OP2_B)
        self.assertEqual(
            contact_mapping.normalize_pair("OP2", 16, 16, legacy_16=True),
            ("AC1", "BC2"))
        with self.assertRaises(contact_mapping.ContactError):
            contact_mapping.normalize_pair("OP2", 16, 16, legacy_16=False)

    def test_invalid_contacts_rejected(self):
        cases = [
            ("OP2", "BC2", 3),
            ("OP2", 3, "AC1"),
            ("OP2", 17, 3),
            ("OP2", 3, 0),
            ("MD2", 0, 1),
            ("MD2", "AC1", 1),
            ("MD2", 3, "BC2"),
            ("MD2", True, 1),
            ("MD2", 3, False),
            ("MD2", 3.0, 1),
            ("MD2", 3.5, 1),
            ("OP2", 3, 2.5),
        ]
        for chip, a, b in cases:
            with self.subTest(chip=chip, a=a, b=b):
                with self.assertRaises(contact_mapping.ContactError):
                    contact_mapping.to_board(chip, a, b)


class PSIOTests(unittest.TestCase):
    def _connect(self, replies):
        serial_cls = fake_serial_class(replies)
        patcher = mock.patch.object(PS_module.serial, "Serial", serial_cls)
        patcher.start()
        self.addCleanup(patcher.stop)
        ps = PS(debug=False)
        ps.connect_port("COM7")
        self.assertTrue(ps.connected)
        return ps, serial_cls.instances[0]

    def test_manual_apply_op2_uses_physical_set_and_ack(self):
        for a, b, board in (
            ("AC1", 3, (3, 16)),
            (3, "BC2", (16, 3)),
            ("AC1", "BC2", (16, 16)),
            (3, 7, (7, 3)),
        ):
            with self.subTest(a=a, b=b):
                ps, device = self._connect([
                    b"PONG\n",
                    f"OK: SET A{board[0]} B{board[1]}\n".encode(),
                ])
                physical, logical = [], []
                ps.contactsChanged.connect(lambda x, y: physical.append((x, y)))
                ps.chipContactsChanged.connect(
                    lambda chip, x, y: logical.append((chip, x, y)))
                ps.apply_contacts("OP2", a, b)
                self.assertEqual(device.writes,
                                 [b"PING\n", f"SET {board[0]} {board[1]}\n".encode()])
                self.assertEqual(physical, [board])
                self.assertEqual(logical, [("OP2", a, b)])

    def test_mismatched_ack_fails_without_confirmation(self):
        ps, device = self._connect([b"PONG\n", b"OK: SET A3 B15\n"])
        physical, logical, errors = [], [], []
        ps.contactsChanged.connect(lambda x, y: physical.append((x, y)))
        ps.chipContactsChanged.connect(
            lambda chip, x, y: logical.append((chip, x, y)))
        ps.error.connect(errors.append)
        self.assertFalse(ps.set_contacts("AC1", 3, "OP2"))
        self.assertEqual(device.writes, [b"PING\n", b"SET 3 16\n"])
        self.assertEqual(physical, [])
        self.assertEqual(logical, [])
        self.assertTrue(errors)

    def test_invalid_contacts_rejected_before_any_io(self):
        ps, device = self._connect([b"PONG\n"])
        cases = [
            ("OP2", "BC2", 3),
            ("OP2", 3, "AC1"),
            ("OP2", 17, 3),
            ("OP2", 3, 0),
            ("MD2", 0, 1),
            ("MD2", "AC1", 1),
            ("MD2", True, 1),
            ("MD2", 3.0, 1),
            ("MD2", 3.5, 1),
        ]
        logical = []
        ps.chipContactsChanged.connect(
            lambda chip, a, b: logical.append((chip, a, b)))
        for chip, a, b in cases:
            with self.subTest(chip=chip, a=a, b=b):
                self.assertFalse(ps.set_contacts(a, b, chip))
        self.assertEqual(device.writes, [b"PING\n"],
                         "недопустимые контакты не должны уходить в порт")
        self.assertEqual(logical, [])

    def test_md2_numeric_including_16_no_swap(self):
        ps, device = self._connect([b"PONG\n", b"OK: SET A16 B7\n"])
        self.assertTrue(ps.set_contacts(16, 7, "MD2"))
        self.assertEqual(device.writes, [b"PING\n", b"SET 16 7\n"])

    def test_simulation_keeps_logical_and_physical_domains(self):
        ps = PS(debug=False)
        ps.connect()
        physical, logical = [], []
        ps.contactsChanged.connect(lambda x, y: physical.append((x, y)))
        ps.chipContactsChanged.connect(
            lambda chip, x, y: logical.append((chip, x, y)))
        self.assertTrue(ps.set_contacts("AC1", 3, "OP2"))
        self.assertEqual(physical, [(3, 16)])
        self.assertEqual(logical, [("OP2", "AC1", 3)])


class ControllerStartTests(TmpDirMixin):
    def _controller(self, replies):
        serial_cls = fake_serial_class(replies)
        patcher = mock.patch.object(PS_module.serial, "Serial", serial_cls)
        patcher.start()
        self.addCleanup(patcher.stop)
        ps = PS(debug=False)
        ps.connect_port("COM7")
        self.assertTrue(ps.connected)
        k = FakeKeithley()
        return Controller(k, ps), k, serial_cls.instances[0]

    def test_start_op2_sets_physical_pair_then_output(self):
        controller, k, device = self._controller(
            [b"PONG\n", b"OK: SET A3 B16\n"])
        failed = []
        controller.startFailed.connect(failed.append)
        controller.start(start_params(self.tmp))
        self.assertEqual(failed, [])
        self.assertEqual(device.writes,
                         [b"PING\n", b"SET 3 16\n"])
        self.assertEqual(k.outputs, [True],
                         "output включается после подтверждённого SET")
        self.assertEqual(controller.state, "measurements")
        controller.stop()

    def test_start_md2_16_no_swap(self):
        controller, k, device = self._controller(
            [b"PONG\n", b"OK: SET A16 B7\n"])
        controller.start(start_params(self.tmp, "MD2", 16, 7))
        self.assertEqual(device.writes, [b"PING\n", b"SET 16 7\n"])
        controller.stop()

    def test_mismatched_ack_blocks_keithley_output(self):
        controller, k, device = self._controller(
            [b"PONG\n", b"OK: SET A3 B1\n"])
        failed = []
        controller.startFailed.connect(failed.append)
        controller.start(start_params(self.tmp))
        self.assertTrue(failed)
        self.assertEqual(device.writes, [b"PING\n", b"SET 3 16\n"])
        self.assertEqual(k.outputs, [],
                         "при неверном ACK output не включается")
        self.assertEqual(controller.state, "idle")

    def test_saved_special_filename_and_logical_unswapped_json(self):
        controller, k, device = self._controller(
            [b"PONG\n", b"OK: SET A3 B16\n"])
        controller.start(start_params(self.tmp))
        controller.stop()
        files = [name for name in os.listdir(self.tmp) if name.endswith(".json")]
        self.assertEqual(len(files), 1, files)
        self.assertRegex(files[0], r"_AC1_B03\.json$")
        with open(os.path.join(self.tmp, files[0]), encoding="utf-8") as f:
            document = json.load(f)
        self.assertEqual(document["sample"]["contacts"],
                         {"A": "AC1", "B": 3},
                         "в JSON сохраняется логическая пара чипа, не board")


class PSWidgetConfigTests(TmpDirMixin):
    def setUp(self):
        super().setUp()
        self.psw = PSWidget()
        self.psw.show()
        self.cw = ControllerWidget(ps_widget=self.psw)
        self.cw.chipTypeChanged.connect(self.psw.set_chip_type)
        QApplication.processEvents()
        self.requests = []
        self.psw.requestApply.connect(
            lambda chip, a, b: self.requests.append(("apply", chip, a, b)))

    def tearDown(self):
        self.psw.hide()
        self.cw.hide()
        self.cw.deleteLater()
        self.psw.deleteLater()
        QApplication.processEvents()

    def test_op2_choices_and_mixed_logical_contacts(self):
        self.psw.set_chip_type("OP2")
        self.assertEqual([self.psw.combo_a.itemText(i)
                          for i in range(self.psw.combo_a.count())],
                         [contact_mapping.choice_label(v) for v in OP2_A])
        self.assertEqual([self.psw.combo_b.itemText(i)
                          for i in range(self.psw.combo_b.count())],
                         [contact_mapping.choice_label(v) for v in OP2_B])
        self.psw.combo_a.setCurrentText("AC1")
        self.psw.combo_b.setCurrentText("3")
        self.assertEqual(self.psw.get_contacts(), ("AC1", 3))
        self.psw.combo_a.setCurrentText("3")
        self.psw.combo_b.setCurrentText("BC2")
        self.assertEqual(self.psw.get_contacts(), (3, "BC2"))

    def test_md2_choices_include_16_without_swap(self):
        self.psw.set_chip_type("MD2")
        self.assertEqual(self.psw.combo_a.count(), 16)
        self.psw.set_contacts(16, 7)
        self.assertEqual(self.psw.get_contacts(), (16, 7))

    def test_config_roundtrip_specials_and_legacy_alias(self):
        cfg = {
            "limits": {
                "V_min": -40.0, "V_max": 40.0, "Vs_min": 0.001,
                "Vs_max": 2.0, "dt_min": 0.0, "dt_max": 60.0,
                "i_max_limit": 0.1,
            },
            "values": {
                "V1": -1.0, "V2": 1.0, "Vs": 0.1, "dt": 0.0,
                "i_max": 0.01, "chipType": "OP2",
                "contactA": "AC1", "contactB": 3, "scale": "lin",
            },
        }
        self.cw.apply_config(cfg)
        self.assertEqual(self.psw.get_contacts(), ("AC1", 3))

        cfg["values"]["contactA"] = 16
        cfg["values"]["contactB"] = 16
        self.cw.apply_config(cfg)
        self.assertEqual(self.psw.get_contacts(), ("AC1", "BC2"),
                         "старые OP2 16 читаются как AC1/BC2")

    def test_chip_switch_resets_confirmation_without_commands(self):
        self.psw.set_chip_type("MD2")
        self.psw.on_mode_changed(MODE_SERIAL)
        self.psw.on_chip_contacts_changed("MD2", 3, 4)
        self.assertEqual(self.psw.confirmed_label.text(), "Применено: A3 — B4")

        self.psw.set_chip_type("OP2")
        self.assertFalse(self.psw.confirmed_label.isVisible(),
                         "смена чипа сбрасывает подтверждённую подпись")
        self.psw.on_chip_contacts_changed("MD2", 5, 6)
        self.assertFalse(self.psw.confirmed_label.isVisible(),
                         "устаревший ответ другого чипа игнорируется")
        self.assertEqual(self.requests, [], "смена чипа не шлёт команды")

    def test_logical_confirmation_uses_exact_special_labels(self):
        self.psw.set_chip_type("OP2")
        self.psw.on_mode_changed(MODE_SERIAL)
        self.psw.on_chip_contacts_changed("OP2", "AC1", 3)
        text = self.psw.confirmed_label.text()
        self.assertEqual(text, "Применено: AC1 — B3")
        self.assertNotIn("AAC1", text)
        self.psw.on_chip_contacts_changed("OP2", 3, "BC2")
        self.assertEqual(self.psw.confirmed_label.text(),
                         "Применено: A3 — BC2")

    def test_selection_and_config_do_not_transmit(self):
        self.psw.set_chip_type("OP2")
        self.psw.combo_a.setCurrentText("AC1")
        self.psw.combo_b.setCurrentText(contact_mapping.choice_label(5))
        self.psw.set_contacts(3, "BC2")
        QApplication.processEvents()
        self.assertEqual(self.requests, [])


class MeasurementJsonTests(TmpDirMixin):
    def _document(self, chip="OP2", a="AC1", b=3, sample="S"):
        return build_document(
            sample=sample,
            chip_type=chip,
            contacts={"A": a, "B": b},
            settings={
                "channel": "A",
                "start_voltage_V": -1.0,
                "end_voltage_V": 1.0,
                "voltage_step_V": 0.1,
                "delay_s": 0.0,
                "current_limit_A": 0.01,
            },
            timing={
                "started_since_app_launch_s": 1.0,
                "saved_since_app_launch_s": 2.0,
            },
            voltages=(0.0,),
            currents=(0.0,),
        )

    def test_fresh_op2_document_keeps_named_contacts(self):
        document = self._document()
        self.assertEqual(document["sample"]["contacts"],
                         {"A": "AC1", "B": 3})
        path = os.path.join(self.tmp, "m.json")
        write_measurement(path, document)
        loaded = read_measurement(path)
        self.assertEqual(loaded.document["sample"]["contacts"],
                         {"A": "AC1", "B": 3})

    def test_build_document_normalizes_legacy_16_to_names(self):
        document = self._document(a=16, b=16)
        self.assertEqual(document["sample"]["contacts"],
                         {"A": "AC1", "B": "BC2"})

    def test_md2_document_keeps_integers_including_16(self):
        document = self._document("MD2", 16, 7)
        self.assertEqual(document["sample"]["contacts"], {"A": 16, "B": 7})

    def test_historic_op2_int16_readable_without_rewrite(self):
        document = self._document("MD2", 1, 2)
        document["sample"]["chip_type"] = "OP2"
        document["sample"]["contacts"] = {"A": 16, "B": 3}
        path = os.path.join(self.tmp, "old16.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        with open(path, "rb") as f:
            before = f.read()
        loaded = read_measurement(path)
        self.assertEqual(loaded.document["sample"]["contacts"],
                         {"A": 16, "B": 3})
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before, "старый файл не перезаписан")

    def test_wrong_side_special_rejected_in_document(self):
        document = self._document()
        document["sample"]["contacts"] = {"A": "BC2", "B": 3}
        with self.assertRaises(MeasurementError):
            write_measurement(os.path.join(self.tmp, "bad.json"), document)
        document["sample"]["contacts"] = {"A": "AC1", "B": "AC1"}
        with self.assertRaises(MeasurementError):
            write_measurement(os.path.join(self.tmp, "bad2.json"), document)

    def test_legacy_vac_still_readable(self):
        path = os.path.join(self.tmp, "old.vac")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"params": {}, "u": [0.0, 1.0], "i": [0.0, 0.1]}, f)
        loaded = read_measurement(path)
        self.assertEqual(list(loaded.voltages), [0.0, 1.0])
        self.assertEqual(list(loaded.currents), [0.0, 0.1])

    def test_special_filename_tokens_are_recognized_even_if_malformed(self):
        for name in (
            "2026-01-01_00-00-00_S_AC1_B03.json",
            "2026-01-01_00-00-00_S_A03_BC2.json",
            "2026-01-01_00-00-00_S_AC1_BC2.json",
        ):
            with self.subTest(name=name):
                path = os.path.join(self.tmp, name)
                with open(path, "w", encoding="utf-8") as f:
                    f.write("not json")
                self.assertTrue(is_measurement_candidate(path))

    def test_filename_tokens(self):
        self.assertEqual(contact_mapping.filename_token("A", 3), "A03")
        self.assertEqual(contact_mapping.filename_token("B", 7), "B07")
        self.assertEqual(contact_mapping.filename_token("A", "AC1"), "AC1")
        self.assertEqual(contact_mapping.filename_token("B", "BC2"), "BC2")
        self.assertNotEqual(contact_mapping.filename_token("A", "AC1"),
                            contact_mapping.filename_token("A", 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
