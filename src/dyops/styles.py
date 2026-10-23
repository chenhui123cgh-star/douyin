APP_STYLESHEET = r"""
QWidget {
    background: #f4f6f8;
    color: #18212a;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}

QMainWindow, #workspace, #pageSurface {
    background: #f4f6f8;
}

#sidebar {
    background: #171b20;
    border: 0;
}

#brandLabel {
    background: transparent;
    color: #f4f7fa;
    font-size: 16px;
    font-weight: 600;
    padding: 13px 10px 12px 10px;
}

#navSection {
    background: transparent;
    color: #7f8994;
    font-size: 11px;
    padding: 15px 10px 5px 10px;
}

QPushButton#navButton {
    background: transparent;
    color: #cfd5dc;
    border: 0;
    border-radius: 6px;
    min-height: 42px;
    padding: 0 13px;
    text-align: left;
}

QPushButton#navButton:hover {
    background: #242a31;
    color: #ffffff;
}

QPushButton#navButton:checked {
    background: #293640;
    color: #ffffff;
    border-left: 3px solid #55a2d8;
    padding-left: 10px;
}

#sidebarFooter {
    background: transparent;
    border-top: 1px solid #2b3239;
}

#sidebarFooterTitle {
    background: transparent;
    color: #77828e;
    font-size: 11px;
}

#sidebarEdgeStatus {
    background: transparent;
    color: #d6dde3;
    font-weight: 600;
}

#sidebarMetric {
    background: transparent;
    color: #aab4be;
}

#sidebarMetricMuted {
    background: transparent;
    color: #7f8a95;
}

#topbar {
    background: #ffffff;
    border-bottom: 1px solid #dfe4e8;
}

#pageTitle {
    background: transparent;
    color: #15202b;
    font-size: 20px;
    font-weight: 600;
}

#pageSubtitle, #mutedLabel {
    background: transparent;
    color: #6c7782;
}

#mutedLabel[validationWarning="true"] {
    color: #b5473c;
}

#panel {
    background: #ffffff;
    border: 1px solid #dfe4e8;
    border-radius: 8px;
}

QFrame#commentControlsCard {
    background: #ffffff;
    border: 1px solid #dfe4e8;
    border-radius: 8px;
}

QFrame#embeddedPanel {
    background: transparent;
    border: 0;
}

#embeddedPanel QLabel, #embeddedPanel QCheckBox {
    background: transparent;
}

QFrame#collectionControls {
    background: #ffffff;
    border: 1px solid #dfe4e8;
    border-radius: 7px;
}

#collectionControls QLabel {
    background: transparent;
}

#fieldLabel {
    color: #56636e;
    font-weight: 600;
}

#accountPolicyHint {
    color: #287b94;
    font-size: 12px;
    font-weight: 500;
}

QFrame#collectionLogPanel {
    background: #ffffff;
    border: 1px solid #d5dde3;
    border-radius: 8px;
}

#collectionLogHeader {
    background: transparent;
    border: 0;
}

#collectionLogPanel QLabel {
    background: transparent;
}

#collectionLogTitle, #collectionLogCount {
    background: transparent;
    color: #1d2832;
    font-weight: 600;
}

#collectionLogCount {
    color: #71808b;
}

#resultCountLabel {
    background: transparent;
    color: #77838d;
    font-size: 11px;
    padding: 0 6px 2px 0;
}

#collectionLogPanel QCheckBox {
    background: transparent;
    color: #52616b;
    spacing: 4px;
    font-size: 11px;
}

#collectionLogPanel QCheckBox::indicator {
    width: 13px;
    height: 13px;
    background: #ffffff;
    border: 1px solid #aab6bf;
    border-radius: 2px;
}

#collectionLogPanel QCheckBox::indicator:checked {
    background: #3985b3;
    border-color: #3985b3;
}

QPushButton#collectionLogButton {
    min-height: 22px;
    padding: 0 7px;
    color: #35434d;
    background: #f4f7f9;
    border: 1px solid #52616b;
    border-radius: 4px;
    font-size: 11px;
}

QPushButton#collectionLogButton:hover {
    background: #e9eff3;
    border-color: #93a4b0;
}

QTextBrowser#collectionLogOutput {
    background: #0b0f12;
    color: #68d391;
    border: 1px solid #29333a;
    border-radius: 4px;
    padding: 5px 4px;
    selection-background-color: #315a73;
    font-family: Consolas;
    font-size: 12px;
}

#collectionLogPanel QLabel#collectionLogTitle {
    font-size: 12px;
}

#compactSectionTitle {
    background: transparent;
    color: #18212a;
    font-size: 12px;
    font-weight: 600;
}

#dialogTitle {
    color: #18212a;
    font-size: 16px;
    font-weight: 600;
}

#panel QLabel, #panel QCheckBox {
    background: transparent;
}

#panelTitle {
    background: transparent;
    color: #18212a;
    font-size: 15px;
    font-weight: 600;
}

#fieldLabel {
    color: #51606d;
    font-size: 12px;
}

#queueTitle {
    background: transparent;
    color: #56636e;
    font-size: 11px;
    font-weight: 600;
}

#statusBand {
    background: #eef4f7;
    border: 1px solid #d9e4e9;
    border-radius: 7px;
}

#statusBand QLabel {
    background: transparent;
}

QPushButton {
    background: #ffffff;
    color: #26323d;
    border: 1px solid #cfd6dc;
    border-radius: 6px;
    min-height: 34px;
    padding: 0 12px;
}

QPushButton:hover {
    background: #f7f9fa;
    border-color: #aeb9c3;
}

QPushButton:pressed {
    background: #edf1f4;
}

QPushButton:disabled {
    background: #f0f2f4;
    color: #9aa3ab;
    border-color: #e0e4e7;
}

QPushButton#primaryButton {
    background: #176da8;
    color: #ffffff;
    border-color: #176da8;
}

QPushButton#primaryButton:hover {
    background: #125f94;
    border-color: #125f94;
}

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: #ffffff;
    color: #1d2832;
    border: 1px solid #cfd6dc;
    border-radius: 5px;
    padding: 6px 9px;
    selection-background-color: #dbeaf4;
}

QPlainTextEdit#messageEditor {
    background: #fbfcfd;
    border: 1px solid #bfcbd3;
    border-radius: 5px;
    padding: 9px 10px;
    selection-background-color: #b9d9ea;
    font-size: 14px;
}

QLineEdit, QComboBox, QSpinBox {
    min-height: 22px;
}

QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #4b91bf;
}

QComboBox::drop-down, QSpinBox::up-button, QSpinBox::down-button {
    border: 0;
    width: 22px;
}

QComboBox QAbstractItemView {
    background: #ffffff;
    color: #26323d;
    border: 1px solid #cfd6dc;
    outline: 0;
    padding: 4px;
    selection-background-color: #e7f1f7;
    selection-color: #174f73;
}

QComboBox QAbstractItemView::item {
    min-height: 26px;
    padding: 4px 9px;
    border-radius: 3px;
}

QComboBox QAbstractItemView::item:hover {
    background: #f1f5f7;
    color: #18212a;
}

QCheckBox {
    spacing: 7px;
    background: transparent;
}

QCheckBox::indicator {
    width: 15px;
    height: 15px;
    background: #ffffff;
    border: 1px solid #aeb9c3;
    border-radius: 3px;
}

QCheckBox::indicator:checked {
    background: #176da8;
    border-color: #176da8;
}

QTabWidget::pane {
    background: #ffffff;
    border: 1px solid #dfe4e8;
    border-radius: 6px;
    top: -1px;
}

QTabBar::tab {
    background: transparent;
    color: #68737e;
    border: 0;
    border-bottom: 2px solid transparent;
    min-width: 88px;
    min-height: 34px;
    padding: 0 10px;
}

QTabBar::tab:selected {
    color: #176da8;
    border-bottom-color: #176da8;
    font-weight: 600;
}

QTabBar::tab:hover:!selected {
    color: #26323d;
    background: #eef2f5;
}

QTableWidget {
    background: #ffffff;
    alternate-background-color: #f8fafb;
    border: 0;
    gridline-color: #e5e9ec;
    selection-background-color: #e5f0f7;
    selection-color: #18212a;
}

QHeaderView::section {
    background: #f5f7f9;
    color: #5e6974;
    border: 0;
    border-bottom: 1px solid #dfe4e8;
    padding: 9px 10px;
    font-weight: 600;
}

QTableWidget::item {
    border-bottom: 1px solid #e7ebee;
    padding: 5px 8px;
}

QTableWidget::item:focus {
    border: 0;
    outline: none;
}

QTableWidget#denseResultTable::item {
    padding: 3px 6px;
}

QTableWidget#denseResultTable QHeaderView::section {
    padding: 6px 6px;
}

QScrollBar:vertical {
    width: 8px;
    margin: 0;
    background: #f1f4f6;
    border: 0;
}

QScrollBar:horizontal {
    height: 8px;
    margin: 0;
    background: #f1f4f6;
    border: 0;
}

QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: #c3ccd3;
    border-radius: 4px;
    min-height: 24px;
    min-width: 24px;
}

QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: #9eabb5;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
    height: 0;
    border: 0;
    background: transparent;
}

QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}

QStatusBar {
    background: #ffffff;
    color: #596570;
    border-top: 1px solid #dfe4e8;
}

QToolTip {
    background: #22282e;
    color: #ffffff;
    border: 0;
    padding: 5px 7px;
}
"""

