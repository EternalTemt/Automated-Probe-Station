"""Focused offscreen tests for the pair series (fake hardware only).

No VISA/serial device is opened and ``main.build_application`` is not used.
Covers: per-pair JSON files, output-off before each SET, 125 ms after SET ACK
before output on, pause/pending-edit/resume order, pause without a duplicate
sample, abort on unconfirmed output-off/save/i_max, stop during settling, and
the modeless series dialog (tiles from contact_mapping, select-all, immutable
fixed pairs, reopenable/blocked editing).
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

import contact_mapping  # noqa: E402
from controller import Controller, SETTLE_AFTER_SET_MS  # noqa: E402
from controller_widget import ControllerWidget  # noqa: E402
from K2636B import K2636B  # noqa: E402
from ps_widget import PSWidget  # noqa: E402
from series_dialog import (  # noqa: E402
    KIND_COMPLETED,
    KIND_CURRENT,
    KIND_PENDING,
    KIND_ROLE,
    SeriesDialog,
)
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


def wait_until(predicate, timeout: float = 6.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


class FakeKeithley:
    """Минимальный K2636B с подтверждаемым output и проверяемым i_max."""

    def __init__(self):
        self.outputA = False
        self.outputB = False
        self.voltageA = 0.0
        self.voltageB = 0.0
        self.state_override = None
        self.fail_voltage = False
        self.fail_iv = False
        self.iv_value = None
        self.output_history = []
        self.voltage_history = []

    def set_i_max_A(self, value):
        return True

    def set_i_max_B(self, value):
        return True

    def set_output_A(self, on):
        self.outputA = bool(on)
        self.output_history.append((bool(on), time.monotonic()))
        return True

    def set_output_B(self, on):
        self.outputB = bool(on)
        self.output_history.append((bool(on), time.monotonic()))
        return True

    def get_output_A(self):
        return self.outputA

    def get_output_B(self):
        return self.outputB

    def output_state(self, channel):
        if self.state_override is not None:
            return self.state_override
        return self.outputA if channel == "A" else self.outputB

    def set_voltage_A(self, value):
        if self.fail_voltage:
            return False
        self.voltageA = value
        self.voltage_history.append(value)
        return True

    def set_voltage_B(self, value):
        if self.fail_voltage:
            return False
        self.voltageB = value
        self.voltage_history.append(value)
        return True

    def get_iv_A(self):
        iv = self.get_iv_A_checked()
        return (0.0, 0.0) if iv is None else iv

    def get_iv_B(self):
        iv = self.get_iv_B_checked()
        return (0.0, 0.0) if iv is None else iv

    def get_iv_A_checked(self):
        if self.fail_iv:
            return None
        if self.iv_value is not None:
            return self.iv_value
        return (0.0, self.voltageA)

    def get_iv_B_checked(self):
        return self.get_iv_A_checked()


class FakePS:
    """Станция без serial: помнит уже подтверждённые SET."""

    def __init__(self):
        self.set_calls = []
        self.set_times = []
        self.fail_on_call = None

    def set_contacts(self, a, b, chip_type="MD2"):
        self.set_calls.append((a, b, chip_type))
        self.set_times.append(time.monotonic())
        return not (self.fail_on_call == len(self.set_calls))

    def connect(self):
        pass

    def release(self):
        pass

    def close(self):
        pass


def make_params(tmp, pairs, chip="MD2"):
    return {
        "sample": "SERIES",
        "V1": -0.2,
        "V2": 0.2,
        "Vs": 0.2,
        "dt": 0.0,
        "i_max": 0.01,
        "scale": "lin",
        "chipType": chip,
        "contactA": pairs[0][0],
        "contactB": pairs[0][1],
        "session_dir": tmp,
        "limits": default_config()["limits"],
        "pairs": list(pairs),
    }


class TmpDirMixin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_series_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def controller(self):
        k = FakeKeithley()
        ps = FakePS()
        controller = Controller(k, ps)
        return controller, k, ps

    def files(self, directory=None):
        directory = directory or self.tmp
        return sorted(name for name in os.listdir(directory)
                      if name.endswith(".json")
                      and name not in ("config.json", "local_config.json"))


class SeriesControllerTests(TmpDirMixin):
    def test_each_pair_saved_and_output_off_before_set(self):
        controller, k, ps = self.controller()
        pairs = [(0, 1), (1, 1), (2, 3)]
        snapshots, saved, stops, failures = [], [], [], []
        controller.seriesUpdated.connect(snapshots.append)
        controller.pairSaved.connect(saved.append)
        controller.stopDone.connect(stops.append)
        controller.startFailed.connect(failures.append)

        controller.start_series(make_params(self.tmp, pairs))
        self.assertTrue(wait_until(lambda: len(saved) == 3 and controller.state == "idle"),
                        f"saved={saved}, state={controller.state}")

        self.assertEqual(failures, [])
        self.assertEqual(len(stops), 1, "stopDone только в конце серии")
        self.assertEqual([call[:2] for call in ps.set_calls], pairs)
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(len(saved), 3)
        documents = []
        for name in self.files():
            with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
                documents.append(json.load(f))
        self.assertEqual(
            sorted(doc["sample"]["contacts"]["A"] for doc in documents),
            sorted(pair[0] for pair in pairs))
        self.assertEqual(
            sorted(doc["sample"]["contacts"]["B"] for doc in documents),
            sorted(pair[1] for pair in pairs))
        self.assertTrue(all(doc["schema_version"] == 2 for doc in documents))

        sets = list(ps.set_times)
        for index, set_time in enumerate(sets):
            earlier = [on for on, when in k.output_history if when <= set_time]
            self.assertTrue(earlier and earlier[-1] is False,
                            "перед SET output должен быть подтверждён выключенным")
            upper = sets[index + 1] if index + 1 < len(sets) else float("inf")
            enabled = [when for on, when in k.output_history
                       if on and set_time < when < upper]
            self.assertTrue(enabled, "output после SET включается")
            self.assertGreaterEqual(enabled[0] - set_time,
                                    SETTLE_AFTER_SET_MS / 1000.0 - 0.003,
                                    "125 мс после ACK SET")

        active = [s for s in snapshots if s["active"]]
        self.assertTrue(active)
        self.assertTrue(any(
            s["completed"] == [(0, 1)] and s["current"] == (1, 1)
            for s in active), "текущая/выполненные пары видны в снимке")
        self.assertEqual(snapshots[-1]["active"], False)
        self.assertEqual(snapshots[-1]["current"], None)

    def test_pause_edits_only_pending_and_applies_before_resume(self):
        controller, k, ps = self.controller()
        pairs = [(0, 1), (4, 5)]
        saved, errors, stops = [], [], []
        controller.pairSaved.connect(saved.append)
        controller.seriesError.connect(errors.append)
        controller.stopDone.connect(stops.append)
        controller.start_series(make_params(self.tmp, pairs))

        self.assertTrue(wait_until(lambda: len(ps.set_calls) == 1
                                   and controller._series_settling))
        controller.pause()
        self.assertEqual(controller.state, "waiting")
        self.assertFalse(k.outputA)
        calls_before = len(ps.set_calls)

        # Фиксированную пару менять нельзя.
        controller.set_series_pending([(0, 1)])
        self.assertTrue(errors, "текущая пара неизменяема")
        self.assertFalse(k.outputA)
        self.assertEqual(len(ps.set_calls), calls_before,
                         "на паузе физической коммутации нет")

        # Правка pending, затем resume — оба слота в одном порядке.
        controller.set_series_pending([(4, 5), (6, 7)])
        controller.resume()
        self.assertTrue(wait_until(lambda: len(saved) == 3
                                   and controller.state == "idle"),
                        f"saved={saved}, state={controller.state}")
        self.assertEqual([call[:2] for call in ps.set_calls],
                         [(0, 1), (4, 5), (6, 7)],
                         "resume продолжил текущую пару, затем новые pending")
        self.assertEqual(len(stops), 1)

    def test_reject_pending_edit_outside_pause(self):
        controller, k, ps = self.controller()
        errors = []
        controller.seriesError.connect(errors.append)
        controller.start_series(make_params(self.tmp, [(0, 1), (4, 5)]))
        controller.set_series_pending([(6, 7)])
        self.assertTrue(errors)
        self.assertTrue(wait_until(lambda: controller.state == "idle"))

    def test_pause_between_points_does_not_duplicate_sample(self):
        controller, k, ps = self.controller()
        expected = controller._build_sweep(-0.2, 0.2, 0.2)
        paused = []

        def on_point(u, i):
            if not paused:
                paused.append(True)
                controller.pause()

        controller.pointUpdated.connect(on_point)
        finished = []
        controller.finished.connect(lambda: finished.append(True))
        controller.start(make_params(self.tmp, [(0, 1)]))
        self.assertTrue(wait_until(lambda: controller.state == "waiting"))
        controller.resume()
        self.assertTrue(wait_until(lambda: finished))
        self.assertEqual(controller._u, expected,
                         "пауза между точкой и next_point не даёт дубля")
        self.assertEqual(len(controller._u), len(expected))

    def test_pause_before_first_point_does_not_invent_sample(self):
        controller, k, ps = self.controller()
        expected = controller._build_sweep(-0.2, 0.2, 0.2)
        controller.start(make_params(self.tmp, [(0, 1)]))
        controller.pause()
        self.assertEqual(controller.state, "waiting")
        # Дать уже поставленному в очередь next_point увидеть waiting.
        QApplication.processEvents()
        finished = []
        controller.finished.connect(lambda: finished.append(True))
        controller.resume()
        self.assertTrue(wait_until(lambda: finished))
        self.assertEqual(controller._u, expected)
        self.assertEqual(len(controller._u), len(expected))

    def test_unconfirmed_output_off_aborts_before_next_set(self):
        controller, k, ps = self.controller()
        failures, saved = [], []
        controller.startFailed.connect(failures.append)
        controller.pairSaved.connect(saved.append)
        pairs = [(0, 1), (3, 3)]
        # После первой пары прибор якобы не выключил output.
        controller.pointUpdated.connect(
            lambda u, i: setattr(k, "state_override", True))
        controller.start_series(make_params(self.tmp, pairs))

        self.assertTrue(wait_until(lambda: failures and controller.state == "idle"),
                        f"failures={failures}, state={controller.state}")
        self.assertEqual(len(ps.set_calls), 1, "следующий SET не отправляется")
        self.assertEqual(len(saved), 1, "выполненная пара сохранена")
        self.assertEqual(len(self.files()), 1)
        self.assertIn("output", failures[-1])

    def test_save_failure_does_not_start_next_pair(self):
        controller, k, ps = self.controller()
        failures, saved = [], []
        controller.startFailed.connect(failures.append)
        controller.pairSaved.connect(saved.append)
        original_save = controller._save
        calls = {"n": 0}

        def save():
            calls["n"] += 1
            if calls["n"] >= 2:
                raise OSError("нет места")
            return original_save()

        controller._save = save
        pairs = [(0, 1), (1, 2), (3, 4)]
        controller.start_series(make_params(self.tmp, pairs))
        self.assertTrue(wait_until(lambda: failures and controller.state == "idle"),
                        f"failures={failures}, state={controller.state}")
        self.assertEqual(len(ps.set_calls), 2,
                         "после ошибки сохранения третья пара не стартует")
        self.assertEqual(len(saved), 1, "первый файл остался")
        self.assertEqual(len(self.files()), 1)
        self.assertIn("сохран", failures[-1])

    def test_imax_aborts_whole_series(self):
        controller, k, ps = self.controller()
        failures, saved = [], []
        controller.startFailed.connect(failures.append)
        controller.pairSaved.connect(saved.append)
        k.iv_value = (0.02, 0.0)
        controller.start_series(make_params(self.tmp, [(0, 1), (1, 2)]))
        self.assertTrue(wait_until(lambda: failures and controller.state == "idle"),
                        f"failures={failures}, state={controller.state}")
        self.assertEqual(len(ps.set_calls), 1, "после i_max следующая пара не стартует")
        self.assertIn("i_max", failures[-1])
        self.assertEqual(len(saved), 1, "текущая пара сохранена частично")
        self.assertEqual(len(self.files()), 1)

    def test_stop_during_initial_settle_creates_no_empty_file(self):
        controller, k, ps = self.controller()
        stops = []
        controller.stopDone.connect(stops.append)
        controller.start_series(make_params(self.tmp, [(0, 1), (1, 2)]))
        self.assertTrue(controller._series_settling)
        controller.stop()
        self.assertEqual(controller.state, "idle")
        self.assertEqual(self.files(), [], "пара не начинала измерение — файла нет")
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0], "")
        self.assertEqual(len(ps.set_calls), 1, "после stop новых SET нет")


class SeriesDialogTests(unittest.TestCase):
    class Owner:
        def __init__(self):
            self.launches = []
            self.applied = []
            self.can_launch = True

        def series_edit_allowed(self):
            return True

        def series_can_launch(self):
            return self.can_launch

        def launch_series(self, pairs):
            self.launches.append(list(pairs))
            return True

        def apply_series_pending(self, pairs):
            self.applied.append(list(pairs))

    def setUp(self):
        self.owner = self.Owner()
        self.dialog = SeriesDialog(self.owner)
        self.dialog.show()
        QApplication.processEvents()

    def tearDown(self):
        self.dialog.hide()
        self.dialog.deleteLater()
        QApplication.processEvents()

    @staticmethod
    def _row_button_objects(layout):
        buttons = []
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is not None:
                buttons.extend(widget.findChildren(QPushButton))
        return buttons

    @classmethod
    def _row_buttons(cls, layout):
        return [button.text() for button in cls._row_button_objects(layout)]

    def test_tiles_exactly_follow_contact_mapping(self):
        for chip in ("MD2", "OP2"):
            self.dialog.set_chip_type(chip)
            QApplication.processEvents()
            self.assertEqual(
                self._row_buttons(self.dialog.a_holder),
                [contact_mapping.choice_label(v)
                 for v in contact_mapping.chip_choices(chip, "A")])
            self.assertEqual(
                self._row_buttons(self.dialog.b_holder),
                [contact_mapping.choice_label(v)
                 for v in contact_mapping.chip_choices(chip, "B")])

    def test_add_pair_after_a_then_b(self):
        self.dialog.set_chip_type("MD2")
        a_button = {b.text(): b for b in self._row_button_objects(
            self.dialog.a_holder)}["3"]
        b_button = {b.text(): b for b in self._row_button_objects(
            self.dialog.b_holder)}["4"]
        a_button.click()
        b_button.click()
        self.assertEqual(self.dialog._sel_a, 3)
        self.assertEqual(self.dialog._sel_b, 4)
        self.dialog._on_add_clicked()
        self.assertEqual(self.dialog._pending, [(3, 4)])
        self.assertTrue(self.dialog.start_button.isEnabled())

    def test_select_all_includes_equal_numbers_without_duplicates(self):
        self.dialog.set_chip_type("MD2")
        a_values = contact_mapping.chip_choices("MD2", "A")
        b_values = contact_mapping.chip_choices("MD2", "B")
        self.dialog._on_select_all_clicked()
        self.assertEqual(len(self.dialog._pending), len(a_values) * len(b_values))
        self.assertIn((3, 3), self.dialog._pending)
        self.assertEqual(len(set(self.dialog._pending)), len(self.dialog._pending))

    def test_remove_only_pending_and_fixed_are_immutable(self):
        self.dialog.set_chip_type("MD2")
        self.dialog.set_snapshot({
            "active": True, "paused": True, "index": 1, "total": 3,
            "completed": [(0, 1)], "current": (2, 2),
            "pending": [(3, 3), (4, 4)],
        })
        items = [self.dialog.queue.item(i)
                 for i in range(self.dialog.queue.count())]
        self.assertEqual([item.data(KIND_ROLE) for item in items],
                         [KIND_COMPLETED, KIND_CURRENT, KIND_PENDING,
                          KIND_PENDING])
        self.assertFalse(bool(items[0].flags() & Qt.ItemFlag.ItemIsSelectable))
        self.assertFalse(bool(items[1].flags() & Qt.ItemFlag.ItemIsSelectable))
        self.assertTrue(bool(items[2].flags() & Qt.ItemFlag.ItemIsSelectable))
        self.dialog._sel_a, self.dialog._sel_b = 1, 2
        self.dialog._update_selected_label()
        self.assertTrue(self.dialog.add_button.isEnabled())
        self.assertTrue(self.dialog.remove_button.isEnabled())

        items[2].setSelected(True)
        self.dialog._on_remove_clicked()
        self.assertEqual(self.dialog._pending, [(4, 4)])
        self.assertFalse(self.owner.applied)
        self.dialog.flush_pending()
        self.assertEqual(self.owner.applied[-1], [(4, 4)])
        self.assertFalse(self.dialog.add_button.isEnabled())

        self.dialog.set_snapshot({
            "active": True, "paused": False, "index": 1, "total": 3,
            "completed": [(0, 1)], "current": (2, 2),
            "pending": [(4, 4)],
        })
        self.assertFalse(self.dialog.add_button.isEnabled())
        self.assertFalse(self.dialog.select_all_button.isEnabled())
        self.assertFalse(self.dialog.remove_button.isEnabled())
        self.assertFalse(self.dialog.start_button.isEnabled())

    def test_select_all_excludes_fixed(self):
        self.dialog.set_chip_type("MD2")
        self.dialog.set_snapshot({
            "active": True, "paused": True, "index": 1, "total": 2,
            "completed": [(0, 1)], "current": (2, 2), "pending": [],
        })
        self.dialog._on_select_all_clicked()
        self.assertNotIn((0, 1), self.dialog._pending)
        self.assertNotIn((2, 2), self.dialog._pending)
        self.assertEqual(len(self.dialog._pending), 15 * 15 - 2)

    def test_inactive_snapshot_clears_current_and_queue(self):
        self.dialog.set_chip_type("MD2")
        self.dialog._pending = [(1, 1), (2, 2)]
        self.dialog._render_queue()
        self.dialog.set_snapshot({"active": False})
        self.assertEqual(self.dialog._pending, [])
        self.assertEqual(self.dialog.queue.count(), 0)
        self.assertIn("Текущей пары нет", self.dialog.current_label.text())

    def test_dialog_is_modeless(self):
        self.assertFalse(self.dialog.isModal())
        self.assertEqual(self.dialog.windowModality(), Qt.WindowModality.NonModal)


class SeriesWidgetTests(TmpDirMixin):
    def setUp(self):
        super().setUp()
        self.psw = PSWidget()
        self.session = Session(self.tmp)
        self.cw = ControllerWidget(ps_widget=self.psw, session=self.session)
        self.cw.chipTypeChanged.connect(self.psw.set_chip_type)
        self.cw.show()
        QApplication.processEvents()
        self.cw.sample_edit.setText("SERIES")
        self.cw.radio_md2.click()
        QApplication.processEvents()

    def tearDown(self):
        self.cw.on_shutdown()
        self.cw.hide()
        self.psw.hide()
        QApplication.processEvents()

    def test_launch_is_single_shot_and_main_controls_stay_available(self):
        started = []
        self.cw.sig_start_series.connect(started.append)
        self.assertTrue(self.cw.launch_series([(0, 1)]))
        self.assertEqual(len(started), 1)
        self.assertFalse(self.cw.launch_series([(0, 1)]),
                         "повторный запуск блокируется до ответа контроллера")

        self.cw.on_started()
        self.cw.on_series_updated({
            "active": True, "paused": False, "index": 0, "total": 2,
            "completed": [], "current": (0, 1), "pending": [(1, 2)],
        })
        self.assertTrue(self.cw.start_button.isEnabled(), "Pause доступен в серии")
        self.assertTrue(self.cw.stop_button.isEnabled(), "Stop доступен в серии")
        self.assertTrue(self.cw.series_button.isEnabled(),
                        "окно серии можно открыть повторно")
        self.assertFalse(self.cw.series_dialog.isModal())
        self.assertFalse(self.cw.series_dialog.start_button.isEnabled())

    def test_pending_signal_precedes_resume(self):
        order = []
        self.cw.sig_series_pending.connect(lambda pairs: order.append(("pending", pairs)))
        self.cw.sig_resume.connect(lambda: order.append(("resume", None)))
        self.cw.on_started()
        self.cw.on_series_updated({
            "active": True, "paused": True, "index": 0, "total": 3,
            "completed": [], "current": (0, 1), "pending": [(1, 2), (3, 4)],
        })
        self.cw.on_paused()
        dialog = self.cw.series_dialog
        for _ in range(2):
            dialog.queue.item(1).setSelected(True)
            dialog.remove_button.click()
        self.assertEqual(order, [])
        self.cw._on_start_clicked()
        self.assertEqual(order, [("pending", []), ("resume", None)])
        self.assertFalse(dialog.remove_button.isEnabled())

    def test_chip_change_clears_series_queue(self):
        self.cw.series_dialog.set_chip_type("MD2")
        self.cw.series_dialog._pending = [(1, 2)]
        self.cw.series_dialog._render_queue()
        self.cw.radio_op2.click()
        QApplication.processEvents()
        self.assertEqual(self.cw.series_dialog._pending, [])


class _SeriesEmitter(QObject):
    start = Signal(dict)


class _SeriesReceiver(QObject):
    def __init__(self):
        super().__init__()
        self.snapshots = []
        self.saved = []

    @Slot(object)
    def on_update(self, snapshot):
        self.snapshots.append(snapshot)

    @Slot(str)
    def on_saved(self, path):
        self.saved.append(path)


class SeriesWorkerThreadTests(TmpDirMixin):
    def test_series_uses_queued_worker_path(self):
        """Контроллер в QThread: таймер settle и снимки идут через очередь."""
        k = FakeKeithley()
        ps = FakePS()
        controller = Controller(k, ps)
        thread = QThread()
        controller.moveToThread(thread)
        emitter = _SeriesEmitter()
        receiver = _SeriesReceiver()
        emitter.start.connect(controller.start_series, Qt.ConnectionType.QueuedConnection)
        controller.seriesUpdated.connect(
            receiver.on_update, Qt.ConnectionType.QueuedConnection)
        controller.pairSaved.connect(
            receiver.on_saved, Qt.ConnectionType.QueuedConnection)
        thread.start()
        try:
            pairs = [(0, 1), (2, 2)]
            emitter.start.emit(make_params(self.tmp, pairs))
            self.assertTrue(
                wait_until(lambda: len(receiver.saved) == 2, timeout=8.0),
                f"saved={receiver.saved}")
            self.assertTrue(wait_until(lambda: receiver.snapshots
                                       and not receiver.snapshots[-1]["active"]))
            self.assertEqual([call[:2] for call in ps.set_calls], pairs)
            self.assertEqual(len(receiver.saved), 2)
            self.assertTrue(all(os.path.isfile(path) for path in receiver.saved))
        finally:
            thread.quit()
            self.assertTrue(thread.wait(5000))
            controller.deleteLater()
            emitter.deleteLater()
            receiver.deleteLater()
            QApplication.processEvents()


class KeithleyStatusTests(unittest.TestCase):
    def test_simulated_status_is_confirmed(self):
        k = K2636B(debug=False)
        k.opened = True
        k.simulated = True
        self.assertIs(k.output_state("A"), False)
        self.assertTrue(k.set_output_A(True))
        self.assertIs(k.output_state("A"), True)
        self.assertTrue(k.set_voltage_A(0.1))
        self.assertTrue(k.set_i_max_A(0.01))
        self.assertEqual(len(k.get_iv_A_checked()), 2)

    def test_real_read_failures_are_not_false_success(self):
        k = K2636B(debug=False)
        k.opened = True
        k.simulated = False

        class Broken:
            def write(self, _data):
                raise OSError("нет связи")

            def read(self):
                raise OSError("нет связи")

        k.k = Broken()
        self.assertIsNone(k.output_state("A"))
        self.assertFalse(k.set_voltage_A(0.1))
        self.assertFalse(k.set_i_max_A(0.01))
        self.assertIsNone(k.get_iv_A_checked())

    def test_malformed_iv_response_is_none(self):
        k = K2636B(debug=False)
        k.opened = True
        k.simulated = False

        class Odd:
            def write(self, _data):
                return None

            def read(self):
                return "1.0\n"

        k.k = Odd()
        self.assertIsNone(k.get_iv_A_checked())


if __name__ == "__main__":
    unittest.main(verbosity=2)
