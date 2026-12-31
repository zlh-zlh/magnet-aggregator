"""界面样式表（浅色主题）。"""

APP_STYLE = """
* {
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog { background: #f4f6f9; }
QGroupBox {
    border: 1px solid #dfe3ea;
    border-radius: 8px;
    margin-top: 12px;
    padding: 10px 10px 8px 10px;
    background: #ffffff;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
    color: #334155;
}
QListWidget {
    background: #ffffff;
    border: 1px solid #d5dbe5;
    border-radius: 6px;
    padding: 4px;
}
QListWidget::item { padding: 4px 6px; border-radius: 4px; }
QListWidget::item:selected { background: #dbeafe; color: #1e3a8a; }
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QComboBox {
    background: #ffffff;
    border: 1px solid #d5dbe5;
    border-radius: 6px;
    padding: 4px 8px;
    selection-background-color: #2563eb;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border-color: #2563eb;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #d5dbe5;
    selection-background-color: #2563eb;
    selection-color: #ffffff;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #d5dbe5;
    border-radius: 6px;
    padding: 5px 12px;
    color: #1f2937;
}
QPushButton:hover { background: #eef2f7; }
QPushButton:pressed { background: #e2e8f0; }
QPushButton:disabled { color: #9aa4b2; background: #f3f5f8; }
QPushButton#primary {
    background: #2563eb;
    border-color: #2563eb;
    color: #ffffff;
    font-weight: 600;
    padding: 6px 22px;
}
QPushButton#primary:hover { background: #1d4ed8; }
QPushButton#primary:disabled { background: #93b4f5; border-color: #93b4f5; }
QPushButton#cellBtn { padding: 1px 8px; font-size: 12px; border-radius: 4px; }
QTableWidget {
    background: #ffffff;
    border: 1px solid #dfe3ea;
    border-radius: 6px;
    alternate-background-color: #f8fafc;
    gridline-color: #edf0f4;
}
QTableWidget::item { padding: 2px 6px; }
QTableWidget::item:selected { background: #dbeafe; color: #1e3a8a; }
QHeaderView::section {
    background: #eef1f6;
    border: none;
    border-bottom: 1px solid #dfe3ea;
    padding: 6px 8px;
    font-weight: 600;
    color: #475569;
}
QLabel#hintLabel { color: #64748b; font-size: 12px; }
QLabel#summaryLabel { color: #334155; font-weight: 600; }
QFrame#guideBar { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; }
QTabWidget::pane { border: 1px solid #dfe3ea; border-radius: 6px; background: #ffffff; top: -1px; }
QTabBar::tab {
    padding: 6px 16px;
    background: #e8ecf2;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 4px;
}
QTabBar::tab:selected { background: #ffffff; color: #2563eb; font-weight: 600; }
QScrollArea { background: transparent; border: none; }
QStatusBar { background: #ffffff; border-top: 1px solid #dfe3ea; color: #475569; }
QProgressBar { background: #e5e9f0; border: none; border-radius: 5px; }
QProgressBar::chunk { background: #2563eb; border-radius: 5px; }
"""
