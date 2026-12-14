"""Единый формат измерений Automated Probe Station.

Authority for the canonical schema v2 ``*.json`` measurement files, the
compatibility reader for historical schema v1 ``*.json`` and legacy ``*.vac``
files.

Canonical schema v2 (all numbers are real JSON numbers, not strings)::

    {
      "schema_version": 2,
      "sample": {"name": "...", "chip_type": "...", "contacts": {"A": 1, "B": 2}},
      "settings": {
        "channel": "A",
        "start_voltage_V": -1.0,
        "end_voltage_V": 1.0,
        "voltage_step_V": 0.1,
        "delay_s": 0.0,
        "current_limit_A": 0.01
      },
      "timing": {
        "started_since_app_launch_s": 12.5,
        "saved_since_app_launch_s": 13.7
      },
      "results": {
        "point_count": 2,
        "voltage_V": [0.0, 0.1],
        "current_A": [1.2e-9, 2.4e-9]
      }
    }

``results.voltage_V[k]`` and ``results.current_A[k]`` belong to the same
physical point because they share the index ``k``; they are still two separate
JSON arrays, and one element is not the same JSON object/line as the other.

``sample.contacts`` values are integers for ordinary contacts; OP2 may also use
the named strings ``AC1``/``BC2`` for its common contact (schema is unchanged).

Units: voltage in volts (V), current in amperes (A), time in seconds since the
application launch (monotonic clock, never wall-clock dates).  Values are kept
as Python ``float`` so binary64 precision of the measured ``_u``/``_i`` samples
is preserved; non-finite values are rejected instead of silently dropped.

New files are always written as schema v2.  The reader also accepts historical
schema v1 files whose ``results.points`` is a list of ``{"voltage_V": ...,
"current_A": ...}`` objects, plus the previous ``.vac`` JSON variants:
``{"params": ..., "columns": ["V", "I"], "data": [[...], ...]}`` and
``{"params": ..., "u": [...], "i": [...]}``.  Nothing is auto-converted and
old files are never rewritten.
"""

import errno
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass

import contact_mapping

DATA_EXT = ".json"
LEGACY_DATA_EXT = ".vac"
MEASUREMENT_EXTENSIONS = (DATA_EXT, LEGACY_DATA_EXT)
SCHEMA_VERSION = 2
SCHEMA_VERSION_1 = 1

CONFIG_FILENAMES = frozenset({"config.json", "local_config.json"})

# Fallback discriminator for unparsable JSON whose name matches the generated
# measurement template: <date>_<time>_<sample>_Axx_Bxx[_n].json or the named
# special contacts AC1/BC2 used for OP2 (e.g. ..._AC1_B03.json).
_MEASUREMENT_NAME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_.+"
    r"_(?:A\d+|AC1)_(?:B\d+|BC2)(?:_\d+)?\.json$",
    re.IGNORECASE,
)

_LINK_UNSUPPORTED_ERRNOS = {
    getattr(errno, name)
    for name in ("EPERM", "EOPNOTSUPP", "ENOTSUP", "EXDEV", "EMLINK")
    if hasattr(errno, name)
}


class MeasurementError(ValueError):
    """Невалидный или нечитаемый файл измерения."""


@dataclass(frozen=True)
class Measurement:
    """Нормализованное измерение, прочитанное из canonical или legacy файла."""

    format: str
    voltages: tuple
    currents: tuple
    document: dict | None = None
    sample_name: str | None = None


def _require_mapping(value, what: str) -> dict:
    if not isinstance(value, dict):
        raise MeasurementError(f"{what}: ожидался JSON-объект")
    return value


def _require_str(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MeasurementError(f"{what}: ожидалась непустая строка")
    return value


def _require_number(value, what: str) -> float:
    """Реальное конечное JSON-число; bool не считается числом."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MeasurementError(f"{what}: ожидалось число, получено {value!r}")
    try:
        number = float(value)
    except (OverflowError, ValueError) as e:
        raise MeasurementError(f"{what}: число не представимо как float: {value!r}") from e
    if not math.isfinite(number):
        raise MeasurementError(f"{what}: недопустимое неконечное число {value!r}")
    return number


def _require_int(value, what: str) -> int:
    """Целое JSON-число; bool не считается целым."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise MeasurementError(f"{what}: ожидалось целое число, получено {value!r}")
    return value


def _coerce_legacy_number(value, what: str) -> float:
    """Число legacy .vac: JSON number или числовая строка, конечное."""
    if isinstance(value, bool):
        raise MeasurementError(f"{what}: bool не является числом")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise MeasurementError(f"{what}: пустая строка вместо числа")
        try:
            number = float(text)
        except (ValueError, OverflowError) as e:
            raise MeasurementError(f"{what}: не число {value!r}") from e
    elif isinstance(value, (int, float)):
        try:
            number = float(value)
        except (OverflowError, ValueError) as e:
            raise MeasurementError(
                f"{what}: число не представимо как float: {value!r}") from e
    else:
        raise MeasurementError(f"{what}: ожидалось число, получено {value!r}")
    if not math.isfinite(number):
        raise MeasurementError(f"{what}: недопустимое неконечное число {value!r}")
    return number


def _is_legacy_shape(data: dict) -> bool:
    return "data" in data or ("u" in data and "i" in data)


def _has_legacy_signature(data: dict) -> bool:
    """Старый .vac/.json: явные params + data-пары или u/i."""
    return isinstance(data.get("params"), dict) and _is_legacy_shape(data)


def _has_canonical_signature(data: dict) -> bool:
    """Canonical .json: schema_version + хотя бы один маркер измерения."""
    if "schema_version" not in data:
        return False
    return any(key in data for key in ("sample", "settings", "results"))


def _has_measurement_shaped_canonical(data: dict) -> bool:
    """Похоже на canonical без версии: показать и упасть при чтении."""
    return all(key in data for key in ("sample", "settings", "results"))


def _validate_metadata(document: dict) -> dict:
    """Проверить общие разделы canonical v1/v2; вернуть results."""
    sample = _require_mapping(document.get("sample"), "sample")
    name = _require_str(sample.get("name"), "sample.name")
    chip_type = _require_str(sample.get("chip_type"), "sample.chip_type")
    if chip_type not in contact_mapping.CHIP_TYPES:
        raise MeasurementError(f"sample.chip_type: неизвестный тип чипа {chip_type!r}")
    contacts = _require_mapping(sample.get("contacts"), "sample.contacts")
    try:
        # Исторические schema1 файлы MD2 использовали номера 1..16,
        # а OP2 мог писать общий контакт как 16. Не перенумеровываем их.
        for side in ("A", "B"):
            contact = contacts.get(side)
            if (chip_type == "MD2" and isinstance(contact, int)
                    and not isinstance(contact, bool) and 0 <= contact <= 16):
                continue
            contact_mapping.normalize_chip_contact(
                chip_type, side, contact, legacy_16=True)
    except contact_mapping.ContactError as e:
        raise MeasurementError(f"sample.contacts: {e}") from e

    settings = _require_mapping(document.get("settings"), "settings")
    channel = settings.get("channel")
    if channel not in ("A", "B"):
        raise MeasurementError(f"settings.channel: ожидалось 'A' или 'B', получено {channel!r}")
    start_v = _require_number(settings.get("start_voltage_V"), "settings.start_voltage_V")
    end_v = _require_number(settings.get("end_voltage_V"), "settings.end_voltage_V")
    step_v = _require_number(settings.get("voltage_step_V"), "settings.voltage_step_V")
    delay_s = _require_number(settings.get("delay_s"), "settings.delay_s")
    current_limit = _require_number(
        settings.get("current_limit_A"), "settings.current_limit_A")
    if not start_v < end_v:
        raise MeasurementError("settings: start_voltage_V должно быть меньше end_voltage_V")
    if step_v <= 0.0:
        raise MeasurementError("settings.voltage_step_V: должно быть > 0")
    if delay_s < 0.0:
        raise MeasurementError("settings.delay_s: должно быть >= 0")
    if current_limit <= 0.0:
        raise MeasurementError("settings.current_limit_A: должно быть > 0")

    timing = _require_mapping(document.get("timing"), "timing")
    started = _require_number(
        timing.get("started_since_app_launch_s"), "timing.started_since_app_launch_s")
    saved = _require_number(
        timing.get("saved_since_app_launch_s"), "timing.saved_since_app_launch_s")
    if started < 0.0:
        raise MeasurementError("timing.started_since_app_launch_s: должно быть >= 0")
    if saved < started:
        raise MeasurementError(
            "timing.saved_since_app_launch_s: раньше started_since_app_launch_s")

    return _require_mapping(document.get("results"), "results")


def _validate_schema1(document: dict) -> dict:
    """Историческая canonical schema v1: results.points из объектов V/I."""
    results = _validate_metadata(document)
    point_count = _require_int(results.get("point_count"), "results.point_count")
    if point_count < 0:
        raise MeasurementError("results.point_count: должно быть >= 0")
    points = results.get("points")
    if not isinstance(points, list):
        raise MeasurementError("results.points: ожидался список")
    if len(points) != point_count:
        raise MeasurementError(
            f"results.point_count={point_count} не совпадает с длиной points={len(points)}")
    for index, point in enumerate(points):
        point = _require_mapping(point, f"results.points[{index}]")
        _require_number(point.get("voltage_V"), f"results.points[{index}].voltage_V")
        _require_number(point.get("current_A"), f"results.points[{index}].current_A")
    return document


def _validate_schema2(document: dict) -> dict:
    """Canonical schema v2: results с параллельными массивами voltage_V/current_A."""
    results = _validate_metadata(document)
    point_count = _require_int(results.get("point_count"), "results.point_count")
    if point_count < 0:
        raise MeasurementError("results.point_count: должно быть >= 0")
    voltages = results.get("voltage_V")
    currents = results.get("current_A")
    if not isinstance(voltages, list):
        raise MeasurementError("results.voltage_V: ожидался список")
    if not isinstance(currents, list):
        raise MeasurementError("results.current_A: ожидался список")
    if len(voltages) != point_count:
        raise MeasurementError(
            f"results.point_count={point_count} не совпадает с длиной "
            f"voltage_V={len(voltages)}")
    if len(currents) != point_count:
        raise MeasurementError(
            f"results.point_count={point_count} не совпадает с длиной "
            f"current_A={len(currents)}")
    for index, value in enumerate(voltages):
        _require_number(value, f"results.voltage_V[{index}]")
    for index, value in enumerate(currents):
        _require_number(value, f"results.current_A[{index}]")
    return document


def _validate_canonical(document: dict) -> dict:
    """Диспетчер canonical: v1 (историческая) или v2 (новые записи)."""
    if not isinstance(document, dict):
        raise MeasurementError("canonical: ожидался JSON-объект")

    if "schema_version" not in document:
        raise MeasurementError("canonical: отсутствует schema_version")
    version = document["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        raise MeasurementError(f"schema_version: ожидалось целое, получено {version!r}")
    if version == SCHEMA_VERSION_1:
        return _validate_schema1(document)
    if version == SCHEMA_VERSION:
        return _validate_schema2(document)
    raise MeasurementError(f"неизвестная версия schema_version: {version!r}")


def build_document(*, sample: str, chip_type: str, contacts: dict,
                   settings: dict, timing: dict,
                   voltages, currents) -> dict:
    """Собрать и провалидировать canonical schema v2 из снимка измерения.

    ``voltages``/``currents`` должны быть равной длины; значения сохраняются
    как ``float`` без округления в двух параллельных массивах.  Документ
    возвращается готовым к записи.
    """
    voltages = list(voltages)
    currents = list(currents)
    if len(voltages) != len(currents):
        raise MeasurementError(
            f"длины U/I не совпадают: U={len(voltages)}, I={len(currents)}")

    u_values = [
        _require_number(voltage, f"U[{index}]")
        for index, voltage in enumerate(voltages)
    ]
    i_values = [
        _require_number(current, f"I[{index}]")
        for index, current in enumerate(currents)
    ]

    contacts = _require_mapping(contacts, "contacts")
    settings = _require_mapping(settings, "settings")
    timing = _require_mapping(timing, "timing")
    try:
        # Свежие данные всегда пишутся именами: OP2 A=16 -> 'AC1',
        # B=16 -> 'BC2'; обычные контакты остаются целыми.
        contact_a = contact_mapping.normalize_chip_contact(
            chip_type, "A", contacts.get("A"), legacy_16=True)
        contact_b = contact_mapping.normalize_chip_contact(
            chip_type, "B", contacts.get("B"), legacy_16=True)
    except contact_mapping.ContactError as e:
        raise MeasurementError(f"contacts: {e}") from e
    document = {
        "schema_version": SCHEMA_VERSION,
        "sample": {
            "name": sample,
            "chip_type": chip_type,
            "contacts": {
                "A": contact_a,
                "B": contact_b,
            },
        },
        "settings": {
            "channel": settings.get("channel"),
            "start_voltage_V": _require_number(
                settings.get("start_voltage_V"), "settings.start_voltage_V"),
            "end_voltage_V": _require_number(
                settings.get("end_voltage_V"), "settings.end_voltage_V"),
            "voltage_step_V": _require_number(
                settings.get("voltage_step_V"), "settings.voltage_step_V"),
            "delay_s": _require_number(settings.get("delay_s"), "settings.delay_s"),
            "current_limit_A": _require_number(
                settings.get("current_limit_A"), "settings.current_limit_A"),
        },
        "timing": {
            "started_since_app_launch_s": _require_number(
                timing.get("started_since_app_launch_s"),
                "timing.started_since_app_launch_s"),
            "saved_since_app_launch_s": _require_number(
                timing.get("saved_since_app_launch_s"),
                "timing.saved_since_app_launch_s"),
        },
        "results": {
            "point_count": len(u_values),
            "voltage_V": u_values,
            "current_A": i_values,
        },
    }
    return _validate_canonical(document)


def validate_document(document: dict) -> dict:
    """Публичная проверка canonical schema v1 (историческая) или v2."""
    return _validate_canonical(document)


def write_measurement(path: str, document: dict) -> None:
    """Атомарно записать canonical документ в ``path`` (UTF-8, indent=2).

    Новые файлы пишутся только как schema v2; историческая schema v1
    принимается лишь читателем.  Временный файл создаётся и заполняется в той
    же папке, затем публикуется через ``os.link`` (no-clobber): если целевой
    файл уже существует, запись падает с ``FileExistsError`` и не
    перезаписывает его.  Такая публикация требует поддержки жёстких ссылок
    (POSIX, NTFS); на файловой системе без неё поднимается явная ``OSError``,
    безопасный fallback не используется.  При ошибке удаляется только
    собственный временный файл.
    """
    _validate_canonical(document)
    if document["schema_version"] != SCHEMA_VERSION:
        raise MeasurementError(
            f"write_measurement: новые файлы только schema_version={SCHEMA_VERSION}, "
            f"получено {document['schema_version']!r}")
    directory = os.path.dirname(os.path.abspath(path))
    if os.path.exists(path):
        raise FileExistsError(f"файл уже существует: {path}")

    fd, temp_path = tempfile.mkstemp(
        prefix=".measurement_", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(document, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())

        try:
            os.link(temp_path, path)
        except FileExistsError:
            raise FileExistsError(f"файл уже существует: {path}") from None
        except OSError as e:
            if e.errno in _LINK_UNSUPPORTED_ERRNOS:
                raise OSError(
                    e.errno,
                    f"{path}: файловая система не поддерживает атомарную "
                    f"запись без перезаписи (hardlink): {e.strerror}",
                ) from e
            raise

        # Цель опубликована жёсткой ссылкой; неудача уборки своего temp не
        # должна удалять уже созданный целевой файл.
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except UnicodeDecodeError as e:
        raise MeasurementError(f"{path}: файл не является корректным UTF-8: {e}") from e
    except json.JSONDecodeError as e:
        raise MeasurementError(f"{path}: некорректный JSON: {e}") from e


def _legacy_curves(data: dict) -> tuple:
    """Пары V/I из старого .vac: data-pairs или legacy u/i."""
    if "data" in data:
        rows = data["data"]
        if not isinstance(rows, list):
            raise MeasurementError("legacy data: ожидался список пар")
        columns = data.get("columns")
        if columns is not None and columns != ["V", "I"]:
            raise MeasurementError(f"legacy columns: ожидалось ['V', 'I'], получено {columns!r}")
        voltages, currents = [], []
        for index, row in enumerate(rows):
            if not isinstance(row, (list, tuple)) or len(row) != 2:
                raise MeasurementError(f"legacy data[{index}]: ожидалась пара [V, I]")
            voltages.append(_coerce_legacy_number(row[0], f"legacy data[{index}][0]"))
            currents.append(_coerce_legacy_number(row[1], f"legacy data[{index}][1]"))
        return voltages, currents

    if "u" in data and "i" in data:
        raw_u, raw_i = data["u"], data["i"]
        if not isinstance(raw_u, list) or not isinstance(raw_i, list):
            raise MeasurementError("legacy u/i: ожидались списки")
        if len(raw_u) != len(raw_i):
            raise MeasurementError(
                f"legacy u/i: длины не совпадают: u={len(raw_u)}, i={len(raw_i)}")
        voltages = [_coerce_legacy_number(v, f"legacy u[{n}]")
                    for n, v in enumerate(raw_u)]
        currents = [_coerce_legacy_number(v, f"legacy i[{n}]")
                    for n, v in enumerate(raw_i)]
        return voltages, currents

    raise MeasurementError("legacy .vac: нет ни data-пар, ни u/i")


def read_measurement(path: str) -> Measurement:
    """Прочитать canonical .json или legacy .vac единым API."""
    data = _read_json(path)
    if not isinstance(data, dict):
        raise MeasurementError(f"{path}: ожидался JSON-объект")

    if "schema_version" in data or "results" in data:
        document = _validate_canonical(data)
        results = document["results"]
        if document["schema_version"] == SCHEMA_VERSION_1:
            points = results["points"]
            voltages = tuple(float(p["voltage_V"]) for p in points)
            currents = tuple(float(p["current_A"]) for p in points)
            file_format = "schema1"
        else:
            voltages = tuple(float(v) for v in results["voltage_V"])
            currents = tuple(float(i) for i in results["current_A"])
            file_format = "schema2"
        return Measurement(
            format=file_format,
            voltages=voltages,
            currents=currents,
            document=document,
            sample_name=document["sample"]["name"],
        )

    if _is_legacy_shape(data):
        if path.lower().endswith(DATA_EXT) and not isinstance(data.get("params"), dict):
            raise MeasurementError(
                f"{path}: legacy .json без явных params не считается измерением")
        voltages, currents = _legacy_curves(data)
        sample_name = None
        params = data.get("params")
        if isinstance(params, dict) and isinstance(params.get("sample"), str):
            sample_name = params["sample"]
        return Measurement(
            format="vac_legacy",
            voltages=tuple(voltages),
            currents=tuple(currents),
            document=None,
            sample_name=sample_name,
        )

    raise MeasurementError(f"{path}: не файл измерения (нет schema_version/results/data/u+i)")


def read_curves(path: str) -> tuple:
    """Вернуть ``(voltages, currents)`` для графика истории."""
    measurement = read_measurement(path)
    return list(measurement.voltages), list(measurement.currents)


def is_measurement_json(data) -> bool:
    """Discriminator: JSON-объект похож на измерение, а не на конфиг.

    canonical: ``schema_version`` + sample/settings/results, либо
    measurement-shaped документ без версии (будет показан с ошибкой чтения);
    legacy: явные ``params`` + ``data``-пары или ``u``/``i``.
    """
    if not isinstance(data, dict):
        return False
    if _has_canonical_signature(data) or _has_measurement_shaped_canonical(data):
        return True
    return _has_legacy_signature(data)


def is_measurement_candidate(path: str) -> bool:
    """Нужно ли показывать файл в истории как измерение.

    - ``.vac`` всегда показываются (старое поведение, ошибки видны в дереве);
    - известные конфиги исключаются всегда (без учёта регистра имени);
    - ``.json`` включается по schema discriminator;
    - нечитаемый JSON или известное имя сохранённого измерения без
      discriminator показываются с ошибкой, а не исчезают.
    """
    name = os.path.basename(path)
    if name.lower() in CONFIG_FILENAMES:
        return False
    lower = name.lower()
    if lower.endswith(LEGACY_DATA_EXT):
        return True
    if not lower.endswith(DATA_EXT):
        return False
    is_known_name = _MEASUREMENT_NAME_RE.match(name) is not None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return is_known_name
    return is_measurement_json(data) or is_known_name
