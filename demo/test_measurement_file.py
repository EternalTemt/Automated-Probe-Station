"""Focused tests for the unified measurement file format.

Covers canonical schema v2 serialization/roundtrip (parallel voltage_V/current_A
arrays), precision, empty results, validation failures (count/length mismatch,
non-finite, bool-as-number, unknown version), historical schema v1 points
compatibility, legacy .vac compatibility, atomic no-overwrite writes, and
history discovery of new JSON + old VAC while excluding configs/arbitrary JSON.

No hardware and no real sample data: only temp dirs under /tmp/opencode.
"""

import errno
import json
import math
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

from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from graph_widget import Graph  # noqa: E402
from history_widget import History  # noqa: E402
from measurement_file import (  # noqa: E402
    MeasurementError,
    build_document,
    is_measurement_candidate,
    read_curves,
    read_measurement,
    validate_document,
    write_measurement,
)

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


def make_document(voltages=(-1.0, 0.0, 1.0), currents=(-1.2e-9, 0.0, 2.4e-9), **overrides):
    kwargs = dict(
        sample="SAMPLE",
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
            "started_since_app_launch_s": 12.5,
            "saved_since_app_launch_s": 13.7,
        },
        voltages=voltages,
        currents=currents,
    )
    kwargs.update(overrides)
    return build_document(**kwargs)


class TmpDirMixin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aps_mf_", dir=TMP_ROOT)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def path(self, name: str) -> str:
        return os.path.join(self.tmp, name)


class CanonicalFormatTests(TmpDirMixin):
    def test_roundtrip_preserves_real_floats(self):
        voltages = [-1.2345678901234567e-12, 0.0, 1.0000000000000002]
        currents = [-3.141592653589793e-09, 1e-300, 2.5]
        document = make_document(voltages=voltages, currents=currents)
        path = self.path("m.json")
        write_measurement(path, document)

        loaded = read_measurement(path)
        self.assertEqual(loaded.format, "schema2")
        self.assertEqual(list(loaded.voltages), voltages)
        self.assertEqual(list(loaded.currents), currents)
        self.assertEqual(loaded.sample_name, "SAMPLE")
        u, i = read_curves(path)
        self.assertEqual(u, voltages)
        self.assertEqual(i, currents)

        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.endswith("\n"), "файл оканчивается переводом строки")
        raw = json.loads(text)
        self.assertEqual(raw["schema_version"], 2)
        self.assertEqual(set(raw["results"]),
                         {"point_count", "voltage_V", "current_A"})
        for key in ("voltage_V", "current_A"):
            self.assertTrue(all(isinstance(value, (int, float))
                                and not isinstance(value, bool)
                                for value in raw["results"][key]),
                            f"results.{key}: JSON-числа, не строки")
        self.assertIn(repr(voltages[0]), text, "float не урезан до 6e")

    def test_cyrillic_is_utf8_not_ascii_escaped(self):
        document = make_document(sample="образец")
        path = self.path("cyr.json")
        write_measurement(path, document)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("образец", text)
        self.assertNotIn("\\u043e", text)

    def test_empty_measurement_is_valid(self):
        document = make_document(voltages=(), currents=())
        self.assertEqual(document["results"]["point_count"], 0)
        self.assertEqual(document["results"]["voltage_V"], [])
        self.assertEqual(document["results"]["current_A"], [])
        path = self.path("empty.json")
        write_measurement(path, document)
        loaded = read_measurement(path)
        self.assertEqual(loaded.voltages, ())
        self.assertEqual(loaded.currents, ())

    def test_unequal_u_i_lengths_rejected(self):
        with self.assertRaises(MeasurementError):
            make_document(voltages=(0.0, 1.0), currents=(0.0,))

    def test_nonfinite_measurement_rejected(self):
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                with self.assertRaises(MeasurementError):
                    make_document(voltages=(0.0,), currents=(bad,))

    def test_huge_int_overflow_normalized_to_measurement_error(self):
        with self.assertRaises(MeasurementError):
            make_document(voltages=(10 ** 400,), currents=(0.0,))

        document = make_document()
        document = json.loads(json.dumps(document))
        document["results"]["voltage_V"][0] = 10 ** 400
        path = self.path("huge.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_count_mismatch_rejected_on_read(self):
        document = make_document()
        document = json.loads(json.dumps(document))
        document["results"]["point_count"] += 1
        path = self.path("count.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_unknown_schema_version_rejected(self):
        document = make_document()
        document = json.loads(json.dumps(document))
        document["schema_version"] = 99
        path = self.path("v99.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_missing_schema_version_rejected(self):
        document = make_document()
        document = json.loads(json.dumps(document))
        document.pop("schema_version")
        with self.assertRaises(MeasurementError):
            validate_document(document)
        path = self.path("noversion.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(document, f)
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_invalid_structure_and_types_rejected(self):
        base = make_document()
        cases = []

        missing_sample = json.loads(json.dumps(base))
        missing_sample.pop("sample")
        cases.append(missing_sample)

        bool_contact = json.loads(json.dumps(base))
        bool_contact["sample"]["contacts"]["A"] = True
        cases.append(bool_contact)

        string_point = json.loads(json.dumps(base))
        string_point["results"]["voltage_V"][0] = "0.0"
        cases.append(string_point)

        bool_value = json.loads(json.dumps(base))
        bool_value["results"]["current_A"][0] = True
        cases.append(bool_value)

        short_array = json.loads(json.dumps(base))
        short_array["results"]["current_A"] = short_array["results"]["current_A"][:-1]
        cases.append(short_array)

        missing_array = json.loads(json.dumps(base))
        missing_array["results"].pop("current_A")
        cases.append(missing_array)

        missing_count = json.loads(json.dumps(base))
        missing_count["results"].pop("point_count")
        cases.append(missing_count)

        bad_channel = json.loads(json.dumps(base))
        bad_channel["settings"]["channel"] = "C"
        cases.append(bad_channel)

        bad_timing = json.loads(json.dumps(base))
        bad_timing["timing"]["saved_since_app_launch_s"] = 1.0
        cases.append(bad_timing)

        old_contacts = json.loads(json.dumps(base))
        old_contacts["sample"]["contacts"] = {"A": 99, "B": 2}
        cases.append(old_contacts)

        for index, document in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(MeasurementError):
                    validate_document(document)


class SchemaVersionTests(TmpDirMixin):
    def test_new_document_is_v2_arrays(self):
        document = make_document(voltages=(-1.5, 0.0, 0.25),
                                 currents=(-1e-12, 0.0, 2.5e-9))
        self.assertEqual(document["schema_version"], 2)
        self.assertEqual(set(document["results"]),
                         {"point_count", "voltage_V", "current_A"})
        self.assertEqual(document["results"]["voltage_V"],
                         [-1.5, 0.0, 0.25])
        self.assertEqual(document["results"]["current_A"],
                         [-1e-12, 0.0, 2.5e-9])
        self.assertEqual(document["results"]["point_count"], 3)

    def test_negative_and_tiny_float_precision_roundtrip(self):
        voltages = [-1.2345678901234567e-12, -1e-300, 0.0]
        currents = [-3.141592653589793e-09, -2.5e-320, 1e-300]
        path = self.path("precise.json")
        write_measurement(path, make_document(voltages=voltages, currents=currents))
        loaded = read_measurement(path)
        self.assertEqual(list(loaded.voltages), voltages)
        self.assertEqual(list(loaded.currents), currents)

    def test_writer_rejects_historical_v1(self):
        document = make_document()
        document["schema_version"] = 1
        document["results"] = {
            "point_count": 1,
            "points": [{"voltage_V": 0.0, "current_A": 0.0}],
        }
        path = self.path("v1_write.json")
        with self.assertRaises(MeasurementError):
            write_measurement(path, document)
        self.assertFalse(os.path.exists(path))

    def test_historical_v1_points_still_read(self):
        path = self.path("v1.json")
        base = make_document()
        with open(path, "w", encoding="utf-8") as f:
            json.dump({
                "schema_version": 1,
                "sample": base["sample"],
                "settings": base["settings"],
                "timing": base["timing"],
                "results": {
                    "point_count": 2,
                    "points": [
                        {"voltage_V": -1.0, "current_A": -1.2e-9},
                        {"voltage_V": 0.0, "current_A": 2.4e-9},
                    ],
                },
            }, f)
        loaded = read_measurement(path)
        self.assertEqual(loaded.format, "schema1")
        self.assertEqual(list(loaded.voltages), [-1.0, 0.0])
        self.assertEqual(list(loaded.currents), [-1.2e-9, 2.4e-9])
        self.assertEqual(loaded.document["schema_version"], 1)


class LegacyCompatibilityTests(TmpDirMixin):
    def test_columns_data_strings_and_floats(self):
        path = self.path("old.vac")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({
                "params": {"sample": "OLD", "chipType": "MD2"},
                "columns": ["V", "I"],
                "data": [["-1.000000e+00", "-1.200000e-09"], [0.1, 2.4e-9]],
            }, f)
        loaded = read_measurement(path)
        self.assertEqual(loaded.format, "vac_legacy")
        self.assertEqual(loaded.sample_name, "OLD")
        self.assertEqual(list(loaded.voltages), [-1.0, 0.1])
        self.assertEqual(list(loaded.currents), [-1.2e-9, 2.4e-9])

    def test_legacy_u_i(self):
        path = self.path("legacy_u_i.vac")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"params": {}, "u": [0.0, "1.5"], "i": [0.0, "-0.1"]}, f)
        self.assertEqual(read_curves(path), ([0.0, 1.5], [0.0, -0.1]))

    def test_legacy_unequal_lengths_rejected(self):
        path = self.path("bad.vac")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"params": {}, "u": [0.0, 1.0], "i": [0.0]}, f)
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_legacy_nonfinite_and_bool_rejected(self):
        for payload in (
            {"params": {}, "data": [["nan", "0.0"]]},
            {"params": {}, "data": [[True, 0.0]]},
        ):
            with self.subTest(payload=payload):
                path = self.path("badnum.vac")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
                with self.assertRaises(MeasurementError):
                    read_measurement(path)

    def test_legacy_huge_int_overflow_normalized(self):
        for payload in (
            {"params": {}, "u": [10 ** 400], "i": [0.0]},
            {"params": {}, "data": [[10 ** 400, 0.0]]},
        ):
            with self.subTest(payload=payload):
                path = self.path("huge.vac")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
                with self.assertRaises(MeasurementError):
                    read_measurement(path)

    def test_invalid_utf8_normalized_to_measurement_error(self):
        path = self.path("badutf8.vac")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe{\x00}\n")
        with self.assertRaises(MeasurementError):
            read_measurement(path)

    def test_broken_legacy_json_rejected(self):
        path = self.path("broken.vac")
        with open(path, "w", encoding="utf-8") as f:
            f.write("это не json")
        with self.assertRaises(MeasurementError):
            read_measurement(path)


class AtomicWriteTests(TmpDirMixin):
    def test_existing_target_not_overwritten(self):
        path = self.path("keep.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("ORIGINAL")
        with self.assertRaises(FileExistsError):
            write_measurement(path, make_document())
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL")

    def test_concurrent_target_created_after_check_is_not_overwritten(self):
        path = self.path("race.json")
        real_link = os.link

        def create_target_then_link(src, dst, *args, **kwargs):
            with open(dst, "wb") as f:
                f.write(b"RACE")
            return real_link(src, dst, *args, **kwargs)

        with mock.patch("measurement_file.os.link",
                        side_effect=create_target_then_link):
            with self.assertRaises(FileExistsError):
                write_measurement(path, make_document())

        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"RACE")
        leftovers = [name for name in os.listdir(self.tmp)
                     if name.startswith(".measurement_")]
        self.assertEqual(leftovers, [], "свой temp удалён после race")

    def test_hardlink_unsupported_fails_explicitly_without_clobber(self):
        path = self.path("unsupported.json")
        with mock.patch("measurement_file.os.link",
                        side_effect=OSError(errno.EOPNOTSUPP, "no hardlinks")):
            with self.assertRaises(OSError) as caught:
                write_measurement(path, make_document())
        self.assertIn("hardlink", str(caught.exception).lower())
        self.assertFalse(os.path.exists(path), "целевой файл не создан")
        leftovers = [name for name in os.listdir(self.tmp)
                     if name.startswith(".measurement_")]
        self.assertEqual(leftovers, [], "свой temp удалён")

    def test_cleanup_failure_does_not_delete_published_target(self):
        path = self.path("published.json")
        document = make_document()
        with mock.patch("measurement_file.os.unlink",
                        side_effect=OSError("cleanup boom")):
            write_measurement(path, document)
        self.assertTrue(os.path.exists(path), "опубликованный файл сохранён")
        with open(path, encoding="utf-8") as f:
            loaded = json.load(f)
        self.assertEqual(loaded["schema_version"], 2)
        self.assertEqual(loaded["results"]["point_count"],
                         document["results"]["point_count"])

    def test_failed_write_cleans_own_temp_only(self):
        other = self.path("other.tmp")
        with open(other, "w", encoding="utf-8") as f:
            f.write("keep")
        document = make_document()
        document["extra"] = object()  # not JSON serializable
        path = self.path("fail.json")
        with self.assertRaises(TypeError):
            write_measurement(path, document)
        self.assertFalse(os.path.exists(path))
        leftovers = [name for name in os.listdir(self.tmp)
                     if name.startswith(".measurement_")]
        self.assertEqual(leftovers, [], "свой temp удалён")
        self.assertTrue(os.path.exists(other), "чужие временные файлы не тронуты")


class HistoryDiscoveryTests(TmpDirMixin):
    def setUp(self):
        super().setUp()
        self.valid = self.path("2026-01-01_10-00-00_S_A01_B02.json")
        write_measurement(self.valid, make_document())
        self.schema1 = self.path("2026-01-01_10-00-08_S1_A01_B02.json")
        base = make_document()
        with open(self.schema1, "w", encoding="utf-8") as f:
            json.dump({
                "schema_version": 1,
                "sample": base["sample"],
                "settings": base["settings"],
                "timing": base["timing"],
                "results": {
                    "point_count": 1,
                    "points": [{"voltage_V": 0.0, "current_A": 0.0}],
                },
            }, f)
        self.legacy_data = self.path("2026-01-01_10-00-01_L_A01_B02.vac")
        with open(self.legacy_data, "w", encoding="utf-8") as f:
            json.dump({"params": {"sample": "L"}, "columns": ["V", "I"],
                       "data": [["0.0", "0.0"], ["1.0", "0.1"]]}, f)
        self.legacy_ui = self.path("2026-01-01_10-00-02_U_A01_B02.vac")
        with open(self.legacy_ui, "w", encoding="utf-8") as f:
            json.dump({"params": {}, "u": [0.0], "i": [0.0]}, f)
        self.broken_vac = self.path("2026-01-01_10-00-03_B_A01_B02.vac")
        with open(self.broken_vac, "w", encoding="utf-8") as f:
            f.write("not json")
        self.broken_json = self.path("2026-01-01_10-00-04_B_A01_B02.json")
        with open(self.broken_json, "w", encoding="utf-8") as f:
            f.write("not json")
        self.odd_broken_json = self.path("notes.json")
        with open(self.odd_broken_json, "w", encoding="utf-8") as f:
            f.write("not json")
        self.malformed = self.path("2026-01-01_10-00-05_M_A01_B02.json")
        with open(self.malformed, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "results": {
                "point_count": 1,
                "points": [{"voltage_V": "bad", "current_A": 0.0}],
            }}, f)
        self.config = self.path("config.json")
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"values": {"V1": -1.0}}, f)
        self.local_config = self.path("local_config.json")
        with open(self.local_config, "w", encoding="utf-8") as f:
            json.dump({"values": {"V1": -2.0}}, f)
        self.arbitrary = self.path("arbitrary.json")
        with open(self.arbitrary, "w", encoding="utf-8") as f:
            json.dump({"note": "not a measurement"}, f)
        self.arbitrary_data = self.path("arbitrary_data.json")
        with open(self.arbitrary_data, "w", encoding="utf-8") as f:
            json.dump({"data": [1]}, f)
        self.arbitrary_results = self.path("arbitrary_results.json")
        with open(self.arbitrary_results, "w", encoding="utf-8") as f:
            json.dump({"results": []}, f)
        self.arbitrary_version = self.path("arbitrary_version.json")
        with open(self.arbitrary_version, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "values": {}}, f)

        self.shaped_no_version = self.path("shaped_no_version.json")
        shaped = json.loads(json.dumps(make_document()))
        shaped.pop("schema_version")
        with open(self.shaped_no_version, "w", encoding="utf-8") as f:
            json.dump(shaped, f)

        self.known_name_bad = self.path("2026-01-01_10-00-06_K_A01_B02.json")
        with open(self.known_name_bad, "w", encoding="utf-8") as f:
            json.dump({"foo": 1}, f)

        self.invalid_utf8 = self.path("2026-01-01_10-00-07_X_A01_B02.json")
        with open(self.invalid_utf8, "wb") as f:
            f.write(b"\xff\xfe{\x00}\n")

        self.legacy_json_ok = self.path("legacy_params.json")
        with open(self.legacy_json_ok, "w", encoding="utf-8") as f:
            json.dump({"params": {"sample": "L"}, "data": [[0.0, 0.0]]}, f)
        self.legacy_json_no_params = self.path("legacy_noparams.json")
        with open(self.legacy_json_no_params, "w", encoding="utf-8") as f:
            json.dump({"data": [[0.0, 0.0]]}, f)

        self.upper_config = self.path("CONFIG.JSON")
        write_measurement(self.upper_config, make_document())
        self.upper_local = self.path("Local_Config.JSON")
        write_measurement(self.upper_local, make_document())

    def test_new_and_old_coexist_configs_excluded(self):
        history = History(workdir=self.tmp)
        items = set(history._items)
        for path in (self.valid, self.schema1, self.legacy_data, self.legacy_ui,
                     self.broken_vac, self.broken_json, self.malformed,
                     self.shaped_no_version, self.known_name_bad,
                     self.invalid_utf8, self.legacy_json_ok):
            self.assertIn(path, items)
        for path in (self.config, self.local_config, self.arbitrary,
                     self.arbitrary_data, self.arbitrary_results,
                     self.arbitrary_version, self.odd_broken_json,
                     self.legacy_json_no_params, self.upper_config,
                     self.upper_local):
            self.assertNotIn(path, items)
        self.assertNotIn(self.config, history._blocks)
        self.assertEqual(read_curves(self.schema1), ([0.0], [0.0]))

    def test_candidate_helper_discriminates(self):
        self.assertTrue(is_measurement_candidate(self.valid))
        self.assertTrue(is_measurement_candidate(self.schema1))
        self.assertTrue(is_measurement_candidate(self.legacy_data))
        self.assertFalse(is_measurement_candidate(self.config))
        self.assertFalse(is_measurement_candidate(self.local_config))
        self.assertFalse(is_measurement_candidate(self.upper_config))
        self.assertFalse(is_measurement_candidate(self.upper_local))
        self.assertFalse(is_measurement_candidate(self.arbitrary))
        self.assertFalse(is_measurement_candidate(self.arbitrary_data))
        self.assertFalse(is_measurement_candidate(self.arbitrary_results))
        self.assertFalse(is_measurement_candidate(self.arbitrary_version))
        self.assertTrue(is_measurement_candidate(self.broken_json))
        self.assertFalse(is_measurement_candidate(self.odd_broken_json))
        self.assertTrue(is_measurement_candidate(self.shaped_no_version))
        self.assertTrue(is_measurement_candidate(self.known_name_bad))
        self.assertTrue(is_measurement_candidate(self.invalid_utf8))
        self.assertTrue(is_measurement_candidate(self.legacy_json_ok))
        self.assertFalse(is_measurement_candidate(self.legacy_json_no_params))

    def test_no_version_and_known_name_are_errors_not_hidden(self):
        for path in (self.shaped_no_version, self.known_name_bad):
            with self.subTest(path=path):
                with self.assertRaises(MeasurementError):
                    read_curves(path)
        with self.assertRaises(MeasurementError):
            read_curves(self.invalid_utf8)
        self.assertEqual(read_curves(self.legacy_json_ok),
                         ([0.0], [0.0]))
        with self.assertRaises(MeasurementError):
            read_curves(self.legacy_json_no_params)

    def test_malformed_known_measurement_is_error_not_hidden(self):
        history = History(workdir=self.tmp)
        self.assertIn(self.malformed, history._items)
        with self.assertRaises(MeasurementError):
            read_curves(self.malformed)
        history.mark_error(self.malformed)
        self.assertIn("(ошибка)", history._items[self.malformed].text(0))

    def test_canonical_saved_graph_from_history_path(self):
        graph = Graph()
        u, i = read_curves(self.valid)
        graph.add_history_curve(self.valid, u, i, QColor("red"))
        self.assertEqual(graph.history_curve_count(), 1)
        self.assertEqual(graph._history_data[self.valid],
                         (u, i))

    def test_legacy_still_plots(self):
        graph = Graph()
        u, i = read_curves(self.legacy_data)
        graph.add_history_curve(self.legacy_data, u, i, QColor("blue"))
        self.assertEqual(graph.history_curve_count(), 1)
        self.assertEqual(u, [0.0, 1.0])
        self.assertEqual(i, [0.0, 0.1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
