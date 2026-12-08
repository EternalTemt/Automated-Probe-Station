THEMES = ("Светлая", "Тёмная")

_QSS = {
    "Светлая": """
QWidget { background: #f5f5f5; color: #1a1a1a; }
QGroupBox { border: 1px solid #c0c0c0; border-radius: 4px; margin-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 3px; }
QPushButton { background: #e0e0e0; border: 1px solid #b0b0b0; border-radius: 4px; padding: 4px 10px; }
QPushButton:disabled { color: #909090; }
QPushButton[segment="true"] { background: #e4e4e4; color: #1a1a1a; border: 2px solid #a8a8a8; border-radius: 4px; padding: 3px 8px; }
QPushButton[segment="true"]:hover { background: #d6d6d6; border-color: #808080; }
QPushButton[segment="true"]:focus { border-color: #2f6fbf; }
QPushButton[segment="true"]:checked { background: #2f6fbf; color: #ffffff; border: 2px solid #174a8a; font-weight: bold; }
QPushButton[segment="true"]:checked:hover { background: #3c7fd0; }
QPushButton[segment="true"]:checked:focus { border: 2px solid #0c2f5c; }
QPushButton[segment="true"]:disabled { background: #ededed; color: #9a9a9a; border-color: #cccccc; }
QPushButton[segment="true"]:checked:disabled { background: #a9c2e0; color: #2a3e52; border: 2px solid #7f9cbd; font-weight: bold; }
QFrame#measurementCard { background: #ffffff; border: 1px solid #d6d6d6; border-radius: 6px; }
QLabel#measurementTitle { color: #555555; background: transparent; }
QLabel#measurementValue { color: #111111; background: transparent; }
QLabel#measurementUnit { color: #555555; background: transparent; }
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox { background: #ffffff; border: 1px solid #b8b8b8; border-radius: 3px; padding: 2px 4px; }
QProgressBar { border: 1px solid #b0b0b0; border-radius: 4px; text-align: center; }
QProgressBar::chunk { background: #4a90d9; }
""",
    "Тёмная": """
QWidget { background: #2b2b2b; color: #e8e8e8; }
QGroupBox { border: 1px solid #555555; border-radius: 4px; margin-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 3px; }
QPushButton { background: #3c3c3c; border: 1px solid #5a5a5a; border-radius: 4px; padding: 4px 10px; }
QPushButton:disabled { color: #707070; }
QPushButton[segment="true"] { background: #3c3c3c; color: #e8e8e8; border: 2px solid #5a5a5a; border-radius: 4px; padding: 3px 8px; }
QPushButton[segment="true"]:hover { background: #474747; border-color: #7a7a7a; }
QPushButton[segment="true"]:focus { border-color: #8fc0f2; }
QPushButton[segment="true"]:checked { background: #2f6fbf; color: #ffffff; border: 2px solid #8fc0f2; font-weight: bold; }
QPushButton[segment="true"]:checked:hover { background: #3a7fd4; }
QPushButton[segment="true"]:checked:focus { border: 2px solid #cfe4fb; }
QPushButton[segment="true"]:disabled { background: #333333; color: #777777; border-color: #4a4a4a; }
QPushButton[segment="true"]:checked:disabled { background: #2a3f56; color: #93a6ba; border: 2px solid #4a6a8c; font-weight: bold; }
QFrame#measurementCard { background: #333333; border: 1px solid #4f4f4f; border-radius: 6px; }
QLabel#measurementTitle { color: #b5b5b5; background: transparent; }
QLabel#measurementValue { color: #f0f0f0; background: transparent; }
QLabel#measurementUnit { color: #b5b5b5; background: transparent; }
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox { background: #3a3a3a; border: 1px solid #5a5a5a; border-radius: 3px; padding: 2px 4px; }
QProgressBar { border: 1px solid #5a5a5a; border-radius: 4px; text-align: center; }
QProgressBar::chunk { background: #3d6ea5; }
""",
}

_GRAPH = {
    "Светлая": {
        "background": "w",
        "foreground": "k",
        "curve": (40, 110, 200),
        "zero": (90, 90, 90),
    },
    "Тёмная": {
        "background": (30, 30, 30),
        "foreground": (230, 230, 230),
        "curve": (90, 160, 240),
        "zero": (160, 160, 160),
    },
}


def qss(name: str) -> str:
    """QSS-стиль темы (неизвестное имя — светлая)."""
    return _QSS.get(name, _QSS["Светлая"])


def graph_colors(name: str) -> dict:
    """Цвета графика (фон, оси, кривая, оси нуля) для темы."""
    return _GRAPH.get(name, _GRAPH["Светлая"])
