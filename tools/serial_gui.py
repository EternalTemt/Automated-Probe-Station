import sys

import serial
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class CommandWorker(QThread):
    message = Signal(str)

    def __init__(self, port, baudrate, command, wait_reply, timeout):
        super().__init__()
        self.port = port
        self.baudrate = baudrate
        self.command = command
        self.wait_reply = wait_reply
        self.timeout = timeout

    def run(self):
        try:
            # Opens the port for this transaction and closes it afterward.
            with serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.timeout,
                write_timeout=self.timeout,
            ) as device:
                # Equivalent to PowerShell: $port.WriteLine("PING")
                payload = (self.command + "\n").encode("ascii")
                written = device.write(payload)

                if written != len(payload):
                    raise serial.SerialTimeoutException("Incomplete write")

                device.flush()
                self.message.emit(f"TX: {self.command}")

                if self.wait_reply:
                    # Assumes the board ends each response with a newline.
                    response = device.readline()

                    if response:
                        text = response.decode(
                            "ascii", errors="replace"
                        ).rstrip("\r\n")
                        self.message.emit(f"RX: {text}")
                    else:
                        self.message.emit(
                            "TIMEOUT: no reply. The command may still "
                            "have executed; it will NOT be retried."
                        )
                else:
                    self.message.emit(
                        "Sent without waiting for a reply "
                        "(execution not confirmed)."
                    )

        except (serial.SerialException, OSError, UnicodeError) as error:
            self.message.emit(f"ERROR: {error}")


class SerialWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.worker = None
        self.setWindowTitle("Serial Command Sender")
        self.resize(650, 420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.port = QLineEdit("COM7")

        self.baudrate = QSpinBox()
        self.baudrate.setRange(1, 4_000_000)
        self.baudrate.setValue(115200)

        self.timeout = QDoubleSpinBox()
        self.timeout.setRange(0.1, 30.0)
        self.timeout.setValue(2.0)
        self.timeout.setSuffix(" s")

        # Examples only: any single-line ASCII command can be entered.
        self.command = QComboBox()
        self.command.setEditable(True)
        self.command.addItems(["PING", "ROUTE 1 1", "STATUS"])

        self.wait_reply = QCheckBox("Wait for a newline-terminated reply")
        self.wait_reply.setChecked(True)

        form.addRow("Serial port:", self.port)
        form.addRow("Baud rate:", self.baudrate)
        form.addRow("Reply timeout:", self.timeout)
        form.addRow("Command:", self.command)
        form.addRow("", self.wait_reply)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.send_button = QPushButton("Send command")
        self.send_button.clicked.connect(self.send_command)
        buttons.addWidget(self.send_button)

        clear_button = QPushButton("Clear log")
        buttons.addWidget(clear_button)
        layout.addLayout(buttons)

        layout.addWidget(QLabel(
            "Commands may operate real hardware. "
            "No automatic retries or command validation are performed."
        ))

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        clear_button.clicked.connect(self.log.clear)
        layout.addWidget(self.log)

    def send_command(self):
        if self.worker is not None:
            return

        port = self.port.text().strip()
        command = self.command.currentText()

        if not port or not command.strip():
            self.log.appendPlainText("ERROR: enter a port and command.")
            return

        if "\r" in command or "\n" in command:
            self.log.appendPlainText("ERROR: send one command at a time.")
            return

        try:
            command.encode("ascii")
        except UnicodeEncodeError:
            self.log.appendPlainText("ERROR: command must contain ASCII text.")
            return

        self.send_button.setEnabled(False)
        self.log.appendPlainText(f"Opening {port}…")

        self.worker = CommandWorker(
            port=port,
            baudrate=self.baudrate.value(),
            command=command,
            wait_reply=self.wait_reply.isChecked(),
            timeout=self.timeout.value(),
        )
        self.worker.message.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.command_finished)
        self.worker.start()

    def command_finished(self):
        worker = self.worker
        self.worker = None
        self.send_button.setEnabled(True)
        worker.deleteLater()

    def closeEvent(self, event):
        if self.worker is not None:
            self.log.appendPlainText(
                "Wait for the current transaction before closing."
            )
            event.ignore()
            return
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = SerialWindow()
    window.show()
    sys.exit(app.exec())