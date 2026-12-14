"""Focused config/Session wiring tests (no hardware, no real VISA/serial).

``main.build_application`` is not used; ControllerWidget/PSWidget only repaint
and read/write temporary JSON. Covers global config as the only defaults and
limits source, full-path sample activation, local partial merge, OP2 legacy
special contacts, transactional rollback on bad activation, launch blocking on
an invalid active config, deferred edits during measurement, and launch paths
that keep an external active directory instead of recreating it in workdir.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from controller_widget import ControllerWidget  # noqa: E402
from controller import Controller  # noqa: E402
from ps_widget import PSWidget  # noqa: E402
from session import Session, default_config  # noqa: E402

TMP_ROOT = "/tmp/opencode"
APP = None


def setUpModule() -> None:
    global APP
    APP = QApplication.instance() or QApplication([])
    font = APP.font()
    font.setPointSize(12)
    APP.setFont(font)


def tearDownModule() -> None:
    APP.setStyleSheet("")


def write_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class SessionConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_cfg_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workdir = os.path.join(self.tmp, "work")
        os.makedirs(self.workdir)
        self.global_cfg = default_config()
        self.global_cfg["values"].update({
            "V1": -0.5,
            "V2": 0.7,
            "Vs": 0.05,
            "dt": 0.01,
            "i_max": 0.005,
            "chipType": "MD2",
            "contactA": 3,
            "contactB": 4,
            "scale": "log",
        })
        self.global_cfg["limits"].update({
            "V_min": -5.0,
            "V_max": 6.0,
            "Vs_min": 0.01,
            "Vs_max": 1.0,
            "dt_min": 0.0,
            "dt_max": 5.0,
            "i_max_limit": 0.02,
        })
        write_json(os.path.join(self.workdir, "config.json"), self.global_cfg)
        self.session = Session(self.workdir)

    def external(self, name: str, local: dict | None) -> str:
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        if local is not None:
            write_json(os.path.join(path, "local_config.json"), local)
        return path

    def test_local_partial_merges_global_and_keeps_global_limits(self):
        ext = self.external("PART", {"values": {"V1": -0.2}})
        changes, errors = [], []
        self.session.configChanged.connect(changes.append)
        self.session.configError.connect(errors.append)

        self.assertTrue(self.session.activate_directory(ext))
        cfg = self.session.config
        self.assertEqual(changes[-1]["values"]["V1"], -0.2)
        self.assertEqual(cfg["values"]["V1"], -0.2)
        self.assertEqual(cfg["values"]["V2"], 0.7, "остальное из global")
        self.assertEqual(cfg["values"]["chipType"], "MD2")
        self.assertEqual(cfg["limits"], self.global_cfg["limits"])
        self.assertEqual(self.session.active_directory, ext)
        self.assertEqual(
            self.session.active_config, os.path.join(ext, "local_config.json"))
        self.assertEqual(errors, [])

    def test_no_local_uses_global_without_creating_file(self):
        ext = self.external("EMPTY", None)
        self.assertTrue(self.session.activate_directory(ext))
        self.assertEqual(self.session.active_config,
                         os.path.join(self.workdir, "config.json"))
        self.assertFalse(os.path.exists(
            os.path.join(ext, "local_config.json")),
            "активация существующей папки не создаёт local_config")
        self.assertEqual(self.session.config["values"]["V1"], -0.5)

    def test_local_limits_may_not_widen_global(self):
        ext = self.external("WIDE", {"limits": {"V_max": 999.0}})
        self.assertFalse(self.session.activate_directory(ext))
        self.assertIn("limits", self.session.last_error)
        self.assertIsNone(self.session.active_directory)

    def test_op2_legacy_16_normalized_to_specials(self):
        ext = self.external("OP2", {"values": {
            "chipType": "OP2", "contactA": 16, "contactB": 3}})
        self.assertTrue(self.session.activate_directory(ext))
        values = self.session.config["values"]
        self.assertEqual((values["contactA"], values["contactB"]),
                         ("AC1", 3))

    def test_bad_activation_is_transactional(self):
        good = self.external("GOOD", {"values": {"V1": -0.1}})
        self.assertTrue(self.session.activate_directory(good))
        before_cfg = self.session.config
        before_dir = self.session.active_directory
        before_path = self.session.active_config

        bad = self.external("BAD", {"unknown": 1})
        errors = []
        self.session.configError.connect(errors.append)
        self.assertFalse(self.session.activate_directory(bad))
        self.assertTrue(errors)
        self.assertEqual(self.session.active_directory, before_dir)
        self.assertEqual(self.session.active_config, before_path)
        self.assertEqual(self.session.config, before_cfg)
        self.assertTrue(self.session.valid,
                        "неудачная активация не портит прежний валидный конфиг")

    def test_unknown_nonfinite_and_bool_are_errors(self):
        cases = [
            ({"values": {"dt": True}}, "число"),
            ({"values": {"V2": float("inf")}}, "число"),
            ({"values": {"V1": -0.1}, "note": "x"}, "раздел"),
        ]
        for index, (local, needle) in enumerate(cases):
            with self.subTest(local=local):
                ext = self.external(f"BAD{index}", local)
                self.assertFalse(self.session.activate_directory(ext))
                self.assertIn(needle, self.session.last_error)
                self.assertIsNone(self.session.active_directory)

    def test_prepare_measurement_reuses_active_external_path(self):
        psw = PSWidget()
        cw = ControllerWidget(ps_widget=psw, session=self.session)
        cw.chipTypeChanged.connect(psw.set_chip_type)
        self.addCleanup(self._dispose_widget, cw, psw)
        cw.radio_md2.click()

        ext = self.external("EXT", {"values": {"V1": -0.2}})
        self.session.directoryActivated.connect(cw.on_directory_activated)
        self.assertTrue(self.session.activate_directory(ext))
        self.assertEqual(cw.sample_edit.text(), "EXT")
        params = cw._collect_params()
        self.assertIsNotNone(params)
        self.assertEqual(params["session_dir"], ext)
        self.assertEqual(params["limits"], self.global_cfg["limits"])
        self.assertFalse(os.path.isdir(os.path.join(self.workdir, "EXT")),
                         "внешняя активная папка не пересоздаётся в workdir")

    def test_prepare_new_sample_creates_local_from_global(self):
        psw = PSWidget()
        cw = ControllerWidget(ps_widget=psw, session=self.session)
        cw.chipTypeChanged.connect(psw.set_chip_type)
        self.addCleanup(self._dispose_widget, cw, psw)
        cw.radio_md2.click()
        cw.sample_edit.setText("NEW")

        params = cw._collect_params()
        self.assertIsNotNone(params)
        expected = os.path.join(self.workdir, "NEW")
        self.assertEqual(params["session_dir"], expected)
        local = os.path.join(expected, "local_config.json")
        self.assertTrue(os.path.isfile(local))
        cfg = read_json(local)
        self.assertEqual(cfg["values"], self.global_cfg["values"])
        self.assertEqual(cfg["limits"], self.global_cfg["limits"])
        self.assertEqual(self.session.active_directory, expected)

    @staticmethod
    def _dispose_widget(cw, psw):
        cw.on_shutdown()
        cw.deleteLater()
        psw.deleteLater()
        QApplication.processEvents()


class ControllerLimitsTests(unittest.TestCase):
    def test_widget_initial_fields_come_from_default_config(self):
        cw = ControllerWidget()
        self.addCleanup(cw.deleteLater)
        cfg = default_config()
        self.assertEqual(cw.v1_spin.value(), cfg["values"]["V1"])
        self.assertEqual(cw.v2_spin.value(), cfg["values"]["V2"])
        self.assertEqual(cw.vs_spin.value(), cfg["values"]["Vs"])
        self.assertEqual(cw.dt_spin.value(), cfg["values"]["dt"])
        self.assertEqual(cw.i_max_spin.value(), cfg["values"]["i_max"])
        self.assertEqual(cw.v1_spin.minimum(), cfg["limits"]["V_min"])
        self.assertEqual(cw.v2_spin.maximum(), cfg["limits"]["V_max"])
        self.assertEqual(cw.i_max_spin.maximum(), cfg["limits"]["i_max_limit"])

    def test_controller_has_no_fallback_limits(self):
        params = {
            "sample": "S", "V1": -0.2, "V2": 0.2, "Vs": 0.2, "dt": 0.0,
            "i_max": 0.01, "scale": "lin", "chipType": "MD2",
            "contactA": 1, "contactB": 2, "session_dir": "/tmp",
            "limits": default_config()["limits"],
        }
        self.assertIsNone(Controller._validate(params))
        params.pop("limits")
        self.assertIn("лимит", Controller._validate(params))
        params["limits"] = {"V_min": -1.0}
        self.assertIn("лимит", Controller._validate(params))


class WidgetConfigStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_cfg_gui_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workdir = os.path.join(self.tmp, "work")
        os.makedirs(self.workdir)
        self.session = Session(self.workdir)
        self.psw = PSWidget()
        self.cw = ControllerWidget(ps_widget=self.psw, session=self.session)
        self.cw.chipTypeChanged.connect(self.psw.set_chip_type)
        self.session.configChanged.connect(self.cw.apply_config_safe)
        self.session.configError.connect(self.cw.on_config_error)
        self.session.directoryActivated.connect(self.cw.on_directory_activated)
        self.cw.show()
        QApplication.processEvents()
        self.ext = os.path.join(self.tmp, "SAMPLE")
        os.makedirs(self.ext)
        write_json(os.path.join(self.ext, "local_config.json"), {
            "values": {"V1": -0.3, "V2": 0.4}})
        self.assertTrue(self.session.activate_directory(self.ext))
        QApplication.processEvents()
        self.cw.sample_edit.setText("SAMPLE")
        self.cw._update_buttons()

    def tearDown(self):
        self.cw.on_shutdown()
        self.cw.hide()
        self.psw.hide()
        self.cw.deleteLater()
        self.psw.deleteLater()
        QApplication.processEvents()

    def test_invalid_active_edit_disables_launch_and_preserves_values(self):
        self.assertTrue(self.cw.start_button.isEnabled())
        before = self.cw.v1_spin.value()
        local = os.path.join(self.ext, "local_config.json")
        with open(local, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.session._on_file_changed(local)
        QApplication.processEvents()

        self.assertFalse(self.session.valid)
        self.assertFalse(self.cw._config_valid)
        self.assertFalse(self.cw.start_button.isEnabled(),
                         "невалидный активный конфиг запрещает запуск")
        self.assertTrue(self.cw.status_label.text())
        self.assertEqual(self.cw.v1_spin.value(), before,
                         "прежние значения не подменяются дефолтами")
        self.assertEqual(self.session.active_directory, self.ext)

    def test_valid_edit_is_deferred_until_stop(self):
        self.cw.on_started()
        old = self.cw.v1_spin.value()
        local = os.path.join(self.ext, "local_config.json")
        write_json(local, {"values": {"V1": -0.15, "V2": 0.4}})
        self.session._on_file_changed(local)
        QApplication.processEvents()
        self.assertEqual(self.cw.v1_spin.value(), old,
                         "во время измерения конфиг не применяется сразу")
        self.assertIsNotNone(self.cw._pending_config)

        self.cw.on_stopped()
        QApplication.processEvents()
        self.assertAlmostEqual(self.cw.v1_spin.value(), -0.15)
        self.assertIsNone(self.cw._pending_config)

    def test_fixing_file_reenables_launch(self):
        local = os.path.join(self.ext, "local_config.json")
        write_json(local, {"values": {"dt": True}})
        self.session._on_file_changed(local)
        self.assertFalse(self.cw.start_button.isEnabled())

        write_json(local, {"values": {"V1": -0.2, "V2": 0.4}})
        self.session._on_file_changed(local)
        QApplication.processEvents()
        self.assertTrue(self.session.valid)
        self.assertTrue(self.cw._config_valid)
        self.assertTrue(self.cw.start_button.isEnabled())
        self.assertAlmostEqual(self.cw.v1_spin.value(), -0.2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
