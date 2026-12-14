import json
import os
import re
import sys
import tempfile
import time
import traceback

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contact_mapping  # noqa: E402
from main import build_application, resolve_workdir  # noqa: E402
from controller_widget import ControllerWidget  # noqa: E402
from graph_widget import Graph  # noqa: E402
from K2636B_widget import ActualIV  # noqa: E402
from history_widget import History  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, what: str) -> None:
    """Условие проверки: при ложе — raise, прерываем сценарий с диагностикой."""
    if cond:
        print(f"  ok: {what}")
    else:
        raise AssertionError(what)


def list_files(dir_path: str) -> set:
    return set(os.listdir(dir_path)) if os.path.isdir(dir_path) else set()


def measurement_json_files(dir_path: str) -> list:
    """Canonical .json измерения папки (config/local_config исключены)."""
    return sorted(f for f in list_files(dir_path)
                  if f.endswith(".json") and f not in ("config.json", "local_config.json"))


class Smoke:
    """Шаговый исполнитель сценария: (задержка_мс, функция) по очереди."""

    def __init__(self, app, window, controller, k2636b, ps, workdir):
        self.app = app
        self.window = window
        self.c = controller
        self.k = k2636b
        self.ps = ps
        self.workdir = workdir
        self.cw = window.findChild(ControllerWidget)
        self.graph = window.findChild(Graph)
        assert self.cw is not None and self.graph is not None
        self._steps: list = []

    def then(self, delay_ms: int, fn) -> "Smoke":
        self._steps.append((delay_ms, fn))
        return self

    def run(self, after) -> None:
        """Запустить цепочку; after(exit_code) — в конце (успех/первая ошибка)."""
        self._after = after
        self._next()

    def _next(self) -> None:
        if not self._steps:
            print("SMOKE: все проверки пройдены")
            self._after(0)
            return
        delay, fn = self._steps.pop(0)

        def invoke():
            try:
                fn(self)
            except Exception:
                FAILURES.append(traceback.format_exc())
                print("SMOKE FAIL:\n" + FAILURES[-1])
                self._after(1)
                return
            self._next()

        QTimer.singleShot(delay, invoke)


def _wait_for(cond, what: str, timeout_s: float = 3.0) -> None:
    """Ждать истинности условия с таймаутом."""
    for _ in range(int(timeout_s * 20)):
        if cond():
            print(f"  ok: {what}")
            return
        time.sleep(0.05)
    raise AssertionError(what)


def _rewrite_config(path: str, **value_updates) -> None:
    """Перезаписать values конфига на диске (правка «из консоли»)."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["values"].update(value_updates)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def step_wait_init(s: Smoke) -> None:
    """Дождаться открытия приборов в worker-потоке (таймаут 5 с)."""
    for _ in range(50):
        if s.k.opened and s.ps.connected:
            break
        time.sleep(0.1)
        s.app.processEvents()
    check(s.k.opened, "K2636B открыт")
    check(s.ps.connected, "PS подключена")
    print(f"  info: K2636B.simulated = {s.k.simulated} (ожидаем True без железа)")
    check(s.k.simulated, "K2636B в режиме симуляции")
    check(s.c.state == "idle", "контроллер в idle после инициализации")
    check(os.path.isfile(os.path.join(s.workdir, "config.json")),
          "config.json создан в рабочей папке при старте")
    check(list_files(s.workdir) == {"config.json"},
          "папки образцов до первого start не создаются")


def step_config_startup(s: Smoke) -> None:
    """Поля и лимиты GUI при старте соответствуют config.json; кнопки погашены."""
    cw = s.cw
    with open(os.path.join(s.workdir, "config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    check("sample" not in cfg["values"], "config.json: поля sample нет")
    check(cw.v1_spin.value() == cfg["values"]["V1"], "старт: V1 из config.json")
    check(cw.v1_spin.minimum() == cfg["limits"]["V_min"],
          "старт: лимит V_min в диапазоне спинбокса")
    check(cw.i_max_spin.maximum() == cfg["limits"]["i_max_limit"],
          "старт: лимит i_max в диапазоне спинбокса")
    check(not cw.sample_edit.text(), "старт: поле образца пустое")
    check(not cw.start_button.isEnabled(), "старт: start неактивен без имени образца")
    check(not cw.stop_button.isEnabled(), "старт: stop неактивен в idle")
    from session import DEFAULT_WORKDIR
    check(resolve_workdir() == DEFAULT_WORKDIR, "пользовательский запуск: всегда demo/data/")
    h = s.window.findChild(History)
    check(not hasattr(h, "workdir_button"), "кнопка выбора рабочей папки удалена")
    check(h.add_folder_button.isEnabled(), "кнопка «Добавить папку…» сохранена")

    psw = cw._ps_widget
    check(psw.settings_dialog.isHidden(), "диалог настроек закрыт по умолчанию")
    check(psw.diagnostics_content.isHidden(), "«Диагностика» закрыта по умолчанию")
    check(not psw.port_edit.isVisibleTo(psw),
          "порт не показывается на основной панели")
    check(not psw.ping_button.isVisibleTo(psw),
          "Ping не показывается на основной панели")
    check("Настройки" in psw.settings_button.toolTip(),
          "у кнопки ⚙ есть подсказка «Настройки»")
    check(s.window.right_scroll.widgetResizable(),
          "правая колонка прокручивается (QScrollArea widgetResizable)")
    check(h.minimumHeight() >= 160, "у истории есть реальный minimumHeight")


def step_watcher_idle_write(s: Smoke) -> None:
    """Правка config.json «из консоли» (watcher подтянет в следующем шаге)."""
    _rewrite_config(os.path.join(s.workdir, "config.json"), V1=-0.33)


def step_watcher_idle_check(s: Smoke) -> None:
    check(s.cw.v1_spin.value() == -0.33,
          "watcher: правка config.json автоматически подтянулась в GUI (idle)")


def step_set_params_full(s: Smoke) -> None:
    cw = s.cw
    cw.sample_edit.setText("TEST1")
    check(cw.start_button.isEnabled(), "start активен после ввода имени образца")
    cw.radio_md2.click()
    cw.v1_spin.setValue(-1.0)
    cw.v2_spin.setValue(1.0)
    cw.vs_spin.setValue(0.2)
    check(cw.v1_spin.singleStep() == 0.2 and cw.v2_spin.singleStep() == 0.2,
          "шаг стрелок V1/V2 следует за Vs (кратность шагу развёртки)")
    cw.dt_spin.setValue(0.08)
    cw.i_max_spin.setValue(0.07)
    check(cw._ps_widget.combo_a.isEnabled(), "ячейки контактов доступны после выбора типа чипа")
    check(cw._ps_widget.combo_a.count()
          == len(contact_mapping.chip_choices("MD2", "A")),
          "диапазон контактов MD2 соответствует contact_mapping")
    psw = cw._ps_widget
    row_y = {w.geometry().center().y()
             for w in (psw.combo_a, psw.combo_b, psw.apply_button)}
    check(len(row_y) == 1, "A, B и «Применить» расположены в одной строке")
    cw._ps_widget.combo_a.showPopup()
    cw._ps_widget.combo_a.activated.emit(0)
    s.app.processEvents()
    check(not cw._ps_widget.combo_a.view().isVisible(),
          "список контактов автоматически закрывается после выбора")
    cw._ps_widget.combo_a.setCurrentText("3")
    cw._ps_widget.combo_b.setCurrentText("4")


def step_exercise_scale_and_channel(s: Smoke) -> None:
    """Проверить связи scaleChanged и channelChanged между виджетами."""
    s.cw.radio_log.click()
    check(s.graph._log_scale, "scaleChanged -> set_log_scale(True)")
    check(s.graph.plot_widget.getPlotItem().getViewBox().state["logMode"] == [False, True],
          "лог-режим — через setLogMode оси")
    s.graph.add_point(0.0, -0.01)
    check(list(s.graph.curve.getOriginalDataset()[1]) == [0.01],
          "лог-режим: отрицательный ток отображается как |I|")
    check(s.graph._i == [-0.01], "лог-режим: исходный ток со знаком сохранён")
    s.cw.radio_lin.click()
    check(not s.graph._log_scale, "scaleChanged -> set_log_scale(False)")
    check(list(s.graph.curve.getOriginalDataset()[1]) == [-0.01],
          "линейный режим: восстановлен исходный отрицательный ток")
    s.graph.clear()

    s.aiv = s.window.findChild(ActualIV)
    aiv = s.aiv
    aiv.radio_b.click()
    _wait_for(lambda: s.c.channel == "B", "channelChanged -> set_channel('B')")
    check(aiv.current_channel() == "B", "actual_IV показывает канал B")
    aiv.radio_a.click()
    _wait_for(lambda: s.c.channel == "A", "channelChanged -> set_channel('A')")


def step_exercise_theme(s: Smoke) -> None:
    """Проверить шрифт, рамки виджетов и переключение темы через меню."""
    from PySide6.QtWidgets import QGroupBox
    check(s.app.font().pointSize() >= 12, "базовый шрифт приложения >= 12 pt")
    check(isinstance(s.cw.parentWidget(), QGroupBox), "controller_widget в рамке QGroupBox")
    check(isinstance(s.graph.parentWidget(), QGroupBox), "graph в рамке QGroupBox")
    titles = [box.title() for box in s.window.findChildren(QGroupBox)]
    check("Оформление" not in titles, "отдельная рамка «Оформление» удалена")
    check(s.window.theme_group.isExclusive(), "тема выбирается exclusive QActionGroup")
    check(s.window.theme_actions["Светлая"].isChecked(),
          "в меню отмечена текущая светлая тема")
    s.window.theme_actions["Тёмная"].trigger()
    s.app.processEvents()
    check(s.window.current_theme == "Тёмная", "QAction переключил current_theme")
    check(s.window.theme_actions["Тёмная"].isChecked(),
          "отметка в QActionGroup перешла на тёмную тему")
    check("#2b2b2b" in s.app.styleSheet(), "тёмная тема применена (QSS)")
    s.window.theme_actions["Светлая"].trigger()
    check(s.window.current_theme == "Светлая", "QAction вернул светлую тему")
    check(s.window.theme_actions["Светлая"].isChecked(),
          "отметка в QActionGroup вернулась на светлую тему")
    check("#f5f5f5" in s.app.styleSheet(), "светлая тема применена (QSS)")
    for widget in (s.cw.sample_edit, s.cw.v1_spin, s.cw.v2_spin,
                   s.cw.vs_spin, s.cw.dt_spin, s.cw.i_max_spin):
        check(widget.height() >= widget.fontMetrics().height(),
              f"поле {type(widget).__name__} не ниже fontMetrics")


def step_start(s: Smoke) -> None:
    s._n0 = s.graph.points_count()
    s.cw.start_button.click()


def step_points_flow(s: Smoke) -> None:
    check(s.c.state == "measurements", "после start контроллер в measurements")
    check(s.graph.points_count() > s._n0, "точки идут на график")
    check(s.cw.start_button.text() == "pause", "кнопка стала «pause»")
    check(s.cw.start_button.isEnabled(), "start/pause активен во время измерения")
    check(s.cw.stop_button.isEnabled(), "stop активен во время измерения")
    check(not s.cw.v1_spin.isEnabled(), "поля заблокированы при измерении")
    check(s.k.outputA, "output канала A включён на время измерения")
    sample_dir = os.path.join(s.workdir, "TEST1")
    check(os.path.isdir(sample_dir), "папка образца создана при нажатии start")
    check(os.path.isfile(os.path.join(sample_dir, "local_config.json")),
          "local_config.json создан в папке образца при первом start")
    h = s.window.findChild(History)
    block = h._blocks[sample_dir]
    check(h.tree.topLevelItem(0) is block, "активная папка поднята наверх при start")
    check(block.font(0).bold(), "активная папка выделена жирным при start")
    check(h._locked, "смена активной папки заблокирована во время измерения")
    s.cw.radio_log.click()
    check(s.graph._log_scale, "переключение в лог во время измерения")
    s.cw.radio_lin.click()
    check(not s.aiv.radio_a.isEnabled(), "выбор канала A/B заблокирован во время измерения")
    check(s.cw.progress_bar.value() > 0, "прогресс-бар идёт во время измерения")
    check(s.window.theme_actions["Светлая"].isEnabled(),
          "пункт меню темы доступен во время измерения")
    psw = s.cw._ps_widget
    _wait_for(lambda: psw._confirmed is not None,
              "подтверждение коммутации пришло от worker-потока")
    check("Симуляция: A3" in psw.confirmed_label.text(),
          f"в симуляции подтверждение явно не аппаратное: {psw.confirmed_label.text()!r}")


def step_pause(s: Smoke) -> None:
    s.cw.start_button.click()


def step_paused(s: Smoke) -> None:
    check(s.c.state == "waiting", "после pause контроллер в waiting")
    check(s.cw.start_button.text() == "resume", "кнопка стала «resume»")
    check(s.cw.stop_button.isEnabled(), "stop активен на паузе (досрочное завершение)")
    check(not s.k.outputA, "на паузе output=0 (напряжение снято с образца)")
    check(s.window.findChild(History)._locked,
          "смена активной папки заблокирована на паузе")
    s._paused_count = s.graph.points_count()


def step_paused_frozen(s: Smoke) -> None:
    check(s.graph.points_count() == s._paused_count,
          "на паузе точки не накапливаются")


def step_resume(s: Smoke) -> None:
    s.cw.start_button.click()
    s._resumed_count = s.graph.points_count()


def step_resumed(s: Smoke) -> None:
    check(s.graph.points_count() > s._resumed_count,
          "после resume (с выдержкой delay) точки продолжились")
    check(s.c.state in ("measurements", "idle"),
          f"после resume состояние корректно (measurements/idle), а не {s.c.state}")


def step_stop(s: Smoke) -> None:
    s.cw.stop_button.click()


def step_after_stop(s: Smoke) -> None:
    check(s.c.state == "idle", "после stop контроллер вернулся в idle")
    check(s.cw.start_button.text() == "start", "кнопка вернулась в «start»")
    check(not s.cw.stop_button.isEnabled(), "stop неактивен после остановки (idle)")
    check(s.cw.v1_spin.isEnabled(), "поля разблокированы после остановки")
    check(not s.k.outputA, "после stop output=0")
    check(s.aiv.radio_a.isEnabled(), "выбор канала разблокирован после остановки")
    check(not s.window.findChild(History)._locked,
          "смена активной папки разблокирована после stop")
    check(s.cw.v1_spin.value() == -1.0,
          "local_config не перезагружается при stop (поля — снимок start)")

    sample_dir = os.path.join(s.workdir, "TEST1")
    files = measurement_json_files(sample_dir)
    check(len(files) == 1, f"появился ровно один .json измерения: {files}")
    only = files[0]
    s._data_path = os.path.join(sample_dir, only)

    check(re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_TEST1_A03_B04(_\d+)?\.json$",
                   only) is not None,
          f"имя .json по шаблону с датой: {only}")

    with open(s._data_path, encoding="utf-8") as f:
        d = json.load(f)
    check(d["schema_version"] == 2, "canonical .json: schema_version=2")
    check(set(d) == {"schema_version", "sample", "settings", "timing", "results"},
          "canonical .json: точный набор разделов верхнего уровня")
    sample = d["sample"]
    check(set(sample) == {"name", "chip_type", "contacts"},
          "canonical .json: точный набор полей sample")
    check(sample["name"] == "TEST1" and sample["chip_type"] == "MD2",
          "canonical .json: sample.name/chip_type")
    check(sample["contacts"] == {"A": 3, "B": 4},
          "canonical .json: контакты A/B")
    settings = d["settings"]
    check(set(settings) == {"channel", "start_voltage_V", "end_voltage_V",
                            "voltage_step_V", "delay_s", "current_limit_A"},
          "canonical .json: точный набор settings")
    check(settings["channel"] == "A", "canonical .json: канал развёртки A")
    check(settings["start_voltage_V"] == -1.0
          and settings["end_voltage_V"] == 1.0
          and settings["voltage_step_V"] == 0.2
          and settings["delay_s"] == 0.08
          and settings["current_limit_A"] == 0.07,
          "canonical .json: параметры развёртки (снимок start, не watcher)")
    timing = d["timing"]
    check(set(timing) == {"started_since_app_launch_s",
                          "saved_since_app_launch_s"},
          "canonical .json: точный набор timing")
    check(0 <= timing["started_since_app_launch_s"]
          <= timing["saved_since_app_launch_s"],
          "canonical .json: время start/save — секунды от запуска программы")
    results = d["results"]
    check(set(results) == {"point_count", "voltage_V", "current_A"},
          "canonical .json: точный набор results (два массива v2)")
    check(isinstance(results["point_count"], int)
          and not isinstance(results["point_count"], bool),
          "canonical .json: point_count — целое JSON-число")
    voltages = results["voltage_V"]
    currents = results["current_A"]
    check(isinstance(voltages, list) and isinstance(currents, list),
          "canonical .json: voltage_V/current_A — массивы")
    check(results["point_count"] == len(voltages) == len(currents) > 0,
          "canonical .json: point_count совпадает с длиной обоих массивов")
    check(all(isinstance(value, (int, float))
              and not isinstance(value, bool)
              for value in voltages),
          "canonical .json: voltage_V — реальные JSON-числа, не строки")
    check(all(isinstance(value, (int, float))
              and not isinstance(value, bool)
              for value in currents),
          "canonical .json: current_A — реальные JSON-числа, не строки")

    check(s.graph.points_count() == 0, "после stop живая кривая очищена")


def step_exercise_history(s: Smoke) -> None:
    """История: авто-галочка, ленивое раскрытие, поиск, основная папка, удаление."""
    h = s.window.findChild(History)
    check(h is not None, "виджет истории присутствует в окне")
    s.history = h

    check(s._data_path in h._items,
          "история: свежий canonical .json появился в списке после stop")
    item = h._items[s._data_path]
    block = item.parent()
    check(item.checkState(0) == Qt.CheckState.Checked,
          "история: галочка свежего файла прожата автоматически")
    check(h.tree.topLevelItem(0) is block, "история: блок свежего измерения наверху")
    check(s.graph.history_curve_count() == 1,
          "история: кривая свежего файла показана на графике (из файла)")
    check(not item.icon(0).isNull(), "история: цветной квадрат у отмеченного файла")
    item.setCheckState(0, Qt.CheckState.Unchecked)
    check(s.graph.history_curve_count() == 0, "история: снятие галочки убрало кривую")
    check(not item.icon(0).isNull(), "история: при снятой галочке остаётся прозрачная иконка")
    item.setCheckState(0, Qt.CheckState.Checked)
    check(s.graph.history_curve_count() == 1, "история: повторная галочка вернула кривую")

    alpha = os.path.join(s.workdir, "ALPHA_DD05")
    os.makedirs(alpha)
    with open(os.path.join(alpha, "2026-01-01_00-00-00_asrv_DD05_A01_B02.vac"),
              "w", encoding="utf-8") as f:
        json.dump({"params": {}, "u": [0.0, 1.0], "i": [0.0, 0.1]}, f)
    with open(os.path.join(alpha, "local_config.json"), "w", encoding="utf-8") as f:
        json.dump({"values": {"V1": -0.55}}, f)
    with open(os.path.join(alpha, "arbitrary.json"), "w", encoding="utf-8") as f:
        json.dump({"note": "not a measurement"}, f)
    malformed_path = os.path.join(
        alpha, "2026-01-01_00-00-01_BROKEN_A01_B02.json")
    with open(malformed_path, "w", encoding="utf-8") as f:
        json.dump({"schema_version": 1, "results": {
            "point_count": 1,
            "points": [{"voltage_V": "ноль", "current_A": 0.0}],
        }}, f)
    alpha_block = h._add_block(alpha)
    check(alpha_block.childCount() == 1
          and alpha_block.child(0).text(0) == "…",
          "история: папка добавлена без сканирования вглубь (ленивый блок)")
    alpha_block.setExpanded(True)
    child_texts = [alpha_block.child(j).text(0)
                   for j in range(alpha_block.childCount())]
    check(any(text.endswith(".vac") for text in child_texts),
          "история: раскрытие папки сканирует её (веточное ветвление)")
    check(any(text.endswith(".json") for text in child_texts),
          "история: canonical .json найден при сканировании папки")
    check(all("local_config.json" not in text and "arbitrary.json" not in text
              for text in child_texts),
          "история: конфиг и произвольный JSON не попали в дерево")
    legacy_path = os.path.join(alpha, "2026-01-01_00-00-00_asrv_DD05_A01_B02.vac")
    legacy_item = h._items[legacy_path]
    legacy_item.setCheckState(0, Qt.CheckState.Checked)
    check(s.graph.history_curve_count() == 2,
          "история: старый формат u/i по-прежнему читается")
    legacy_item.setCheckState(0, Qt.CheckState.Unchecked)

    malformed_item = h._items[malformed_path]
    malformed_item.setCheckState(0, Qt.CheckState.Checked)
    check(s.graph.history_curve_count() == 1,
          "история: невалидный canonical .json не дал кривую")
    check("(ошибка)" in malformed_item.text(0),
          "история: невалидный canonical .json помечен «(ошибка)»")

    h.search_edit.setText("dd05")
    check(not alpha_block.isHidden(), "поиск: папка по подстроке имени видна")
    check(block.isHidden(), "поиск: неподходящая папка скрыта")
    h.search_edit.setText("")
    check(not block.isHidden(), "поиск: очистка строки вернула все папки")

    orig_exec = History._exec_menu
    History._exec_menu = lambda self, menu, pos: menu.actions()[0]
    try:
        h._on_context_menu(h.tree.visualItemRect(alpha_block).center())
    finally:
        History._exec_menu = orig_exec
    check(h.tree.topLevelItem(0) is alpha_block,
          "«Сделать активной»: папка поднята наверх")
    check(alpha_block.font(0).bold() and not block.font(0).bold(),
          "«Сделать активной»: жирным выделена только выбранная папка")
    check(s.cw.sample_edit.text() == "ALPHA_DD05",
          "«Сделать активной»: имя образца взято из папки")
    check(s.cw.v1_spin.value() == -0.55,
          "«Сделать активной»: local_config загружен (partial -> global)")
    check(s.cw.v1_spin.value() != -1.0,
          "«Сделать активной»: значения из local_config применены")
    h._forget_block(alpha_block)
    check(h.tree.indexOfTopLevelItem(alpha_block) == -1,
          "«Удалить из Истории»: папка убрана из дерева")
    check(os.path.isdir(alpha), "«Удалить из Истории»: папка осталась на диске")

    opened = []
    orig_exec = History._exec_menu
    orig_open = History._open_in_explorer
    History._exec_menu = lambda self, menu, pos: menu.actions()[2]
    History._open_in_explorer = lambda self, p: opened.append(p)
    try:
        test1_block = h._blocks[os.path.join(s.workdir, "TEST1")]
        h._on_context_menu(h.tree.visualItemRect(test1_block).center())
    finally:
        History._exec_menu = orig_exec
        History._open_in_explorer = orig_open
    check(opened == [os.path.join(s.workdir, "TEST1")],
          "контекстное меню папки: «Открыть в проводнике» открывает её каталог")

    broken = os.path.join(s.workdir, "TEST1", "00-00-00_BROKEN_A01_B01.vac")
    with open(broken, "w", encoding="utf-8") as f:
        f.write("это не json")
    h.add_file(broken)
    broken_item = h._items[broken]
    broken_item.setCheckState(0, Qt.CheckState.Checked)
    check(s.graph.history_curve_count() == 1, "история: битый .vac не дал кривую")
    check("(ошибка)" in broken_item.text(0), "история: битый .vac помечен «(ошибка)»")

    h._delete([s._data_path, broken])
    check(not os.path.exists(s._data_path), "история: файл удалён с диска")
    check(s._data_path not in h._items, "история: файл удалён из списка")
    check(s.graph.history_curve_count() == 0, "история: кривая удалённого файла снята")


def step_set_params_mid(s: Smoke) -> None:
    """Настроить короткую медленную развёртку для проверки ручного stop."""
    cw = s.cw
    cw.sample_edit.setText("TEST2")
    cw.v1_spin.setValue(-0.2)
    cw.v2_spin.setValue(0.2)
    cw.vs_spin.setValue(0.2)
    cw.dt_spin.setValue(0.05)
    s._finished_seen = False
    s.c.finished.connect(lambda: setattr(s, "_finished_seen", True))
    s._times = []
    s.c.pointUpdated.connect(lambda u, i: s._times.append(time.monotonic()))


def step_start_mid(s: Smoke) -> None:
    s.cw.start_button.click()


def step_stop_mid(s: Smoke) -> None:
    """Останавливаем посреди развёртки, пока точки ещё идут."""
    check(s.c.state == "measurements", "сегмент 2: развёртка идёт перед ручным stop")
    check(s.graph.points_count() > 0, "сегмент 2: есть точки перед ручным stop")
    s.cw.stop_button.click()


def step_after_stop_mid(s: Smoke) -> None:
    check(s.c.state == "idle", "после ручного stop — idle")
    check(not s._finished_seen, "при ручном stop finished НЕ эмитится")
    check(not s.k.outputA, "после ручного stop output=0")
    if len(s._times) >= 2:
        intervals = [b - a for a, b in zip(s._times, s._times[1:])]
        check(min(intervals) >= 0.9 * 0.05,
              f"темп delay соблюдён: интервалы {[round(x, 3) for x in intervals]} >= 0.045 с")
    files = measurement_json_files(os.path.join(s.workdir, "TEST2"))
    check(len(files) == 1, f"ручной stop сохранил данные в папку TEST2: {files}")
    with open(os.path.join(s.workdir, "TEST2", files[0]), encoding="utf-8") as f:
        d = json.load(f)
    check(d["sample"]["name"] == "TEST2", "canonical .json сегмента 2: sample=TEST2")


def step_set_params_short(s: Smoke) -> None:
    cw = s.cw
    cw.sample_edit.setText("TEST3")
    cw.v1_spin.setValue(-0.2)
    cw.v2_spin.setValue(0.2)
    cw.vs_spin.setValue(0.2)
    cw.dt_spin.setValue(0.005)
    s._finished_seen = False
    s.c.finished.connect(lambda: setattr(s, "_finished_seen", True))


def step_start_short(s: Smoke) -> None:
    s.cw.start_button.click()


def step_wait_natural_end(s: Smoke) -> None:
    """Поллинг до естественного конца развёртки — флага finished (таймаут 15 с).

    Ориентир — именно сигнал finished: state==idle истинно и ДО обработки
    sig_start worker-потоком, такой поллинг завершается раньше времени."""
    for _ in range(150):
        if s._finished_seen:
            break
        time.sleep(0.1)
        s.app.processEvents()
    check(s._finished_seen, "сигнал finished эмитнут при естественном конце")
    check(s.c.state == "idle", "после естественного конца развёртки — idle")
    check(not s.k.outputA, "после естественного конца output=0")
    check(s.cw.progress_bar.value() == 100, "прогресс 100% после естественного конца")
    files = measurement_json_files(os.path.join(s.workdir, "TEST3"))
    check(len(files) == 1, f"третий эксперимент сохранён в папку TEST3: {files}")


def step_set_params_emergency(s: Smoke) -> None:
    """Развёртка с i_max=1 нА: симуляция упирается в ограничение на 2-й точке."""
    cw = s.cw
    cw.sample_edit.setText("TEST4")
    cw.v1_spin.setValue(-0.2)
    cw.v2_spin.setValue(0.2)
    cw.vs_spin.setValue(0.2)
    cw.dt_spin.setValue(0.005)
    cw.i_max_spin.setValue(1e-9)


def step_start_emergency(s: Smoke) -> None:
    s.cw.start_button.click()


def step_after_emergency(s: Smoke) -> None:
    """Ждать аварийной остановки: причина i_max в статусе GUI (таймаут 10 с).

    Ждать нужно именно ПРИЧИНУ, а не state==idle: idle наблюдается и до
    обработки sig_start worker-потоком — такой поллинг проходит раньше
    времени, и проверки output/finished читают состояние чужого старта."""
    for _ in range(100):
        if "i_max" in s.cw.status_label.text():
            break
        time.sleep(0.1)
        s.app.processEvents()
    check("i_max" in s.cw.status_label.text(),
          f"авария i_max: причина показана в GUI ({s.cw.status_label.text()!r})")
    check(s.c.state == "idle", "авария i_max: контроллер вернулся в idle")
    check(not s.k.outputA, "авария i_max: output=0")
    files = measurement_json_files(os.path.join(s.workdir, "TEST4"))
    check(len(files) == 1, f"авария i_max: данные сохранены в папку TEST4: {files}")


def step_start_emergency_repeat(s: Smoke) -> None:
    """Повторный старт с тем же именем образца — та же папка пополняется."""
    s.cw.start_button.click()


def step_after_emergency_repeat(s: Smoke) -> None:
    for _ in range(100):
        files = measurement_json_files(os.path.join(s.workdir, "TEST4"))
        if len(files) == 2:
            break
        time.sleep(0.1)
        s.app.processEvents()
    check(len(files) == 2,
          f"повторный start с тем же образцом: файлы добавлены в ту же папку: {files}")
    check(s.c.state == "idle", "повторная авария: контроллер в idle")


def step_set_params_connection_error(s: Smoke) -> None:
    s.cw.sample_edit.setText("ERROR_DATA")
    s.cw.v1_spin.setValue(-0.2)
    s.cw.v2_spin.setValue(0.2)
    s.cw.vs_spin.setValue(0.2)
    s.cw.dt_spin.setValue(0.02)
    s.cw.i_max_spin.setValue(0.07)
    s.cw.start_button.click()


def step_connection_error(s: Smoke) -> None:
    check(len(s.c._u) > 0, "перед потерей соединения есть измеренные точки")
    s.k.connectionLost.emit()


def step_after_connection_error(s: Smoke) -> None:
    check(s.c.state == "idle", "потеря соединения: контроллер в idle")
    files = measurement_json_files(os.path.join(s.workdir, "ERROR_DATA"))
    check(len(files) == 1, "потеря соединения: результат сохранён")
    with open(os.path.join(s.workdir, "ERROR_DATA", files[0]), encoding="utf-8") as f:
        d = json.load(f)
    results = d["results"]
    check(results["point_count"] == len(results["voltage_V"])
          == len(results["current_A"]) > 0,
          "потеря соединения: все накопленные точки записаны")
    check(d["timing"]["started_since_app_launch_s"]
          <= d["timing"]["saved_since_app_launch_s"],
          "потеря соединения: сохранены метки времени")


def step_start_empty_error(s: Smoke) -> None:
    s.cw.sample_edit.setText("ERROR_EMPTY")
    s.cw.start_button.click()
    s.k.error.emit("ошибка до первой точки")


def step_after_empty_error(s: Smoke) -> None:
    files = measurement_json_files(os.path.join(s.workdir, "ERROR_EMPTY"))
    check(len(files) == 1, "ошибка до первой точки: файл всё равно создан")
    with open(os.path.join(s.workdir, "ERROR_EMPTY", files[0]), encoding="utf-8") as f:
        d = json.load(f)
    check(d["results"]["voltage_V"] == []
          and d["results"]["current_A"] == []
          and d["results"]["point_count"] == 0,
          "ошибка до первой точки: пустое измерение (0 точек)")
    check(d["sample"]["name"] == "ERROR_EMPTY",
          "ошибка до первой точки: параметры образца сохранены")
    check(d["timing"]["started_since_app_launch_s"]
          <= d["timing"]["saved_since_app_launch_s"],
          "ошибка до первой точки: метки времени сохранены")


def main() -> int:
    workdir = tempfile.mkdtemp(prefix="aps_smoke_")
    app, window, controller, k2636b, ps, deviceThread = build_application(
        workdir=workdir)
    window.show()

    exit_code_holder = [0]

    def after(code: int) -> None:
        exit_code_holder[0] = code
        if code != 0:
            print("SMOKE: прерывание сценария, завершение программы")
        window.close()

    s = Smoke(app, window, controller, k2636b, ps, workdir)
    s.then(0, step_wait_init) \
        .then(100, step_config_startup) \
        .then(0, step_watcher_idle_write) \
        .then(700, step_watcher_idle_check) \
        .then(0, step_set_params_full) \
        .then(0, step_exercise_scale_and_channel) \
        .then(0, step_exercise_theme) \
        .then(0, step_start) \
        .then(150, step_points_flow) \
        .then(0, step_pause) \
        .then(300, step_paused) \
        .then(300, step_paused_frozen) \
        .then(0, step_resume) \
        .then(900, step_resumed) \
        .then(0, step_stop) \
        .then(600, step_after_stop) \
        .then(0, step_exercise_history) \
        .then(100, step_set_params_mid) \
        .then(0, step_start_mid) \
        .then(130, step_stop_mid) \
        .then(500, step_after_stop_mid) \
        .then(100, step_set_params_short) \
        .then(0, step_start_short) \
        .then(0, step_wait_natural_end) \
        .then(100, step_set_params_emergency) \
        .then(0, step_start_emergency) \
        .then(0, step_after_emergency) \
        .then(100, step_start_emergency_repeat) \
        .then(0, step_after_emergency_repeat) \
        .then(100, step_set_params_connection_error) \
        .then(120, step_connection_error) \
        .then(300, step_after_connection_error) \
        .then(0, step_start_empty_error) \
        .then(300, step_after_empty_error)

    s.run(after)

    app.exec()
    code = exit_code_holder[0]
    if FAILURES:
        code = 1
    print(f"SMOKE: завершено, код выхода {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
