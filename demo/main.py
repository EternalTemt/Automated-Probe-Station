import sys
import time

from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtWidgets import QApplication

import theme
from K2636B import K2636B
from PS import PS
from MainWindow import MainWindow
from K2636B_widget import ActualIV
from controller import Controller
from controller_widget import ControllerWidget
from graph_widget import Graph
from history_widget import History
from measurement_file import MeasurementError, read_curves
from ps_widget import PSWidget
from session import DEFAULT_WORKDIR, Session

QC = Qt.ConnectionType.QueuedConnection
PROGRAM_STARTED = time.monotonic()


def resolve_workdir() -> str:
    """Данные приложения всегда сохраняются в demo/data/."""
    # parser = argparse.ArgumentParser(description="Автоматизированная зондовая станция")
    # parser.add_argument("-d", "--directory", default=None)
    # args, _ = parser.parse_known_args()
    # if args.directory:
    #     return os.path.join(DEFAULT_WORKDIR, args.directory)
    return DEFAULT_WORKDIR


def build_application(workdir: str | None = None) -> tuple:
    """Создать приложение, потоки, объекты и окно, не запуская цикл событий.

    workdir=None — demo/data/; в тестах временная папка передаётся явно.
    """
    app = QApplication(sys.argv)
    app.setApplicationName("Automated Probe Station")
    app.setOrganizationName("Automated Probe Station")
    font = app.font()
    font.setPointSize(12)
    app.setFont(font)

    if workdir is None:
        workdir = resolve_workdir()

    deviceThread = QThread()
    deviceThread.setObjectName("deviceThread")

    k2636b = K2636B(debug=False)
    ps = PS(debug=False)
    controller = Controller(k2636b, ps, clock_origin=PROGRAM_STARTED)

    for obj in (controller, k2636b, ps):
        obj.moveToThread(deviceThread)

    graph = Graph()
    ps_widget = PSWidget()
    session = Session(workdir)
    controller_widget = ControllerWidget(ps_widget=ps_widget, session=session)
    actual_iv = ActualIV()
    history = History(workdir=session.workdir)
    window = MainWindow(graph, controller_widget, actual_iv, ps_widget, history,
                        deviceThread)

    wire(app, controller, k2636b, ps, window, graph, history,
         controller_widget, actual_iv, ps_widget, session, deviceThread)

    controller_widget._init_from_config()

    deviceThread.finished.connect(controller.deleteLater)
    deviceThread.finished.connect(k2636b.deleteLater)
    deviceThread.finished.connect(ps.deleteLater)

    deviceThread.start()

    QTimer.singleShot(0, controller.startup.emit)

    return app, window, controller, k2636b, ps, deviceThread


def wire(app, controller, k2636b, ps, window, graph, history,
         controller_widget, actual_iv, ps_widget, session, deviceThread) -> None:
    """Все connect() приложения — в одном месте."""
    controller_widget.sig_start.connect(controller.start, QC)
    controller_widget.sig_start_series.connect(controller.start_series, QC)
    controller_widget.sig_series_pending.connect(controller.set_series_pending, QC)
    controller_widget.sampleStarted.connect(
        lambda sample: history.activate_dir(session.active_directory)
        if session.active_directory else None)
    controller_widget.sampleStarted.connect(lambda: history.set_locked(True))
    def activate_sample_directory(directory: str) -> None:
        # Подсвечивать папку только после успешной загрузки её конфигурации.
        if session.activate_directory(directory):
            history.activate_dir(directory)

    history.sampleActivated.connect(activate_sample_directory)
    session.directoryActivated.connect(controller_widget.on_directory_activated)
    controller.startDone.connect(lambda: history.set_locked(True), QC)
    controller.stopDone.connect(lambda: history.set_locked(False), QC)
    controller.startFailed.connect(lambda: history.set_locked(False), QC)
    controller_widget.sig_pause.connect(controller.pause, QC)
    controller_widget.sig_resume.connect(controller.resume, QC)
    controller_widget.sig_stop.connect(controller.stop, QC)
    actual_iv.channelChanged.connect(controller.set_channel, QC)

    controller.startDone.connect(controller_widget.on_started, QC)
    controller.startFailed.connect(controller_widget.on_start_failed, QC)
    controller.pauseDone.connect(controller_widget.on_paused, QC)
    controller.resumeDone.connect(controller_widget.on_resumed, QC)
    controller.stopDone.connect(controller_widget.on_stopped, QC)
    controller.pointUpdated.connect(graph.add_point, QC)
    controller.progressUpdated.connect(controller_widget.progress_bar.setValue, QC)
    controller.startDone.connect(graph.clear, QC)
    controller.startDone.connect(actual_iv.lock, QC)
    controller.stopDone.connect(actual_iv.unlock, QC)
    controller.startFailed.connect(actual_iv.unlock, QC)

    # После остановки: живая кривая очищается, измерение сразу показывается
    # из сохранённого файла (в истории прожимается галочка).
    controller.stopDone.connect(history.on_measurement_saved, QC)
    controller.stopDone.connect(graph.clear, QC)

    # Серия: каждая сохранённая пара сразу попадает в историю; живая кривая
    # очищается, но GUI между парами НЕ разблокируется (нет stopDone).
    controller.pairSaved.connect(history.on_measurement_saved, QC)
    controller.pairSaved.connect(graph.clear, QC)
    controller.seriesUpdated.connect(controller_widget.on_series_updated, QC)
    controller.seriesError.connect(controller_widget.on_series_error, QC)

    def on_curve_toggled(path: str, on: bool, color) -> None:
        """Галочка истории: построить кривую из .json/.vac или снять её."""
        if not on:
            graph.remove_history_curve(path)
            return
        try:
            u, i = read_curves(path)
            graph.add_history_curve(path, u, i, color)
        except (MeasurementError, OSError) as e:
            print(f"# main: не удалось прочитать {path}: {e}")
            history.mark_error(path)

    history.curveToggled.connect(on_curve_toggled)

    session.configChanged.connect(controller_widget.apply_config_safe)
    session.configError.connect(controller_widget.on_config_error)

    k2636b.newIV_A.connect(actual_iv.on_iv_A, QC)
    k2636b.newIV_B.connect(actual_iv.on_iv_B, QC)

    k2636b.connectionLost.connect(controller.on_connection_lost, QC)
    k2636b.error.connect(controller.on_device_error, QC)

    controller.startup.connect(controller.initialize, QC)

    controller_widget.chipTypeChanged.connect(ps_widget.set_chip_type)
    controller_widget.scaleChanged.connect(graph.set_log_scale)

    # PS: все запросы GUI -> worker-поток, ответы worker -> GUI.
    ps_widget.requestConnect.connect(ps.connect_port, QC)
    ps_widget.requestSimulation.connect(ps.select_simulation, QC)
    ps_widget.requestDisconnect.connect(ps.disconnect_port, QC)
    ps_widget.requestPing.connect(ps.ping, QC)
    ps_widget.requestStatus.connect(ps.status, QC)
    ps_widget.requestApply.connect(ps.apply_contacts, QC)
    ps.modeChanged.connect(ps_widget.on_mode_changed, QC)
    ps.modeChanged.connect(controller_widget.on_ps_mode_changed, QC)
    ps.connectionChanged.connect(ps_widget.on_connection_changed, QC)
    ps.connectionChanged.connect(controller_widget.on_ps_connection_changed, QC)
    ps.chipContactsChanged.connect(ps_widget.on_chip_contacts_changed, QC)
    ps.logMessage.connect(ps_widget.on_log, QC)
    ps.statusReceived.connect(ps_widget.on_status, QC)
    ps.statusReceived.connect(controller_widget.on_ps_status_received, QC)
    ps.error.connect(ps_widget.on_error, QC)
    # Сначала фиксируем итог проверки крышки, затем PSWidget снимает busy:
    # иначе при ошибке STATUS кнопка успела бы включиться со старым результатом.
    ps.operationFinished.connect(controller_widget.on_ps_operation_finished, QC)
    ps.operationFinished.connect(ps_widget.on_operation_finished, QC)
    ps_widget.busyChanged.connect(controller_widget.set_manual_busy)

    # GUI-поток: сначала навсегда выключить виджет и снять lid-pending,
    # затем в worker-поток уходит асинхронный controller.shutdown.
    window.shutdownRequested.connect(controller_widget.on_shutdown)
    window.shutdownRequested.connect(controller.shutdown, QC)
    controller.shutdownDone.connect(window.on_shutdown_done, QC)

    def apply_theme(name: str) -> None:
        app.setStyleSheet(theme.qss(name))
        graph.apply_theme(theme.graph_colors(name))

    window.themeChanged.connect(apply_theme)
    apply_theme(window.current_theme)


def main() -> int:
    app, window, controller, k2636b, ps, deviceThread = build_application()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
