import copy
import json
import math
import os

from PySide6.QtCore import QFileSystemWatcher, QObject, Signal

import contact_mapping

# Рабочая папка по умолчанию (если не передан -d и нет сохранённой в QSettings).
# Чтобы изменить место сохранения данных по умолчанию — правится этот параметр.
DEFAULT_WORKDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

CONFIG_NAME = "config.json"
LOCAL_CONFIG_NAME = "local_config.json"

VALUE_KEYS = (
    "V1", "V2", "Vs", "dt", "i_max", "chipType",
    "contactA", "contactB", "scale",
)
LIMIT_KEYS = (
    "V_min", "V_max", "Vs_min", "Vs_max",
    "dt_min", "dt_max", "i_max_limit",
)
I_MAX_FLOOR = 1e-9

# Единственное место с параметрами по умолчанию. Controller больше не держит
# собственную копию пределов: приложение всегда передаёт лимиты из Session.
DEFAULT_CONFIG = {
    "values": {
        "V1": -1.0,
        "V2": 1.0,
        "Vs": 0.1,
        "dt": 0.0,
        "i_max": 0.01,
        "chipType": "MD2",
        "contactA": 1,
        "contactB": 2,
        "scale": "lin",
    },
    "limits": {
        "V_min": -40.0,
        "V_max": 40.0,
        "Vs_min": 0.001,
        "Vs_max": 2.0,
        "dt_min": 0.0,
        "dt_max": 60.0,
        "i_max_limit": 0.1,
    },
}


class ConfigError(ValueError):
    """Конфиг нельзя прочитать, разобрать или применить безопасно."""


def default_config() -> dict:
    """Свежая копия дефолтного конфига (values + limits)."""
    return {section: dict(values) for section, values in DEFAULT_CONFIG.items()}


def _is_number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _number(section: dict, key: str, label: str) -> float:
    value = section.get(key)
    if not _is_number(value):
        raise ConfigError(
            f"{label}: {key}={value!r} — ожидалось конечное число")
    return float(value)


def _read_json(path: str) -> dict:
    if not os.path.exists(path):
        raise ConfigError(f"Файл конфигурации не найден: {path}")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise ConfigError(f"Не удалось прочитать {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise ConfigError(
            f"Некорректный JSON в {path}: строка {e.lineno}, "
            f"столбец {e.colno}: {e.msg}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: ожидался объект JSON")
    return data


def _sections(raw: dict, label: str) -> tuple[dict, dict]:
    """Проверить верхний уровень и вернуть (values, limits) как словари."""
    unknown = sorted(set(raw) - {"values", "limits"})
    if unknown:
        raise ConfigError(
            f"{label}: неизвестный раздел конфигурации: "
            + ", ".join(str(key) for key in unknown))
    values = raw.get("values", {})
    limits = raw.get("limits", {})
    if not isinstance(values, dict):
        raise ConfigError(f"{label}: раздел values должен быть объектом")
    if not isinstance(limits, dict):
        raise ConfigError(f"{label}: раздел limits должен быть объектом")

    unknown_values = sorted(set(values) - set(VALUE_KEYS))
    if unknown_values:
        raise ConfigError(
            f"{label}: неизвестные параметры values: "
            + ", ".join(str(key) for key in unknown_values))
    unknown_limits = sorted(set(limits) - set(LIMIT_KEYS))
    if unknown_limits:
        raise ConfigError(
            f"{label}: неизвестные параметры limits: "
            + ", ".join(str(key) for key in unknown_limits))
    return values, limits


def _merge_values(raw_values: dict, base_values: dict, label: str) -> dict:
    unknown = sorted(set(raw_values) - set(VALUE_KEYS))
    if unknown:
        raise ConfigError(
            f"{label}: неизвестные параметры values: "
            + ", ".join(str(key) for key in unknown))
    merged = {key: base_values[key] for key in VALUE_KEYS}
    merged.update(raw_values)
    return merged


def _merge_limits(raw_limits: dict) -> dict:
    merged = dict(DEFAULT_CONFIG["limits"])
    merged.update(raw_limits)
    return merged


def _check_limits(limits: dict, label: str) -> dict:
    checked = {key: _number(limits, key, label) for key in LIMIT_KEYS}
    if not checked["V_min"] < 0.0:
        raise ConfigError(f"{label}: limits.V_min должен быть меньше 0 В")
    if not checked["V_max"] > 0.0:
        raise ConfigError(f"{label}: limits.V_max должен быть больше 0 В")
    if checked["Vs_min"] <= 0.0:
        raise ConfigError(f"{label}: limits.Vs_min должен быть больше 0 В")
    if checked["Vs_max"] < checked["Vs_min"]:
        raise ConfigError(f"{label}: limits.Vs_max меньше Vs_min")
    if checked["dt_min"] < 0.0:
        raise ConfigError(f"{label}: limits.dt_min не может быть отрицательным")
    if checked["dt_max"] < checked["dt_min"]:
        raise ConfigError(f"{label}: limits.dt_max меньше dt_min")
    if checked["i_max_limit"] < I_MAX_FLOOR:
        raise ConfigError(
            f"{label}: limits.i_max_limit меньше {I_MAX_FLOOR:g} А")
    return checked


def _reject_local_widening(local_limits: dict, global_limits: dict,
                           label: str) -> None:
    """Локальный файл может сузить пределы, но не расширить их."""
    if not local_limits:
        return
    candidate = _check_limits({**global_limits, **local_limits}, label)
    wider = (
        ("V_min", candidate["V_min"] < global_limits["V_min"]),
        ("V_max", candidate["V_max"] > global_limits["V_max"]),
        ("Vs_min", candidate["Vs_min"] < global_limits["Vs_min"]),
        ("Vs_max", candidate["Vs_max"] > global_limits["Vs_max"]),
        ("dt_min", candidate["dt_min"] < global_limits["dt_min"]),
        ("dt_max", candidate["dt_max"] > global_limits["dt_max"]),
        ("i_max_limit", candidate["i_max_limit"] > global_limits["i_max_limit"]),
    )
    bad = [key for key, is_wider in wider if is_wider]
    if bad:
        raise ConfigError(
            f"{label}: local_config не может расширять глобальные limits: "
            + ", ".join(bad))


def _validate_values(values: dict, limits: dict, label: str) -> dict:
    checked = dict(values)
    for key in ("V1", "V2", "Vs", "dt", "i_max"):
        checked[key] = _number(checked, key, label)

    chip = checked.get("chipType")
    if chip not in contact_mapping.CHIP_TYPES:
        raise ConfigError(
            f"{label}: неизвестный chipType={chip!r}; "
            f"допустимо {', '.join(contact_mapping.CHIP_TYPES)}")
    scale = checked.get("scale")
    if scale not in ("lin", "log"):
        raise ConfigError(
            f"{label}: scale={scale!r}; допустимо 'lin' или 'log'")

    if not limits["V_min"] <= checked["V1"] < 0.0:
        raise ConfigError(
            f"{label}: V1={checked['V1']:g} В вне диапазона "
            f"[{limits['V_min']:g}; 0) В")
    if not 0.0 < checked["V2"] <= limits["V_max"]:
        raise ConfigError(
            f"{label}: V2={checked['V2']:g} В вне диапазона "
            f"(0; {limits['V_max']:g}] В")
    if not limits["Vs_min"] <= checked["Vs"] <= limits["Vs_max"]:
        raise ConfigError(
            f"{label}: Vs={checked['Vs']:g} В вне диапазона "
            f"[{limits['Vs_min']:g}; {limits['Vs_max']:g}] В")
    if not limits["dt_min"] <= checked["dt"] <= limits["dt_max"]:
        raise ConfigError(
            f"{label}: dt={checked['dt']:g} с вне диапазона "
            f"[{limits['dt_min']:g}; {limits['dt_max']:g}] с")
    if not I_MAX_FLOOR <= checked["i_max"] <= limits["i_max_limit"]:
        raise ConfigError(
            f"{label}: i_max={checked['i_max']:g} А вне диапазона "
            f"[{I_MAX_FLOOR:g}; {limits['i_max_limit']:g}] А")

    try:
        a, b = contact_mapping.normalize_pair(
            chip, checked.get("contactA"), checked.get("contactB"),
            legacy_16=True)
    except contact_mapping.ContactError as e:
        raise ConfigError(f"{label}: недопустимые контакты: {e}") from e
    checked["contactA"] = a
    checked["contactB"] = b
    return checked


def _validate_config(cfg: dict, label: str) -> dict:
    """Полный конфиг values+limits: проверить и нормализовать."""
    values, limits_raw = _sections(cfg, label)
    limits = _check_limits(_merge_limits(limits_raw), label)
    merged_values = _merge_values(values, DEFAULT_CONFIG["values"], label)
    return {
        "values": _validate_values(merged_values, limits, label),
        "limits": limits,
    }


class Session(QObject):
    """Рабочая папка, активный образец и его конфиги.

    <workdir>/config.json — глобальные values и limits. Активный образец —
    внешняя папка или <workdir>/<sample>/ с local_config.json. При активации
    values = global values, затем local values; limits всегда глобальные
    (локальный файл не может их расширить). Ошибки конфига не подменяются
    дефолтами: последнее корректное состояние сохраняется, а GUI получает
    configError. За активным существующим файлом следит QFileSystemWatcher.
    """

    configChanged = Signal(dict)
    configError = Signal(str)
    configValidChanged = Signal(bool)
    directoryActivated = Signal(str)

    def __init__(self, workdir: str = DEFAULT_WORKDIR, parent=None):
        super().__init__(parent)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_file_changed)
        self._watcher.directoryChanged.connect(self._on_directory_changed)
        self._active_config: str | None = None
        self._active_directory: str | None = None
        self._config: dict | None = None
        self._valid = False
        self._last_error = ""
        self.workdir = ""
        self.set_workdir(workdir)

    # ---- состояние -----------------------------------------------------------

    @property
    def config_path(self) -> str:
        return os.path.join(self.workdir, CONFIG_NAME)

    @property
    def active_config(self) -> str:
        """Наблюдаемый конфиг: local_config образца или глобальный config.json."""
        return self._active_config or self.config_path

    @property
    def active_directory(self) -> str | None:
        return self._active_directory

    @property
    def active_sample(self) -> str | None:
        if not self._active_directory:
            return None
        return os.path.basename(os.path.normpath(self._active_directory))

    @property
    def config(self) -> dict | None:
        return copy.deepcopy(self._config)

    @property
    def valid(self) -> bool:
        return self._valid

    @property
    def last_error(self) -> str:
        return self._last_error

    # ---- рабочая папка и активация -------------------------------------------

    def set_workdir(self, workdir: str) -> None:
        """Сменить рабочую папку; config.json создаётся только при первом входе."""
        self.workdir = os.path.abspath(workdir)
        os.makedirs(self.workdir, exist_ok=True)
        if not os.path.exists(self.config_path):
            self._write(self.config_path, default_config())
        self._active_directory = None
        self._active_config = self.config_path
        self._config = None
        self._valid = False
        self._last_error = ""
        try:
            self._config = self._load_global()
            self._valid = True
        except ConfigError as e:
            self._last_error = str(e)
        self._watch_config(self.config_path)

    def reload(self) -> bool:
        """Перечитать активный (или глобальный) конфиг без смены активной папки."""
        if self._active_directory:
            if self._activate(self._active_directory,
                              announce_directory=False, report_error=False):
                return True
            self._mark_invalid(self._last_error)
            return False
        try:
            cfg = self._load_global()
        except ConfigError as e:
            self._mark_invalid(str(e))
            return False
        self._active_config = self.config_path
        self._config = cfg
        self._set_valid(True)
        self._watch_config(self.config_path)
        self.configChanged.emit(copy.deepcopy(cfg))
        return True

    def activate_directory(self, directory: str) -> bool:
        """Сделать папку активной; при ошибке прежнее состояние не меняется."""
        return self._activate(directory, announce_directory=True)

    def prepare_measurement(self, sample: str) -> str | None:
        """Подготовить папку сохранения для запуска, не переписывая поля GUI.

        Активная внешняя папка с тем же именем переиспользуется. Иначе берётся
        <workdir>/<sample>; в новой папке создаётся local_config.json — копия
        глобального конфига (первый старт образца). Значения полей измерения
        остаются теми, что пользователь видит в GUI; из конфига берутся только
        глобальные limits и путь сохранения.
        """
        if not isinstance(sample, str) or not sample or \
                os.path.basename(sample) != sample or sample in (".", ".."):
            self._report_error(f"Недопустимое имя образца: {sample!r}")
            return None
        if self._active_directory and \
                os.path.basename(os.path.normpath(self._active_directory)) == sample:
            directory = self._active_directory
        else:
            directory = os.path.join(self.workdir, sample)
        if not os.path.isdir(directory):
            try:
                global_cfg = self._load_global()
            except ConfigError as e:
                self._report_error(str(e))
                return None
            os.makedirs(directory, exist_ok=True)
            local = os.path.join(directory, LOCAL_CONFIG_NAME)
            if not os.path.exists(local):
                self._write(local, global_cfg)
        if not self._activate(directory, announce_directory=False,
                              emit_config=False):
            return None
        return directory

    def _activate(self, directory: str, *, announce_directory: bool,
                  emit_config: bool = True,
                  report_error: bool = True) -> bool:
        directory = os.path.abspath(directory)
        if not os.path.isdir(directory):
            self._last_error = f"Папка не найдена: {directory}"
            if report_error:
                self.configError.emit(self._last_error)
            return False
        try:
            cfg, config_path = self._resolve_directory(directory)
        except ConfigError as e:
            # Транзакционность: активная папка, значения и watcher не меняются.
            self._last_error = str(e)
            if report_error:
                self.configError.emit(self._last_error)
            return False
        previous_dir = self._active_directory
        self._active_directory = directory
        self._active_config = config_path
        self._config = cfg
        self._last_error = ""
        self._set_valid(True)
        self._watch_config(config_path)
        if announce_directory and directory != previous_dir:
            self.directoryActivated.emit(directory)
        if emit_config:
            self.configChanged.emit(copy.deepcopy(cfg))
        return True

    def _resolve_directory(self, directory: str) -> tuple[dict, str]:
        """Собрать полный конфиг папки (global values -> local values)."""
        global_cfg = self._load_global()
        local = os.path.join(directory, LOCAL_CONFIG_NAME)
        if not os.path.exists(local):
            return global_cfg, self.config_path

        raw = _read_json(local)
        values_raw, limits_raw = _sections(raw, local)
        _reject_local_widening(limits_raw, global_cfg["limits"], local)
        values = _merge_values(
            values_raw, global_cfg["values"], local)
        cfg = {
            "values": _validate_values(values, global_cfg["limits"], local),
            # Локальные limits не применяются: действуют только глобальные.
            "limits": dict(global_cfg["limits"]),
        }
        return cfg, local

    def _load_global(self) -> dict:
        if not os.path.exists(self.config_path):
            # Глобального файла нет — статический дефолт; файл создаёт
            # set_workdir при первом входе, а не активация чужой папки.
            raw = {}
            label = self.config_path
        else:
            raw = _read_json(self.config_path)
            label = self.config_path
        values_raw, limits_raw = _sections(raw, label)
        limits = _check_limits(_merge_limits(limits_raw), label)
        values = _merge_values(
            values_raw, DEFAULT_CONFIG["values"], label)
        return {
            "values": _validate_values(values, limits, label),
            "limits": limits,
        }

    # ---- чтение для совместимости --------------------------------------------

    def read_config(self, path: str | None = None) -> dict:
        """Прочитать полный конфиг; при ошибке — ConfigError, без дефолтов.

        path=None — активный конфиг; путь config.json — глобальный; иначе
        путь local_config.json, чьи values дополняются глобальными.
        """
        if path is None:
            if self._config is not None:
                return copy.deepcopy(self._config)
            return self._load_global()
        path = os.path.abspath(path)
        if path == self.config_path:
            return self._load_global()
        cfg, _ = self._resolve_directory(os.path.dirname(path))
        return cfg

    def local_config_path(self, sample: str) -> str | None:
        """Путь к local_config.json образца, если тот существует."""
        path = os.path.join(self.workdir, sample, LOCAL_CONFIG_NAME)
        return path if os.path.exists(path) else None

    # ---- watcher -------------------------------------------------------------

    def _watch_config(self, path: str) -> None:
        """Наблюдать выбранный существующий файл (или папку, пока файла нет)."""
        for old in self._watcher.files():
            self._watcher.removePath(old)
        for old in self._watcher.directories():
            self._watcher.removePath(old)
        if os.path.exists(path):
            self._watcher.addPath(path)
        else:
            parent = os.path.dirname(path)
            if os.path.isdir(parent):
                self._watcher.addPath(parent)

    def _on_file_changed(self, path: str) -> None:
        """Активный конфиг изменён на диске: перечитать без подмены старым."""
        if os.path.exists(path):
            try:
                self._watcher.addPath(path)
            except Exception:
                pass
        self.reload()

    def _on_directory_changed(self, _path: str) -> None:
        """Файл конфига пересоздан редактором: вернуть наблюдение и перечитать."""
        if os.path.exists(self.active_config):
            self.reload()

    # ---- служебное -----------------------------------------------------------

    def _report_error(self, message: str) -> None:
        """Ошибка операции без смены корректного состояния (активация)."""
        self._last_error = message
        self.configError.emit(message)

    def _mark_invalid(self, message: str) -> None:
        """Текущий конфиг стал невалидным: сохранённые значения не применяются."""
        self._last_error = message
        self._set_valid(False)
        self.configError.emit(message)

    def _set_valid(self, valid: bool) -> None:
        if self._valid != valid:
            self._valid = valid
            self.configValidChanged.emit(valid)

    @staticmethod
    def _write(path: str, cfg: dict) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
