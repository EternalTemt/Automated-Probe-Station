#!/usr/bin/env python3
"""Minimal PySide6 GUI for sending PING / RELAY commands to the STM32.

WARNING: `RELAY <N> SET|RESET` physically operates the probe-station relays.
The firmware reply only acknowledges the command; it does not verify or
confirm the physical relay state.
"""

from __future__ import annotations

import sys

import serial
from serial.tools import list_ports

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

DEFAULT_BAUDRATE = 115200


class SerialWorker(QThread):
    """Run exactly one bounded serial command off the GUI thread."""

    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, port, baudrate, timeout, command, expected):
        super().__init__()
        self._port = port
        self._baudrate = baudrate
        self._timeout = timeout
        self._command = command
        self._expected = expected

    def run(self):
        try:
            with serial.Serial(
                self._port,
                baudrate=self._baudrate,
                timeout=self._timeout,
                write_timeout=self._timeout,
            ) as sp:
                sp.write((self._command + "\n").encode("ascii"))
                sp.flush()
                raw = sp.readline()
        except (serial.SerialException, OSError) as exc:
            self.failed.emit(f"serial I/O failed: {exc}")
            return

        if not raw:
            self.failed.emit(f"no response within {self._timeout:g}s")
            return
        try:
            response = raw.decode("ascii").strip("\r\n")
        except UnicodeDecodeError:
            self.failed.emit(f"non-ASCII response: {raw!r}")
            return
        if response != self._expected:
            self.failed.emit(
                f"unexpected response {response!r} (expected {self._expected!r})"
            )
            return
        self.succeeded.emit(response)


class Stm32Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("STM32 Command Sender")
        self._thread = None
        self._build_ui()
        self._refresh_ports()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        warning = QLabel(
            "WARNING: SET/RESET physically switch probe-station relays. "
            "The ACK only confirms the command, not the physical relay state."
        )
        warning.setWordWrap(True)
        layout.addWidget(warning)

        port_row = QHBoxLayout()
        self.port_combo = QComboBox()
        self.port_combo.setEditable(True)
        self.port_combo.setInsertPolicy(QComboBox.NoInsert)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self._refresh_ports)
        port_row.addWidget(QLabel("Port:"))
        port_row.addWidget(self.port_combo, 1)
        port_row.addWidget(self.refresh_btn)
        layout.addLayout(port_row)

        form = QFormLayout()
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(0.1, 30.0)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setSingleStep(0.5)
        self.timeout_spin.setValue(2.0)
        form.addRow("Timeout (s):", self.timeout_spin)
        layout.addLayout(form)

        ping_row = QHBoxLayout()
        self.ping_btn = QPushButton("Ping")
        self.ping_btn.clicked.connect(self._ping)
        ping_row.addWidget(self.ping_btn)
        ping_row.addStretch(1)
        layout.addLayout(ping_row)

        relay_row = QHBoxLayout()
        self.relay_spin = QSpinBox()
        self.relay_spin.setRange(1, 8)
        self.set_btn = QPushButton("SET")
        self.set_btn.clicked.connect(lambda: self._relay("SET"))
        self.reset_btn = QPushButton("RESET")
        self.reset_btn.clicked.connect(lambda: self._relay("RESET"))
        relay_row.addWidget(QLabel("Relay:"))
        relay_row.addWidget(self.relay_spin)
        relay_row.addWidget(self.set_btn)
        relay_row.addWidget(self.reset_btn)
        relay_row.addStretch(1)
        layout.addLayout(relay_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view, 1)

    def _refresh_ports(self):
        devices = [p.device for p in list_ports.comports()]
        self.port_combo.clear()
        self.port_combo.addItems(devices)
        self.port_combo.setCurrentIndex(-1)
        self.port_combo.lineEdit().setPlaceholderText("Select or type a serial port")

    def _log(self, message):
        self.log_view.appendPlainText(message)

    def _set_busy(self, busy):
        for widget in (
            self.port_combo,
            self.refresh_btn,
            self.timeout_spin,
            self.ping_btn,
            self.relay_spin,
            self.set_btn,
            self.reset_btn,
        ):
            widget.setEnabled(not busy)

    def _ping(self):
        self._start("PING", "PONG")

    def _relay(self, action):
        number = self.relay_spin.value()
        self._start(f"RELAY {number} {action}", f"OK: Relay {number} {action}")

    def _start(self, command, expected):
        if self._thread is not None:
            return
        port = self.port_combo.currentText().strip()
        if not port:
            self._log("error: select a serial port first")
            return

        self._set_busy(True)
        self._log(f"> {command}")
        thread = SerialWorker(
            port, DEFAULT_BAUDRATE, self.timeout_spin.value(), command, expected
        )
        self._thread = thread
        thread.succeeded.connect(self._on_succeeded)
        thread.failed.connect(self._on_failed)
        thread.finished.connect(self._on_finished)
        thread.start()

    def _on_succeeded(self, response):
        self._log(f"< {response}")

    def _on_failed(self, message):
        self._log(f"error: {message}")

    def _on_finished(self):
        thread = self._thread
        self._thread = None
        self._set_busy(False)
        if thread is not None:
            thread.deleteLater()

    def closeEvent(self, event):
        if self._thread is not None and self._thread.isRunning():
            self._log("busy: wait for the serial command to finish before closing")
            event.ignore()
            return
        super().closeEvent(event)


def main(argv=None):
    app = QApplication(sys.argv if argv is None else argv)
    window = Stm32Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
