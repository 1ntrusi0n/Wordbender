"""The shared Wordbender palette and desktop widget styling."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from app_info import resource_path


PAPER = "#f4f5f0"
INK = "#242921"
LIME = "#d8ed79"
OLIVE = "#435d23"
BORDER = "#e3e6dc"


def apply_theme(app):
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, PAPER),
        (QPalette.ColorRole.WindowText, INK),
        (QPalette.ColorRole.Base, "#ffffff"),
        (QPalette.ColorRole.AlternateBase, PAPER),
        (QPalette.ColorRole.Text, INK),
        (QPalette.ColorRole.Button, "#ffffff"),
        (QPalette.ColorRole.ButtonText, INK),
        (QPalette.ColorRole.PlaceholderText, "#7b8174"),
        (QPalette.ColorRole.ToolTipBase, INK),
        (QPalette.ColorRole.ToolTipText, "#ffffff"),
        (QPalette.ColorRole.Highlight, OLIVE),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
    ):
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#92998b"))
    app.setPalette(palette)
    stylesheet = """
        QWidget { color: #242921; }
        QMainWindow, QWidget#workspace { background: #f4f5f0; }
        QFrame#header { background: #242921; border: none; }
        QFrame#header QLabel { color: #f6f7f2; background: transparent; }
        QLabel#brand { font-size: 25px; font-weight: 700; }
        QLabel#eyebrow { color: #aab59f; font-size: 10px; font-weight: 600; }
        QLabel#version { color: #d8ed79; font-size: 11px; }
        QLabel#pageTitle { font-size: 23px; font-weight: 700; }
        QLabel#section { font-size: 14px; font-weight: 600; }
        QLabel#count { color: #435d23; font-size: 30px; font-weight: 700; }
        QLabel#muted { color: #727b69; }
        QLabel#badge { color: #435d23; background: #eef4d9; border-radius: 8px; padding: 4px 9px; }
        QFrame#card, QWidget#filterPanel, QWidget#combinePanel { background: white; border: 1px solid #e3e6dc; border-radius: 13px; }
        QFrame#footer { background: white; border: 1px solid #e3e6dc; border-radius: 13px; }
        QWidget#cardBody { background: white; }
        QTabWidget::pane { background: transparent; border: none; }
        QScrollArea { background: transparent; border: none; }
        QScrollArea > QWidget > QWidget { background: transparent; }
        QLineEdit, QPlainTextEdit, QSpinBox, QComboBox, QListWidget {
            background: #fbfcf8; border: 1px solid #dce1d3; border-radius: 8px;
            padding: 8px 10px; selection-background-color: #435d23; selection-color: white;
        }
        QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
            border-color: #8aa354; background: white;
        }
        QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
            color: #939b89; background: #f3f5ee; border-color: #e7eadf;
        }
        QSpinBox QLineEdit { border: none; padding: 0 8px; background: transparent; }
        QSpinBox[stepButtons="false"]::up-button, QSpinBox[stepButtons="false"]::down-button { width: 0; height: 0; }
        QSpinBox[stepButtons="true"] { padding-right: 28px; }
        QSpinBox[stepButtons="true"]::up-button, QSpinBox[stepButtons="true"]::down-button {
            width: 22px; border-left: 1px solid #e3e6dc; background: #f0f3e9;
        }
        QSpinBox[stepButtons="true"]::up-button { subcontrol-origin: border; subcontrol-position: top right; border-top-right-radius: 8px; }
        QSpinBox[stepButtons="true"]::down-button { subcontrol-origin: border; subcontrol-position: bottom right; border-bottom-right-radius: 8px; }
        QSpinBox[stepButtons="true"]::up-arrow { image: url("@UP_ARROW@"); width: 10px; height: 6px; }
        QSpinBox[stepButtons="true"]::down-arrow { image: url("@DOWN_ARROW@"); width: 10px; height: 6px; }
        QComboBox { padding-right: 32px; }
        QComboBox::drop-down { width: 28px; border: none; }
        QComboBox::down-arrow { image: url("@DOWN_ARROW@"); width: 12px; height: 7px; }
        QComboBox QAbstractItemView {
            background: white; color: #242921; border: 1px solid #dce1d3;
            selection-background-color: #eaf1d4; selection-color: #242921;
            padding: 5px;
        }
        QPushButton {
            background: white; color: #435d23; border: 1px solid #dce1d3;
            border-radius: 8px; padding: 9px 14px; font-weight: 600;
        }
        QPushButton:hover { background: #f0f5e3; border-color: #a7ba83; }
        QPushButton:pressed { background: #e2edc6; }
        QPushButton:focus { border-color: #739443; }
        QPushButton#primary { background: #d8ed79; color: #263416; border-color: #d8ed79; }
        QPushButton#primary:hover { background: #cde463; border-color: #cde463; }
        QPushButton#nav {
            color: #747e69; background: transparent; border: 1px solid transparent;
            border-radius: 9px; padding: 10px 16px;
        }
        QPushButton#nav:hover { color: #435d23; background: #e9eddf; }
        QPushButton#nav:checked { color: #435d23; background: white; border-color: #dce3ce; }
        QPushButton#headerButton { color: #d8ed79; background: #31392b; border-color: #46513d; }
        QPushButton#headerButton:hover { background: #435136; }
        QPushButton#quiet { background: transparent; border-color: transparent; color: #727b69; }
        QPushButton#quiet:hover { color: #435d23; background: #edf2e0; }
        QPushButton:disabled, QPushButton#primary:disabled, QPushButton#nav:disabled {
            color: #92998b; background: #edf0e7; border-color: #e3e7da;
        }
        QCheckBox { spacing: 9px; padding: 3px 0; }
        QCheckBox::indicator { width: 17px; height: 17px; }
        QCheckBox:disabled { color: #92998b; }
        QProgressBar { color: #435d23; background: #eaf0de; border: none; border-radius: 4px; min-height: 8px; }
        QProgressBar::chunk { background: #9fbd50; border-radius: 4px; }
        QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
        QScrollBar::handle:vertical { background: #cbd3bc; border-radius: 3px; min-height: 30px; }
        QScrollBar::handle:vertical:hover { background: #a4b38e; }
        QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
        QScrollBar::handle:horizontal { background: #cbd3bc; border-radius: 3px; min-width: 30px; }
        QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
        QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
        QToolTip { color: white; background: #242921; border: 1px solid #435d23; padding: 7px; }
        QDialog { background: #f4f5f0; }
    """
    for token, filename in (("@UP_ARROW@", "chevron-up.png"), ("@DOWN_ARROW@", "chevron-down.png")):
        stylesheet = stylesheet.replace(token, resource_path("icons", filename).as_posix())
    app.setStyleSheet(stylesheet)
