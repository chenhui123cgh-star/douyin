"""Modern light theme for the operations console.

Palette:
- Sidebar: deep slate (#0f172a) with a blue active accent (#2563eb).
- Content: light slate (#f1f5f9) surface with white cards (#ffffff).
- Semantic: success #16a34a, warning #d97706, danger #dc2626, info #2563eb.
"""

from pathlib import Path
from typing import Dict

# 样式表里引用的小图标（勾号等）。QSS 只认真实文件路径或 qrc 资源，
# 本项目没有 qrc，所以这里把占位符替换成 assets 目录的绝对路径。
_ASSET_DIR = (Path(__file__).resolve().parent / "assets").as_posix()

# ---------------------------------------------------------------------------
# 主题系统：浅色主题的 QSS 是唯一真源，深色主题通过「颜色映射替换」生成。
# 映射表 key 是浅色 QSS 里出现过的十六进制色，value 是深色下的对应色。
# 这样两套主题永远同步，不会出现「改了浅色、深色漏改」。
# ---------------------------------------------------------------------------

# 侧边栏在浅色/深色下都保持深蓝（视觉锚点，深色下略微加深更协调）。
_LIGHT_SIDEBAR = "#0f172a"

# 浅色 -> 深色 颜色映射（key 唯一，避免字典覆盖导致语义错乱）。
# 语义：浅色里的「深文字」在深色下变「浅文字」；「浅底/浅边」变「深底/深边」。
_DARK_MAP: Dict[str, str] = {
    # —— 背景（浅 -> 深） ——
    "#f1f5f9": "#0b1220",  # 主背景
    "#f8fafc": "#111a2c",  # 次背景/表头/状态栏
    "#fbfdff": "#141d2f",  # 消息编辑器背景
    "#f6f8fb": "#141d2f",  # 确认弹窗卡片
    "#ffffff": "#1a2337",  # 卡片/输入框/表格背景
    # —— 文字（深 -> 浅） ——
    "#0f172a": "#e2e8f0",  # 主文字
    "#1e293b": "#cbd5e1",  # 次级标题文字
    "#334155": "#cbd5e1",  # 按钮文字
    "#475569": "#94a3b8",  # 字段标签/次要文字
    "#64748b": "#94a3b8",  # muted 文字（深色下提亮，保证可读性）
    "#1d4ed8": "#60a5fa",  # 深蓝文字（secondary 按钮/链接，深色下提亮为浅蓝）
    "#1e3a8a": "#60a5fa",  # 更深蓝文字（标签/悬停项，深色下提亮）
    "#94a3b8": "#64748b",  # 更弱的 muted
    "#5b6b80": "#94a3b8",  # 确认弹窗消息文字
    # —— 边框与分隔（浅 -> 深） ——
    "#e2e8f0": "#26344d",  # 卡片/面板边框
    "#eef2f6": "#1e293b",  # 表格网格线
    "#eaecEF": "#26344d",  # 概览卡边框（大小写混用）
    "#cbd5e1": "#33415c",  # 按钮边框
    "#dbe2ec": "#26344d",  # 确认弹窗边框
    "#d8dfe9": "#33415c",  # 取消按钮边框
    # —— 输入框选中/悬浮（浅蓝 -> 深蓝） ——
    "#dbeafe": "#1e3a8a",  # 选中背景
    "#eff6ff": "#16294a",  # 悬浮/浅蓝底
    "#bfdbfe": "#25436b",  # 浅蓝边框
    "#93c5fd": "#3b82f6",  # hover 蓝边框
    "#f1f7ff": "#16294a",  # accountChip hover
}

# 深色主题需要「反转」但浅色里是「透明/渐变」的部分单独处理：
# - qlineargradient 的按钮渐变保持原样（品牌蓝/红，深浅通用）
# - collectionLogOutput 已经是深底（#0f172a 底 + #e2e8f0 字），深色下保持深色但换成纯黑蓝
# - tooltip 深底保持

# 深色下 collectionLogOutput 与 tooltip 的专用色（浅色里它们本来就是深底，不能被上面的
# 全局映射「#0f172a -> #e2e8f0」误伤，需要在替换后再定点修回）
_LOG_PANEL_BG = "#0f172a"  # 日志面板底色（浅色）


def _apply_dark_map(qss: str) -> str:
    """把浅色 QSS 按映射表替换成深色。

    用临时占位 token 一次性替换，避免「A->B 后 B 又被换成 C」的连锁替换
    （例如 #0f172a->#e2e8f0 后又 #e2e8f0->#26344d，导致 #0f172a 最终错变 #26344d）。
    """
    # 先按「色值长度降序」排序，避免短色值前缀误替换长色值
    items = sorted(_DARK_MAP.items(), key=lambda kv: len(kv[0]), reverse=True)
    tokens = []
    for i, (light, dark) in enumerate(items):
        token = "\x00{}~\x00".format(i)  # 不可能出现在 QSS 里的占位符
        qss = qss.replace(light, token)
        tokens.append((token, dark))
    for token, dark in tokens:
        qss = qss.replace(token, dark)
    return qss


def build_stylesheet(theme: str = "light") -> str:
    """生成指定主题的完整 QSS。theme: 'light' | 'dark'。"""
    if theme == "dark":
        return _patch_dark(_apply_dark_map(APP_STYLESHEET))
    return APP_STYLESHEET


APP_STYLESHEET = r"""
QWidget {
    background: #f1f5f9;
    color: #0f172a;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}

QMainWindow, #workspace, #pageSurface {
    background: #f1f5f9;
}

/* ============ Sidebar ============ */

#sidebar {
    background: #ffffff;
    border: 0;
    border-right: 1px solid #e2e8f0;
}

#brandArea {
    background: transparent;
    border-bottom: 1px solid #e2e8f0;
}

#brandLogo {
    background: transparent;
    border-radius: 9px;
}

#brandLabel {
    background: transparent;
    color: #0f172a;
    font-size: 15px;
    font-weight: 700;
}

#brandSubtitle {
    background: transparent;
    color: #64748b;
    font-size: 11px;
}

#navSection {
    background: transparent;
    color: #64748b;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
    padding: 14px 12px 6px 12px;
}

#titleBar {
    background: #ffffff;
    border-bottom: 1px solid #e2e8f0;
}

#titleBarTitle {
    background: transparent;
    color: #0f172a;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#titleBarButton {
    background: transparent;
    color: #64748b;
    border: 0;
    border-radius: 6px;
    font-size: 14px;
}

QPushButton#titleBarButton:hover {
    background: #f1f5f9;
    color: #0f172a;
}

QPushButton#titleBarButton[role="close"]:hover {
    background: #dc2626;
    color: #ffffff;
}

QPushButton#navButton {
    background: transparent;
    color: #475569;
    border: 0;
    border-radius: 8px;
    min-height: 40px;
    padding: 0 12px;
    text-align: left;
    font-size: 13px;
}

QPushButton#navButton:hover {
    background: #f1f5f9;
    color: #0f172a;
}

QPushButton#navButton:checked {
    background: #2563eb;
    color: #ffffff;
    font-weight: 600;
}

#titleBarStatus {
    background: transparent;
    border: none;
}

#titleBarStatusHost {
    background: transparent;
}

#bottomBar {
    background: #f8fafc;
    border-top: 1px solid #e2e8f0;
}

#sidebarDot {
    background: #334155;
    border-radius: 4px;
    min-width: 8px;
    max-width: 8px;
    min-height: 8px;
    max-height: 8px;
}

#sidebarDot[dotState="ok"] {
    background: #4ade80;
}

#sidebarDot[dotState="error"] {
    background: #f87171;
}

#sidebarDot[dotState="waiting"] {
    background: #fbbf24;
}

#titleEdgeStatus {
    background: transparent;
    color: #4ade80;
    font-weight: 600;
    font-size: 12px;
}

#titleEdgeStatus[edgeState="error"] {
    color: #f87171;
}

#titleStatusDivider {
    background: transparent;
    color: rgba(148, 163, 184, 0.40);
    font-size: 12px;
}

#titleAccountPill {
    background: transparent;
    color: #94a3b8;
    font-size: 12px;
    font-weight: 600;
}

#titleAccountPill[metricState="ok"] {
    color: #4ade80;
}

#titleAccountPill[metricState="waiting"] {
    color: #fbbf24;
}

/* ============ Page header ============ */

QPushButton#chipButton {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    color: #1d4ed8;
    font-size: 11px;
    padding: 0px 4px;
}

QPushButton#chipButton:hover {
    border-color: #3b82f6;
    background: #eff6ff;
}

QPushButton#chipButton:pressed {
    background: #dbeafe;
}

#accountTag {
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-radius: 13px;
}

#accountTagLabel {
    color: #1e3a8a;
    font-size: 12px;
    background: transparent;
    border: none;
}

QPushButton#tagClose {
    background: transparent;
    border: none;
    color: #93a4bd;
    font-size: 13px;
    padding: 0px;
    margin: 0px;
}

QPushButton#tagClose:hover {
    color: #dc2626;
}

#accountChip {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
}

#accountChip:hover {
    border-color: #93c5fd;
    background: #f1f7ff;
}

#pageTitle {
    background: transparent;
    color: #0f172a;
    font-size: 20px;
    font-weight: 700;
}

#pageSubtitle, #mutedLabel {
    background: transparent;
    color: #64748b;
}

#mutedLabel[validationWarning="true"] {
    color: #dc2626;
}

/* ============ Cards / panels ============ */

#panel {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
}

QFrame#commentControlsCard {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
}

QFrame#embeddedPanel {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
}

#embeddedPanel QLabel, #embeddedPanel QCheckBox {
    background: transparent;
}

QFrame#collectionControls {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
}

#collectionControls QLabel {
    background: transparent;
}

#fieldLabel {
    color: #475569;
    font-weight: 600;
}

#accountPolicyHint {
    color: #1d4ed8;
    font-size: 12px;
    font-weight: 500;
}

#panelTitle {
    background: transparent;
    color: #0f172a;
    font-size: 14px;
    font-weight: 700;
}

/* ============ Task parameter summary grid ============ */

#summaryCell {
    background: transparent;
}

#summaryKey {
    background: transparent;
    color: #94a3b8;
    font-size: 12px;
}

#summaryValue, #summaryAction {
    background: transparent;
    color: #0f172a;
    font-size: 12px;
    font-weight: 600;
}

/* 弹窗里的分区线 */
#dialogDivider {
    background: #e2e8f0;
    border: 0;
    margin: 6px 0;
}

#compactSectionTitle {
    background: transparent;
    color: #0f172a;
    font-size: 12px;
    font-weight: 600;
}

#queueTitle {
    background: transparent;
    color: #475569;
    font-size: 11px;
    font-weight: 700;
}

#statusBand {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
}

#statusBand QLabel {
    background: transparent;
}

#resultCountLabel {
    background: transparent;
    color: #64748b;
    font-size: 11px;
    padding: 0 6px 0 0;
}

#dialogTitle {
    color: #0f172a;
    font-size: 16px;
    font-weight: 700;
}

/* ============ Overview stat cards ============ */

#statCard {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
}

#statCard QLabel {
    background: transparent;
}

#statValue {
    color: #0f172a;
    font-size: 22px;
    font-weight: 700;
}

#statValue[statTone="success"] { color: #16a34a; }
#statValue[statTone="warning"] { color: #d97706; }
#statValue[statTone="danger"] { color: #dc2626; }

#statLabel {
    color: #64748b;
    font-size: 12px;
    font-weight: 500;
}

#quickEntry {
    background: #ffffff;
    color: #334155;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    min-height: 52px;
    padding: 0 16px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}

#quickEntry:hover {
    background: #eff6ff;
    border-color: #93c5fd;
}

#quickEntry:pressed {
    background: #dbeafe;
}

/* ============ Buttons ============ */

QPushButton {
    background: #ffffff;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    min-height: 34px;
    padding: 0 14px;
    font-weight: 500;
}

QPushButton:hover {
    background: #f8fafc;
    border-color: #94a3b8;
}

QPushButton:pressed {
    background: #f1f5f9;
}

QPushButton:disabled {
    background: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton#primaryButton {
    background: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
    font-weight: 600;
}

QPushButton#primaryButton:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}

QPushButton#primaryButton:pressed {
    background: #1e40af;
}

/* 主按钮的 ID 选择器优先级高于通用 :disabled，不单独写一条的话，
   按钮已经不能点了却还是亮蓝色，用户会以为点了没反应。 */
QPushButton#primaryButton:disabled {
    background: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton#secondaryButton {
    background: #eff6ff;
    color: #1d4ed8;
    border: 1px solid #bfdbfe;
}

QPushButton#secondaryButton:hover {
    background: #dbeafe;
    border-color: #93c5fd;
}

QPushButton#secondaryButton:disabled {
    background: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

/* ============ Inputs ============ */

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: #dbeafe;
}

QLineEdit, QComboBox, QSpinBox {
    min-height: 22px;
}

QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #2563eb;
}

QPlainTextEdit#messageEditor {
    background: #fbfdff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    padding: 10px 12px;
    selection-background-color: #bfdbfe;
    font-size: 14px;
}

QComboBox::drop-down, QSpinBox::up-button, QSpinBox::down-button {
    border: 0;
    width: 24px;
    background: transparent;
}

/* 数字输入框的上下箭头：原来只清了按钮背景、没给图标，
   结果是一个看不见箭头的空白条（用户以为输入框坏了，只能手打数字）。 */
QSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    margin-top: 3px;
    margin-right: 4px;
    width: 16px;
    height: 10px;
}
QSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    margin-bottom: 3px;
    margin-right: 4px;
    width: 16px;
    height: 10px;
}
QSpinBox::up-arrow {
    image: url(__ASSET_DIR__/arrow_up_gray.svg);
    width: 10px;
    height: 10px;
}
QSpinBox::down-arrow {
    image: url(__ASSET_DIR__/arrow_down_gray.svg);
    width: 10px;
    height: 10px;
}

QComboBox::down-arrow {
    image: url(__ASSET_DIR__/arrow_down_gray.svg);
    width: 12px;
    height: 12px;
}

QComboBox QAbstractItemView, QComboBox QListView {
    background: #ffffff;
    color: #0f172a;
    border: none;
    outline: 0;
    padding: 4px;
    selection-background-color: #2563eb;
    selection-color: #ffffff;
    font-size: 13px;
}

/* 下拉项统一行高：原来只给容器 padding，某些 DPI 下 item 高会塌陷、文字叠在一起 */
QComboBox QAbstractItemView::item {
    min-height: 28px;
    padding: 2px 8px;
}

/* 文字别顶到下拉箭头上 */
QComboBox {
    padding-right: 26px;
}

QComboBox QAbstractItemView::item {
    min-height: 30px;
    padding: 6px 12px;
    border-radius: 6px;
    background: transparent;
}

QComboBox QAbstractItemView::item:hover {
    background: #eff6ff;
    color: #1e3a8a;
}

QComboBox QAbstractItemView::item:selected {
    background: #2563eb;
    color: #ffffff;
}

/* ============ Checkbox ============ */

QCheckBox {
    spacing: 7px;
    background: transparent;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    background: #ffffff;
    border: 1px solid #94a3b8;
    border-radius: 4px;
}

QCheckBox::indicator:hover {
    border-color: #2563eb;
}

QCheckBox::indicator:checked {
    background: #2563eb;
    border-color: #2563eb;
    image: url("__ASSET_DIR__/check_white.svg");
}

/* ============ Tabs ============ */

QTabWidget::pane {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    top: -1px;
}

QTabBar::tab {
    background: transparent;
    color: #64748b;
    border: 0;
    border-radius: 8px;
    min-width: 92px;
    min-height: 34px;
    padding: 0 14px;
    margin: 2px 2px;
}

QTabBar::tab:selected {
    color: #2563eb;
    background: #eff6ff;
    font-weight: 600;
}

QTabBar::tab:hover:!selected {
    color: #0f172a;
    background: #f1f5f9;
}

/* ============ Tables ============ */

QTableWidget {
    background: #ffffff;
    alternate-background-color: #f8fafc;
    border: 0;
    gridline-color: #eef2f6;
    selection-background-color: #dbeafe;
    selection-color: #0f172a;
}

QHeaderView::section {
    background: #f8fafc;
    color: #475569;
    border: 0;
    border-bottom: 1px solid #e2e8f0;
    padding: 6px 10px;
    font-weight: 600;
}

QTableWidget::item {
    border-bottom: 1px solid #eef2f6;
    padding: 6px 8px;
}

QTableWidget::item:focus {
    border: 0;
    outline: none;
}

QTableWidget#denseResultTable::item {
    padding: 3px 6px;
}

QTableWidget#denseResultTable QHeaderView::section {
    padding: 7px 6px;
}

/* 表格里放按钮的容器：跟随行底色，不要露出全局 QWidget 的灰底 */
QWidget#tableActionCell {
    background: transparent;
}

QTableWidget#savedTemplateTable::item {
    padding: 0 8px;
}

/* ============ Collection log ============ */

QFrame#collectionLogPanel {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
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
    color: #0f172a;
    font-weight: 600;
}

#collectionLogCount {
    color: #64748b;
}

#collectionLogPanel QCheckBox {
    background: transparent;
    color: #475569;
    spacing: 4px;
    font-size: 11px;
}

#collectionLogPanel QCheckBox::indicator {
    width: 14px;
    height: 14px;
    background: #ffffff;
    border: 1px solid #94a3b8;
    border-radius: 3px;
}

#collectionLogPanel QCheckBox::indicator:checked {
    background: #2563eb;
    border-color: #2563eb;
    image: url("__ASSET_DIR__/check_white.svg");
}

QPushButton#collectionLogButton {
    min-height: 22px;
    padding: 0 8px;
    color: #334155;
    background: #f1f5f9;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    font-size: 11px;
}

QPushButton#collectionLogButton:hover {
    background: #e2e8f0;
    border-color: #94a3b8;
}

QTextBrowser#collectionLogOutput {
    background: #f1f5f9;
    color: #334155;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    padding: 6px 8px;
    selection-background-color: #dbeafe;
    font-family: Consolas;
    font-size: 12px;
}

#collectionLogPanel QLabel#collectionLogTitle {
    font-size: 12px;
}

/* ============ Dialogs ============ */

QDialog {
    background: #f8fafc;
}

QDialog QLabel {
    background: transparent;
}

QFrame#dialogCard {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
}

#dialogCard QLabel {
    background: transparent;
}

QPushButton#dialogCloseButton {
    background: transparent;
    color: #94a3b8;
    border: none;
    border-radius: 7px;
    font-size: 14px;
}

QPushButton#dialogCloseButton:hover {
    background: #f1f5f9;
    color: #334155;
}

QPushButton#dangerButton {
    min-height: 26px;
    padding: 0 10px;
    color: #dc2626;
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 6px;
    font-size: 12px;
}

QPushButton#dangerButton:hover {
    background: #fee2e2;
    border-color: #f87171;
}

QMessageBox {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
}

QMessageBox QLabel {
    background: transparent;
    color: #0f172a;
    font-size: 13px;
    min-width: 280px;
}

QMessageBox QPushButton {
    min-width: 88px;
    min-height: 34px;
    padding: 0 18px;
    background: #ffffff;
    color: #334155;
    border: 1px solid #e2e8f0;
    border-radius: 9px;
    font-size: 13px;
}

QMessageBox QPushButton:hover {
    background: #f1f5f9;
    border-color: #cbd5e1;
}

QMessageBox QPushButton:default {
    background: #2563eb;
    color: #ffffff;
    border: 1px solid #2563eb;
}

QMessageBox QPushButton:default:hover {
    background: #1d4ed8;
    border-color: #1d4ed8;
}

/* ============ Confirm dialog (custom frameless) ============ */

QFrame#confirmCard {
    background: #f6f8fb;
    border: 1px solid #dbe2ec;
    border-radius: 16px;
}

QLabel#confirmTitle {
    background: transparent;
    color: #1e293b;
    font-size: 15px;
    font-weight: 600;
}

QLabel#confirmMessage {
    background: transparent;
    color: #5b6b80;
    font-size: 13px;
    line-height: 1.5;
}

QPushButton#confirmPrimaryButton {
    min-width: 96px;
    min-height: 34px;
    padding: 0 18px;
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                stop: 0 #3b82f6, stop: 1 #2563eb);
    color: #ffffff;
    border: none;
    border-radius: 9px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#confirmPrimaryButton:hover {
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                stop: 0 #2563eb, stop: 1 #1d4ed8);
}

QPushButton#confirmDangerButton {
    min-width: 96px;
    min-height: 34px;
    padding: 0 18px;
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                stop: 0 #ef4444, stop: 1 #dc2626);
    color: #ffffff;
    border: none;
    border-radius: 9px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#confirmDangerButton:hover {
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                stop: 0 #dc2626, stop: 1 #b91c1c);
}

QPushButton#confirmCancelButton {
    min-width: 96px;
    min-height: 34px;
    padding: 0 18px;
    background: #ffffff;
    color: #475569;
    border: 1px solid #d8dfe9;
    border-radius: 9px;
    font-size: 13px;
}

QPushButton#confirmCancelButton:hover {
    background: #eef2f7;
    border-color: #c3ccd9;
}

/* ============ Floating toast ============ */

QLabel#collectionToast {
    background: rgba(255, 255, 255, 190);
    color: #3b82f6;
    border: 1px solid #bfdbfe;
    border-radius: 12px;
    padding: 9px 16px;
    font-size: 13px;
    font-weight: 500;
}

/* ============ Scrollbars ============ */

QScrollBar:vertical {
    width: 9px;
    margin: 0;
    background: #f1f5f9;
    border: 0;
}

QScrollBar:horizontal {
    height: 9px;
    margin: 0;
    background: #f1f5f9;
    border: 0;
}

QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: #cbd5e1;
    border-radius: 4px;
    min-height: 24px;
    min-width: 24px;
}

QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: #94a3b8;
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

/* ============ Status bar / tooltip ============ */

QStatusBar {
    background: #ffffff;
    color: #475569;
    border-top: 1px solid #e2e8f0;
}

QToolTip {
    background: #0f172a;
    color: #f1f5f9;
    border: 0;
    border-radius: 6px;
    padding: 6px 9px;
}
"""

# 把占位符换成真实路径（QSS 不认 :/ 前缀，除非有 qrc 资源）。
APP_STYLESHEET = APP_STYLESHEET.replace("__ASSET_DIR__", _ASSET_DIR)


def _patch_dark(qss: str) -> str:
    """深色主题下，把「浅色真源里会被全局映射误伤或需微调」的元素定点修正。

    浅色真源里侧边栏已是浅色（#ffffff 底 + 深字），全局映射后变成 #1a2337 底，
    这里把侧边栏/标题栏调成更深的蓝黑，保持深色模式下的层次感。
    """
    # 侧边栏：深色下用更深的蓝黑（比内容区背景 #0b1220 略亮，有区分度）
    qss = qss.replace(
        "#sidebar {\n    background: #1a2337;",
        "#sidebar {\n    background: #0d1526;",
    )
    qss = qss.replace(
        "#sidebar {\n    background: #26344d;",
        "#sidebar {\n    background: #0d1526;",
    )
    # 标题栏：深色下最深
    qss = qss.replace(
        "#titleBar {\n    background: #1a2337;",
        "#titleBar {\n    background: #060b16;",
    )
    # 日志输出面板：浅色下是浅底深字，深色下修成纯黑蓝底 + 浅字（更有"终端"质感）
    qss = qss.replace(
        "QTextBrowser#collectionLogOutput {\n"
        "    background: #0b1220;",
        "QTextBrowser#collectionLogOutput {\n"
        "    background: #050a14;",
    )
    # tooltip：浅色下深底浅字，映射后深底被换，修回
    qss = qss.replace(
        "QToolTip {\n    background: #e2e8f0;\n    color: #0b1220;",
        "QToolTip {\n    background: #0f172a;\n    color: #e2e8f0;",
    )
    qss = qss.replace(
        "QToolTip {\n    background: #26344d;",
        "QToolTip {\n    background: #0f172a;",
    )
    # toast（浮动提示）：浅色下半透明白底，深色下用深卡片底
    qss = qss.replace(
        "QLabel#collectionToast {\n    background: rgba(255, 255, 255, 190);",
        "QLabel#collectionToast {\n    background: rgba(26, 35, 55, 235);",
    )
    # 下拉箭头：深色主题下换浅色箭头（避免深色箭头在深色下拉框上不可见）
    qss = qss.replace(
        "image: url({}/arrow_down_gray.svg);".format(_ASSET_DIR),
        "image: url({}/arrow_down_light.svg);".format(_ASSET_DIR),
    )
    qss = qss.replace(
        "image: url({}/arrow_up_gray.svg);".format(_ASSET_DIR),
        "image: url({}/arrow_up_light.svg);".format(_ASSET_DIR),
    )
    # 白字兜底：浅色里「蓝底/选中态白字」用的 #ffffff 被全局映射误换成 #1a2337（深色），
    # 导致深色下蓝按钮上的白字变成深字、看不清。浅色源里没有 color:#1a2337 的文字，
    # 所以深色 QSS 里所有 color:#1a2337 都是 #ffffff 白字的误伤，统一修回白色。
    qss = qss.replace("color: #1a2337;", "color: #ffffff;")
    return qss


# 主题名常量与默认值
THEME_LIGHT = "light"
THEME_DARK = "dark"
DEFAULT_THEME = THEME_LIGHT

