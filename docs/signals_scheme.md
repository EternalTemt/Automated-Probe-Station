# Карта сигналов Automated Probe Station (новый каркас, demo/)

Актуальная версия для каркаса в `demo/`.
Все соединения собираются в ОДНОМ месте — `demo/main.py`, функция `wire()`. При изменении
сигнатур сигналов/слотов этот файл обновлять в первую очередь.

## Потоки и объекты

| Поток | Объекты |
|---|---|
| GUI-поток (главный) | `QApplication`, `MainWindow`, `Graph`, `ControllerWidget`, `ActualIV`, `PSWidget`, `History`, `Session` |
| worker-поток `deviceThread` (`QThread`) | `Controller`, `K2636B`, `PS` |

Правила обмена (раздел «Многопоточность» ТЗ):

- между потоками — только сигналы/слоты, все межпоточные connect — с
  `Qt.ConnectionType.QueuedConnection` (константа `QC` в `main.py`);
- контроллер внутри worker-потока вызывает методы `K2636B` и `PS` **напрямую**
  (одна очередь событий, гонки нет) — в таблицах ниже это «прямые вызовы»;
- GUI драйверы напрямую не вызывает; исключение — подписка `ActualIV` на
  сигналы-уведомления `K2636B.newIV_*` (подписка на сигнал — не вызов);
- данные между потоками — копии простых типов в аргументах сигналов.

Запуск: `build_application()` в `demo/main.py` — порядок строго по ТЗ
(QApplication → объекты без родителей → moveToThread → виджеты → wire() →
`deviceThread.start()` → открытие приборов сигналом `controller.startup`
уже в worker-потоке через `QTimer.singleShot(0, ...)`).

Завершение: `MainWindow.closeEvent` (первый раз ignore + `shutdownRequested`,
повторный — accept) → `Controller.shutdown` в worker-потоке →
`shutdownDone` → `MainWindow.on_shutdown_done` в GUI-потоке →
`deviceThread.quit()` + `wait()` → повторный `close()` с accept.
Слот окна исполняется в GUI-потоке, потому что MainWindow там живёт, —
поэтому `QThread::wait()` не вызывается из самого deviceThread и отдельный
QObject-координатор не нужен.

## Конечный автомат измерения (Controller)

Три глобальных состояния: `idle` (измерения не было — задание параметров),
`measurements` (основной процесс — работает железо, снимается ВАХ),
`waiting` (режим ожидания — цикл остановлен, просмотр промежуточных
результатов). Константы `IDLE/MEASUREMENTS/WAITING` в `demo/controller.py`.
Все действия — **на переходах**, состояние — только охрана переходов.

| Переход | Инициатор | Действия контроллера на переходе |
|---|---|---|
| idle → measurements | `ControllerWidget.sig_start` | валидация параметров → `PS.set_contacts(a, b)` (только `True` пропускает, иначе `startFailed`) → `K2636B.set_i_max_*` → `set_output_*=1` (с перепроверкой `get_output_*`) → построение плана 0→V2→V1→0 → `startDone` → цикл точек |
| measurements → waiting | `sig_pause` | отмена запланированных точек (поколение `_token`), `set_output_*=0` → `pauseDone` |
| waiting → measurements | `sig_resume` | `set_output_*=1`, возврат напряжения точки `_idx-1`, выдержка delay (`QTimer.singleShot`), продолжение цикла → `resumeDone` |
| measurements/waiting → idle | `sig_stop` (кнопка stop) **или** естественный конец плана | `set_output_*=0`, V=0, сохранение .vac, `stopDone(vac_path)`; при естественном конце дополнительно `finished` |
| measurements → idle (авария i_max) | измеренный `|I| >= i_max` (проверка в `_measure_point`) | те же действия, что по stop (output=0, V=0, сохранение данных) + `startFailed(причина)` — GUI показывает «Экстренная остановка: \|I\| достиг i_max» |
| measurements/waiting → idle (авария прибора) | `K2636B.connectionLost` / `K2636B.error` | попытка `output=0`, V=0, сохранение накопленных данных, `stopDone(vac_path)`, `startFailed(причина)` |

Цикл развёртки событийный: одна точка = `set_voltage` → выдержка delay через
`QTimer.singleShot` в worker-потоке → `get_iv` → `pointUpdated(u, i)` →
внутренний сигнал `sig_next_point` (QueuedConnection) → слот `next_point`.
`while`/`time.sleep` не используются — pause/stop успевают между точками.
Семантика delay (ТЗ): задержка стартует сразу после `get_iv` предыдущей
точки и отсрочивает следующее измерение, покрывая время установления нового
напряжения (`set_voltage` выполняется в её начале); время установления
неизвестно, поэтому delay задаётся пользователем с запасом.
Отмена отложенных вызовов — через счётчик поколений `Controller._token`
(pause/stop/завершение инкрементируют; замыкание таймера срабатывает
только при совпадении поколения).

## GUI → контроллер (команды, QueuedConnection)

| Сигнал | Слот | Аргументы / смысл |
|---|---|---|
| `ControllerWidget.sig_start` | `Controller.start` | `dict`: sample, V1, V2, Vs, dt, chipType, i_max, scale, contactA, contactB, session_dir (активная папка: внешняя переиспользуется, новый образец получает `<workdir>/<sample>`), limits (только глобальные) |
| `ControllerWidget.sig_pause` | `Controller.pause` | пауза (output=0) |
| `ControllerWidget.sig_resume` | `Controller.resume` | продолжение (output=1, возврат V, выдержка delay) |
| `ControllerWidget.sig_stop` | `Controller.stop` | останов + сохранение (кнопка stop; для серии — останов всей серии) |
| `ControllerWidget.sig_start_series` | `Controller.start_series` | `dict` как у `sig_start`, плюс `pairs: [(A, B), ...]`; один запуск всей серии |
| `ControllerWidget.sig_series_pending` | `Controller.set_series_pending` | `list[(A, B)]` — перед Resume передать итоговую очередь ожидающих пар |
| `ActualIV.channelChanged` | `Controller.set_channel` | `str` "A"/"B" — канал развёртки (в idle) |
| `MainWindow.shutdownRequested` | `Controller.shutdown` | завершение программы (см. порядок выше) |
| (внутренний) `Controller.sig_next_point` | `Controller.next_point` | самоперепланировка цикла (QueuedConnection) |

Доступность кнопок (ControllerWidget): в idle `start` неактивен, пока поле
«Образец» пустое; `stop` неактивен в idle и активен в measurements и
waiting (досрочное завершение, в т.ч. с паузы).

### Серия пар (`SeriesDialog`, немодальное окно)

- Очередь набирается из логических контактов `contact_mapping.chip_choices`
  (плитки A, затем B; «Выбрать все» — все A×B, включая равные номера).
- Каждая пара проходит обычную одиночную развёртку и сохраняется отдельным
  canonical v2 JSON. Перед SET контроллер подтверждает output=0; после ACK SET
  ждёт 125 мс (PreciseTimer) и только затем включает output.
- `pause` разрешает править только pending-часть; текущая и выполненные
  неизменяемы. Правка уходит в очередь раньше `resume`, поэтому применяется до
  продолжения текущей пары.
- `stop`, `i_max`, ошибки связи/ACK/output/сохранения останавливают всю серию;
  уже сохранённые файлы остаются, незапущенная пара файла не создаёт.
- Между парами GUI не разблокируется: `pairSaved` только пополняет историю и
  очищает живую кривую; разблокировка — по `stopDone` в конце серии.

## Контроллер → GUI (статус и данные, QueuedConnection)

| Сигнал | Слот(ы) | Смысл |
|---|---|---|
| `Controller.startDone` | `ControllerWidget.on_started`, `Graph.clear`, `ActualIV.lock`, `History.set_locked(True)` | измерение запущено: блокировать поля, выбор канала и смену активной папки |
| `Controller.startFailed(str)` | `ControllerWidget.on_start_failed`, `ActualIV.unlock`, `History.set_locked(False)` | старт отклонён или измерение аварийно завершено: причина в status_label, idle, история разблокирована |
| `Controller.pauseDone` | `ControllerWidget.on_paused` | кнопка → «resume» |
| `Controller.resumeDone` | `ControllerWidget.on_resumed` | кнопка → «pause» |
| `Controller.stopDone(str)` | `ControllerWidget.on_stopped`, `History.on_measurement_saved`, `Graph.clear`, `ActualIV.unlock`, `History.set_locked(False)` | остановлено; str — путь к .vac ("" при ошибке сохранения). Файл показывается из истории, поля и активация папки разблокируются |
| `Controller.pointUpdated(u, i)` | `Graph.add_point` | точка развёртки на график I(U) |
| `Controller.progressUpdated(int)` | `ControllerWidget.progress_bar.setValue` | процент выполнения развёртки (измерено точек / всего в плане — при постоянном темпе Δt это доля затраченного времени); 0 на старте и при stop, 100 при естественном конце |
| `Controller.finished` | (подписка опциональна, слушает smoke_check) | естественный конец развёртки (после `stopDone`) |
| `Controller.shutdownDone` | `MainWindow.on_shutdown_done` | приборы закрыты — можно гасить поток и окно |
| `Controller.seriesUpdated(dict)` | `ControllerWidget.on_series_updated` → `SeriesDialog.set_snapshot` | active/paused/current/completed/pending; текущая и выполненные пары неизменяемы |
| `Controller.pairSaved(str)` | `History.on_measurement_saved`, `Graph.clear` | пара серии сохранена отдельным v2 JSON; история пополняется, живая кривая чистится, GUI не разблокируется |
| `Controller.seriesError(str)` | `ControllerWidget.on_series_error` | отклонённая правка pending-очереди (не меняет состояние серии) |

## Межвиджетные связи (GUI-поток, AutoConnection)

| Сигнал | Слот | Смысл |
|---|---|---|
| `ControllerWidget.chipTypeChanged(str)` | `PSWidget.set_chip_type` | тип чипа OP2/MD2 → диапазон контактов 1..13 / 1..15, ячейки доступны |
| `ControllerWidget.scaleChanged(bool)` | `Graph.set_log_scale` | True = логарифмическая шкала и отображение \|I\| для живой и исторических кривых; исходные I со знаком сохраняются |
| `MainWindow.themeChanged(str)` | apply_theme (замыкание в `wire()`) | применить тему: `app.setStyleSheet(theme.qss(name))` + `graph.apply_theme(theme.graph_colors(name))` |
| `History.curveToggled(str, bool, QColor)` | on_curve_toggled (замыкание в `wire()`) | прочитать новый `data` или старые `u/i`, построить/снять кривую; битый файл → `History.mark_error(path)` |
| `ControllerWidget.sampleStarted(str)` | замыкание `History.activate_dir(session.active_directory)`, `History.set_locked(True)` | подготовить папку, поднять и выделить жирным, запретить смену во время измерения |
| `History.sampleActivated(str)` | `Session.activate_directory(dir_path)` | «Сделать активной»: передаётся полный путь; values = global + local, limits глобальные; физических SET нет |
| `Session.directoryActivated(str)` | `ControllerWidget.on_directory_activated` | в поле образца подставляется basename активированной папки |
| `Session.configChanged(dict)` | `ControllerWidget.apply_config_safe` | активный конфиг изменён на диске: применить в idle, во время измерения/паузы — отложить до stop |
| `Session.configError(str)` | `ControllerWidget.on_config_error` | конфиг битый/неизвестный/вне диапазона: показать ошибку и запретить запуск, прежние значения не подменять |
| `ActualIV.channelChanged(str)` | см. также таблицу GUI → контроллер | виджет сам переключает отображаемый канал |

Прямые вызовы внутри GUI-потока: `ControllerWidget._collect_params()` →
`PSWidget.get_contacts()` и `Session.prepare_measurement(sample)`; `apply_config()` →
`PSWidget.set_contacts(a, b)`. При старте `build_application()` вызывает
`ControllerWidget._init_from_config()` для применения config.json. Смена
имени образца не переключает конфиг; активация существующей папки его загружает.

## Контроллер → драйверы (worker-поток, прямые вызовы)

Диспетчеризация по `Controller.channel` ("A"/"B"):

| Вызов | Драйвер | Смысл |
|---|---|---|
| `set_contacts(a, b) → bool` | `PS` | коммутация до подачи напряжения; `False`/`error` → `startFailed` |
| `release()` | `PS` | разомкнуть все реле (shutdown) |
| `set_i_max_A/B(limit)` | `K2636B` | `smuX.source.limiti` ДО включения output |
| `set_output_A/B(bool)` | `K2636B` | главный рубильник; только на время измерения |
| `get_output_A/B() → bool` | `K2636B` | фактический статус (перепроверка после установки) |
| `set_voltage_A/B(v)` | `K2636B` | уровень развёртки |
| `get_iv_A/B() → (i, v)` | `K2636B` | измерение точки |
| `open()` / `close()` | `K2636B` | по сигналу `startup` / из `shutdown` |
| `connect()` / `close()` | `PS` | аналогично |

## Драйверы → подписчики (уведомления)

| Сигнал | Получатель | Тип соединения | Смысл |
|---|---|---|---|
| `K2636B.newIV_A / newIV_B(tuple)` | `ActualIV.on_iv_A / on_iv_B` | QueuedConnection | живая пара (i, v) — виджет показывает выбранный канал |
| `K2636B.newOut_A / newOut_B(bool)` | (пока без подписчиков; слушает контроллер возвратом `get_output_*`) | — | фактический статус output |
| `K2636B.connectionLost` | `Controller.on_connection_lost` | QueuedConnection | прибор не отвечает → аварийная остановка |
| `K2636B.error(str)` | `Controller.on_device_error` | QueuedConnection | расхождение статуса output и пр. → аварийная остановка |
| `PS.contactsChanged(a, b)` | (резерв под будущий GUI; контроллер проверяет возврат `True`) | — | подтверждённая коммутация |
| `PS.released` | (резерв) | — | все реле разомкнуты |
| `PS.error(str)` | (резерв; контроллер ловит `False` от `set_contacts`) | — | ошибка станции |

## Сохранение данных (только Controller)

- Рабочая папка пользовательского запуска — всегда `demo/data/`
  (`DEFAULT_WORKDIR`, в `.gitignore`); CLI и GUI-переключатели отключены.
- Папка `demo/data/<sample>/` создаётся и активируется при start нового
  образца. В ней — `local_config.json` (копия глобального конфига при первом
  старте; values накладываются на глобальные, limits только глобальные) и `.vac`.
  Активной может быть внешняя папка: измерение сохраняется по её полному пути.
- Имя результата: `YYYY-MM-DD_HH-MM-SS_<образец>_A<NN>_B<NN>.vac`, при
  коллизии — `_1`, `_2`, …
- Содержимое: `params`, относительные монотонные `started_at`/`saved_at`
  (секунды от запуска программы), `columns: ["V", "I"]` и `data` — пары
  строк V/I с шестью знаками после запятой в экспоненциальной записи.
  Загрузка также поддерживает старые массивы `u`/`i`.
- Сохранение выполняется при естественном конце, stop, i_max, ошибке
  драйвера и потере соединения, включая пустой `data` после успешного start.
- Серия сохраняет каждую пару отдельным canonical v2 JSON с её логическими
  контактами; незапущенная (ещё не измерявшаяся) пара файла не создаёт.
- CSV и PNG не создаются.

## Проверка

`demo/smoke_check.py` — headless-прогон во временной папке (`tempfile`,
`demo/data/` не засоряется). Покрывает полный цикл start/pause/resume/stop,
фиксированный workdir, config.json, активную папку (полный путь) и её
блокировку, загрузку local_config при активации, новый формат пар V/I и времени,
прозрачные иконки, контекстные меню, ручной и естественный конец, i_max,
сохранение при потере соединения и ошибке до первой точки, повторный start
и shutdown. Запуск:

```bash
QT_QPA_PLATFORM=offscreen .asp_env/bin/python demo/smoke_check.py
```
