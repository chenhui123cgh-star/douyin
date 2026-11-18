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
    "#edf3fb": "#0a1421",  # 主背景（B 雾面白昼）
    "#f1f5f9": "#0a1421",  # 兼容旧浅灰底
    "#f8fafc": "#0e1d31",  # 次背景/表头/状态栏
    "#f6faff": "#0e1d31",  # B 次背景
    "#fbfdff": "#101f33",  # 消息编辑器背景
    "#f6f8fb": "#13243a",  # 确认弹窗卡片
    "#f7fbff": "#13243a",  # B 浅卡片
    "#ffffff": "#14243a",  # 卡片/输入框/表格背景
    # —— 文字（深 -> 浅） ——
    "#0c1e38": "#e8f1fd",  # B 主文字
    "#0f172a": "#e8f1fd",  # 主文字（兼容旧值）
    "#1b3350": "#d3e2f2",  # 次级标题文字
    "#1e293b": "#d3e2f2",  # 旧次级标题
    "#334b67": "#b7c9de",  # B 次级文字
    "#324b66": "#b9d1ea",  # B 日志正文
    "#334155": "#c7d7e8",  # 按钮文字
    "#475569": "#b7c9de",  # 字段标签/次要文字
    "#647b99": "#8298b4",  # B muted 文字
    "#64748b": "#8298b4",  # muted 文字（兼容旧值）
    "#1d4ed8": "#60a5fa",  # 深蓝文字（secondary 按钮/链接）
    "#1e3a8a": "#60a5fa",  # 更深蓝文字（标签/悬停项）
    "#94a3b8": "#6c809a",  # 更弱的 muted
    "#5b6b80": "#afc2d8",  # 确认弹窗消息文字
    # —— 边框与分隔（浅 -> 深） ——
    "#d8e5f5": "#29425f",  # B 卡片/面板边框
    "#e2e8f0": "#29425f",  # 旧卡片边框
    "#e6eef9": "#1d3149",  # B 表格网格线
    "#eef2f6": "#1d3149",  # 旧表格网格线
    "#eaecEF": "#29425f",  # 概览卡边框（大小写混用）
    "#c9d9ec": "#33506f",  # B 输入/按钮边框
    "#cbd5e1": "#33506f",  # 旧按钮边框
    "#dbe2ec": "#29425f",  # 确认弹窗边框
    "#d8dfe9": "#33506f",  # 取消按钮边框
    # —— 输入框选中/悬浮（浅蓝 -> 深蓝） ——
    "#dceaff": "#1e3a5f",  # B 选中背景
    "#dbeafe": "#1e3a5f",  # 旧选中背景
    "#eaf2ff": "#1b3350",  # B 悬浮/浅蓝底
    "#eff6ff": "#1b3350",  # 旧悬浮/浅蓝底
    "#c7dbff": "#2b4c74",  # B 浅蓝边框
    "#bfdbfe": "#2b4c74",  # 旧浅蓝边框
    "#8fb8ff": "#3b82f6",  # B hover 蓝边框
    "#93c5fd": "#3b82f6",  # 旧 hover 蓝边框
    "#f5f9ff": "#152742",  # B accountChip hover
    "#f1f7ff": "#152742",  # 旧 accountChip hover
    # —— 语义色（浅 -> 深） ——
    "#c0392b": "#f87171",  # danger 文字
    "#dc2626": "#f87171",  # 旧 danger
    "#0f8a5f": "#4ade80",  # success 文字
    "#16a34a": "#4ade80",  # 旧 success
    "#a9600a": "#fbbf24",  # warning 文字
    "#d97706": "#fbbf24",  # 旧 warning
    # —— 危险态浅底（浅 -> 深） ——
    "#fef2f2": "#3a1d22",
    "#fecaca": "#7f2a32",
    "#fee2e2": "#4a2228",
    "#fafcff": "#101f33",  # 表格斑马纹
    "#f4f8fe": "#0b1220",  # 日志面板浅底
    # —— 品牌蓝与红色按钮渐变（深色下同步提亮） ——
    "#2563eb": "#3b82f6",
    "#1e40af": "#2563eb",
    "#93a4bd": "#6c809a",
    "#e57373": "#f87171",
    "#ef4444": "#ef4444",
    "#b91c1c": "#991b1b",
    "#d94a3a": "#f87171",
    "#a93226": "#d94a3a",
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
    background: #edf3fb;
    color: #0c1e38;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}

/* 文字与勾选控件不画底色，避免在白色卡片上出现「页面底色的小方块」。 */
QLabel, QCheckBox, QRadioButton {
    background: transparent;
}

/* 页面根容器透明，露出 WorkspaceSurface 画的环境光；卡片/表格仍有自己的底色。 */
QWidget#workspace, QStackedWidget {
    background: transparent;
}

QWidget[pageRoot="true"] {
    background: transparent;
}

/* 私信内容页的整页容器、滚动区和 viewport：透明后和别的页一样
   透出 WorkspaceSurface 雾面渐变。 */
QWidget#pageBody, QScrollArea#pageScroll, QWidget#pageScrollViewport {
    background: transparent;
}

QMainWindow, #workspace, #pageSurface {
    background: #edf3fb;
}

/* ============ Sidebar ============ */

#sidebar {
    background: rgba(255, 255, 255, 0.70);
    border: 0;
    border-right: 1px solid rgba(37, 99, 235, 0.13);
}

#brandArea {
    background: transparent;
    border-bottom: 1px solid rgba(37, 99, 235, 0.10);
}

#brandLogo {
    background: transparent;
    border-radius: 9px;
}

#brandLabel {
    background: transparent;
    color: #0c1e38;
    font-size: 15px;
    font-weight: 700;
}

#brandSubtitle {
    background: transparent;
    color: #647b99;
    font-size: 11px;
}

#navSection {
    background: transparent;
    color: #647b99;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
    padding: 14px 12px 6px 12px;
}

#titleBar {
    background: rgba(255, 255, 255, 0.62);
    border-bottom: 1px solid rgba(37, 99, 235, 0.10);
}

#titleBarTitle {
    background: transparent;
    color: #0c1e38;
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
    background: #f5f9ff;
    color: #0c1e38;
}

QPushButton#titleBarButton[role="close"]:hover {
    background: #dc2626;
    color: #ffffff;
}

QPushButton#navButton {
    background: transparent;
    color: #334b67;
    border: 0;
    border-radius: 8px;
    min-height: 40px;
    padding: 0 12px;
    text-align: left;
    font-size: 13px;
}

QPushButton#navButton:hover {
    background: rgba(37, 99, 235, 0.07);
    color: #0c1e38;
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
    background: rgba(255, 255, 255, 0.50);
    border-top: 1px solid rgba(37, 99, 235, 0.13);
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
    border: 1px solid #c9d9ec;
    border-radius: 7px;
    color: #1d4ed8;
    font-size: 11px;
    padding: 0px 6px;
}

QPushButton#chipButton:hover {
    border-color: #8fb8ff;
    background: #eaf2ff;
}

QPushButton#chipButton:pressed {
    background: #dceaff;
}

#accountTag {
    background: #eaf2ff;
    border: 1px solid #c7dbff;
    border-radius: 13px;
}

#accountTagLabel {
    color: #1d4ed8;
    font-size: 12px;
    background: transparent;
    border: none;
}

QPushButton#accountOverflowTag {
    background: #eaf2ff;
    border: 1px solid #c7dbff;
    border-radius: 13px;
    color: #1d4ed8;
    font-size: 12px;
    padding: 0px 8px;
}

QPushButton#accountOverflowTag:hover {
    background: #dceaff;
    border-color: #8fb8ff;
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
    background: #f6faff;
    border: 1px solid #d8e5f5;
    border-radius: 9px;
}

#accountChip:hover {
    border-color: #8fb8ff;
    background: #f5f9ff;
}

#pageTitle {
    background: transparent;
    color: #0c1e38;
    font-size: 23px;
    font-weight: 700;
}

#pageSubtitle, #mutedLabel {
    background: transparent;
    color: #647b99;
    font-size: 11.5px;
}

#cardTitle {
    background: transparent;
    color: #0c1e38;
    font-size: 13px;
    font-weight: 700;
}

#toolbarHint {
    background: transparent;
    color: #647b99;
    font-size: 10.5px;
}

#metricDivider {
    background: #d8e5f5;
}

QLabel#tagChip {
    background: #eaf2ff;
    color: #2563eb;
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}

QFrame#livePill {
    background: #eaf2ff;
    border: none;
    border-radius: 11px;
}

QLabel#livePillDot {
    background: #2563eb;
    border-radius: 2px;
}

QLabel#livePillText {
    background: transparent;
    color: #2563eb;
    font-size: 10.5px;
    font-weight: 600;
}

#mutedLabel[validationWarning="true"] {
    color: #c0392b;
}

/* ============ Cards / panels ============ */

#panel {
    background: rgba(255, 255, 255, 0.70);
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 14px;
}

QFrame#commentControlsCard {
    background: rgba(255, 255, 255, 0.70);
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 14px;
}

QFrame#embeddedPanel {
    background: rgba(255, 255, 255, 0.70);
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 12px;
}

#embeddedPanel QLabel, #embeddedPanel QCheckBox {
    background: transparent;
}

/* 已选账号横条：只做滚动容器，不再套一层卡片 */
QScrollArea#accountStrip {
    background: transparent;
    border: 0;
}

/* 运行设置整页放在滚动区里：滚动区本身和 viewport 都要透明，
   否则 Fusion 默认的白色 viewport 会把一组卡片包成一个白色外框。 */
QScrollArea#settingsScroll {
    background: transparent;
    border: 0;
}

QScrollArea#settingsScroll QWidget#qt_scrollarea_viewport,
QWidget#settingsScrollBody {
    background: transparent;
    border: 0;
}

QScrollArea#accountStrip QWidget#qt_scrollarea_viewport,
QWidget#accountHost {
    background: transparent;
}

QFrame#collectionControls {
    background: rgba(255, 255, 255, 0.70);
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 14px;
}

#collectionControls QLabel {
    background: transparent;
}

#fieldLabel {
    color: #334b67;
    font-weight: 600;
}

#accountPolicyHint {
    color: #647b99;
    font-size: 10.5px;
    font-weight: 500;
}

#panelTitle {
    background: transparent;
    color: #0c1e38;
    font-size: 13px;
    font-weight: 700;
}

#cardNote {
    background: transparent;
    color: #647b99;
    font-size: 10.5px;
    font-weight: 500;
}

#guideLine {
    background: transparent;
    color: #43536b;
    font-size: 12px;
}

#guideValue {
    background: transparent;
    color: #2f6fed;
    font-size: 12px;
    font-weight: 600;
}

#guideNote {
    background: transparent;
    color: #7a8ba3;
    font-size: 11px;
}

#guideNav {
    background: transparent;
    border: none;
    outline: none;
}

#mcAccounts::item {
    border-radius: 10px;
    margin-bottom: 4px;
}

#mcAccounts::item:hover {
    background: rgba(37, 99, 235, 0.08);
}

#mcAccounts::item:selected {
    background: rgba(37, 99, 235, 0.20);
}

#mcAvatar {
    background: rgba(37, 99, 235, 0.14);
    color: #1d4ed8;
    border-radius: 13px;
    font-size: 12px;
    font-weight: 700;
}

#mcAccountName {
    background: transparent;
    color: #1b3350;
    font-size: 12.5px;
    font-weight: 600;
}

#mcAccountBadge {
    background: #dc2626;
    color: #ffffff;
    border-radius: 8px;
    min-width: 16px;
    max-height: 16px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 0 4px;
}

#liveLog {
    background: #f6faff;
    border: 1px solid #d8e5f5;
    border-radius: 10px;
    color: #324b66;
    font-family: "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
    padding: 6px 8px;
}

#mcOverlay {
    background: #ffffff;
    color: #647b99;
    border-radius: 10px;
}

#mcHost {
    background: #f2f5f9;
    border-radius: 10px;
}

#guideNav::item {
    color: #334b67;
    border-radius: 8px;
    padding: 9px 10px;
    margin-bottom: 2px;
}

#guideNav::item:hover {
    background: rgba(37, 99, 235, 0.07);
    color: #0c1e38;
}

#guideNav::item:selected {
    background: rgba(37, 99, 235, 0.13);
    color: #2f6fed;
    font-weight: 600;
}

/* ============ Task parameter summary grid ============ */

#summaryCell {
    background: transparent;
}

#summaryKey {
    background: transparent;
    color: #647b99;
    font-size: 12px;
}

#summaryValue, #summaryAction {
    background: transparent;
    color: #0c1e38;
    font-size: 12px;
    font-weight: 600;
}

/* 弹窗里的分区线 */
#dialogDivider {
    background: #d8e5f5;
    border: 0;
    margin: 6px 0;
}

#compactSectionTitle {
    background: transparent;
    color: #0c1e38;
    font-size: 12px;
    font-weight: 600;
}

#queueTitle {
    background: transparent;
    color: #0c1e38;
    font-size: 13px;
    font-weight: 700;
}

#queueStat, #queueStatSuccess, #queueStatInfo, #queueStatDanger {
    background: transparent;
    font-size: 12px;
    font-weight: 600;
}

#queueStat {
    color: #647b99;
}

#queueStatSuccess {
    color: #0f8a5f;
}

#queueStatInfo {
    color: #1d4ed8;
}

#queueStatDanger {
    color: #c0392b;
}

#statusBand {
    background: #f6faff;
    border: 1px solid #d8e5f5;
    border-radius: 12px;
}

#statusBand QLabel {
    background: transparent;
}

#resultCountLabel {
    background: transparent;
    color: #647b99;
    font-size: 11px;
    padding: 0 6px 0 0;
}

#dialogTitle {
    color: #0c1e38;
    font-size: 16px;
    font-weight: 700;
}

/* ============ Overview stat cards ============ */

#statCard {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.84),
        stop:1 rgba(255, 255, 255, 0.64));
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 14px;
}

#statCard QLabel {
    background: transparent;
}

#statValue {
    color: #0c1e38;
    font-size: 24px;
    font-weight: 700;
}

#statValue[statTone="success"] { color: #0f8a5f; }
#statValue[statTone="warning"] { color: #a9600a; }
#statValue[statTone="danger"] { color: #c0392b; }

#statLabel {
    color: #647b99;
    font-size: 12px;
    font-weight: 500;
}

#quickEntry {
    background: rgba(255, 255, 255, 0.72);
    color: #334b67;
    border: 1px solid rgba(37, 99, 235, 0.16);
    border-radius: 12px;
    min-height: 52px;
    padding: 0 16px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}

#quickEntry:hover {
    background: rgba(255, 255, 255, 0.95);
    border-color: rgba(37, 99, 235, 0.30);
}

#quickEntry:pressed {
    background: rgba(37, 99, 235, 0.09);
}

/* ============ Buttons ============ */

QPushButton {
    background: rgba(255, 255, 255, 0.72);
    color: #0c1e38;
    border: 1px solid rgba(37, 99, 235, 0.16);
    border-radius: 9px;
    min-height: 32px;
    padding: 0 12px;
    font-weight: 600;
}

QPushButton:hover {
    background: rgba(255, 255, 255, 0.95);
    border-color: rgba(37, 99, 235, 0.30);
}

QPushButton:pressed {
    background: rgba(37, 99, 235, 0.09);
}

QPushButton:disabled {
    background: rgba(255, 255, 255, 0.42);
    color: #94a3b8;
    border-color: rgba(37, 99, 235, 0.08);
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
    background: #f6faff;
    color: #94a3b8;
    border-color: #d8e5f5;
}

QPushButton#secondaryButton {
    background: #eaf2ff;
    color: #1d4ed8;
    border: 1px solid #c7dbff;
}

QPushButton#secondaryButton:hover {
    background: #dceaff;
    border-color: #8fb8ff;
}

QPushButton#secondaryButton:disabled {
    background: #f6faff;
    color: #94a3b8;
    border-color: #d8e5f5;
}

/* ============ Inputs ============ */

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: rgba(255, 255, 255, 0.78);
    color: #0c1e38;
    border: 1px solid rgba(55, 95, 150, 0.18);
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: #dceaff;
}

QLineEdit, QComboBox, QSpinBox {
    min-height: 22px;
}

QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #2563eb;
}

QPlainTextEdit#messageEditor {
    background: #fbfdff;
    border: 1px solid #c9d9ec;
    border-radius: 9px;
    padding: 10px 12px;
    selection-background-color: #c7dbff;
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
    color: #0c1e38;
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
    background: #eaf2ff;
    color: #1d4ed8;
}

QComboBox QAbstractItemView::item:selected {
    background: #2563eb;
    color: #ffffff;
}

/* 右键菜单：默认由系统绘制，深色模式下会白得刺眼，统一换成 B 的浮层配色。 */
QMenu {
    background: #ffffff;
    color: #0c1e38;
    border: 1px solid #d8e5f5;
    border-radius: 10px;
    padding: 6px;
}

QMenu::item {
    min-height: 26px;
    padding: 5px 28px 5px 14px;
    border-radius: 6px;
    background: transparent;
}

QMenu::item:selected {
    background: #eaf2ff;
    color: #1d4ed8;
}

QMenu::item:disabled {
    color: #94a3b8;
}

QMenu::separator {
    height: 1px;
    background: #e6eef9;
    margin: 4px 8px;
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

/* 页签外层不要继承页面底色，否则页签下方会留一条方角色带。 */
QTabWidget,
QTabBar {
    background: transparent;
}

QTabWidget::pane {
    /* 页签内容不再叠一层卡片：外层容器负责卡片，pane 只负责承载页面 */
    background: transparent;
    border: 0;
    border-radius: 0;
    top: 0;
}

QTabBar::tab {
    background: transparent;
    color: #647b99;
    border: 1px solid transparent;
    border-radius: 9px;
    min-width: 92px;
    min-height: 34px;
    padding: 0 14px;
    /* 底部留 4px，避免 pane 顶边压住选项卡下圆角 */
    margin: 2px 2px 4px 2px;
}

QTabBar::tab:selected {
    color: #0c1e38;
    background: rgba(255, 255, 255, 0.92);
    border: 1px solid rgba(37, 99, 235, 0.16);
    font-weight: 600;
}

QTabBar::tab:hover:!selected {
    color: #0c1e38;
    background: rgba(37, 99, 235, 0.05);
}

/* ============ Tables ============ */

QTableWidget {
    background: #f6faff;
    alternate-background-color: rgba(37, 99, 235, 0.022);
    border: 1px solid rgba(37, 99, 235, 0.07);
    border-radius: 10px;
    gridline-color: rgba(37, 99, 235, 0.07);
    selection-background-color: rgba(37, 99, 235, 0.10);
    selection-color: #0c1e38;
}

QTableWidget QWidget {
    background: transparent;
}

QTableWidget::indicator {
    width: 12px;
    height: 12px;
    background: #ffffff;
    border: 1px solid #94a3b8;
    border-radius: 3px;
}

QTableWidget::indicator:checked {
    background: #2563eb;
    border-color: #2563eb;
    image: url("__ASSET_DIR__/check_white.svg");
}

QHeaderView::section {
    background: rgba(240, 246, 255, 0.86);
    color: #334b67;
    border: 0;
    border-bottom: 1px solid rgba(37, 99, 235, 0.10);
    padding: 6px 10px;
    font-weight: 600;
}

QTableWidget::item {
    border-bottom: 1px solid rgba(37, 99, 235, 0.07);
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
    background: rgba(255, 255, 255, 0.70);
    border: 1px solid rgba(37, 99, 235, 0.13);
    border-radius: 14px;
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
    color: #0c1e38;
    font-weight: 600;
}

#collectionLogCount {
    color: #647b99;
}

#collectionLogPanel QCheckBox {
    background: transparent;
    color: #334b67;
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
    color: #334b67;
    background: #f6faff;
    border: 1px solid #c9d9ec;
    border-radius: 7px;
    font-size: 11px;
}

QPushButton#collectionLogButton:hover {
    background: #eaf2ff;
    border-color: #8fb8ff;
}

QTextBrowser#collectionLogOutput {
    background: rgba(255, 255, 255, 0.42);
    color: #324b66;
    border: 1px solid rgba(37, 99, 235, 0.10);
    border-radius: 9px;
    padding: 6px 8px;
    selection-background-color: #dceaff;
    font-family: Consolas;
    font-size: 12px;
}

#collectionLogPanel QLabel#collectionLogTitle {
    font-size: 13px;
}

/* ============ Dialogs ============ */

QDialog {
    background: #edf3fb;
}

QDialog QLabel {
    background: transparent;
}

QFrame#dialogCard {
    background: #ffffff;
    border: 1px solid #d8e5f5;
    border-radius: 16px;
}

#dialogCard QLabel {
    background: transparent;
}

QPushButton#dialogCloseButton {
    background: transparent;
    color: #94a3b8;
    border: none;
    border-radius: 8px;
    font-size: 14px;
}

QPushButton#dialogCloseButton:hover {
    background: #f5f9ff;
    color: #334b67;
}

QPushButton#dangerButton {
    min-height: 26px;
    padding: 0 10px;
    color: #c0392b;
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 7px;
    font-size: 12px;
}

QPushButton#dangerButton:hover {
    background: #fee2e2;
    border-color: #e57373;
}

QMessageBox {
    background: #ffffff;
    border: 1px solid #d8e5f5;
    border-radius: 16px;
}

QMessageBox QLabel {
    background: transparent;
    color: #0c1e38;
    font-size: 13px;
    min-width: 280px;
}

QMessageBox QPushButton {
    min-width: 88px;
    min-height: 34px;
    padding: 0 18px;
    background: #ffffff;
    color: #334b67;
    border: 1px solid #d8e5f5;
    border-radius: 9px;
    font-size: 13px;
}

QMessageBox QPushButton:hover {
    background: #f5f9ff;
    border-color: #c9d9ec;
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
    background: #ffffff;
    border: 1px solid #d8e5f5;
    border-radius: 16px;
}

QLabel#confirmTitle {
    background: transparent;
    color: #0c1e38;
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
                                stop: 0 #d94a3a, stop: 1 #c0392b);
    color: #ffffff;
    border: none;
    border-radius: 9px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#confirmDangerButton:hover {
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                                stop: 0 #c0392b, stop: 1 #a93226);
}

QPushButton#confirmCancelButton {
    min-width: 96px;
    min-height: 34px;
    padding: 0 18px;
    background: #ffffff;
    color: #334b67;
    border: 1px solid #c9d9ec;
    border-radius: 9px;
    font-size: 13px;
}

QPushButton#confirmCancelButton:hover {
    background: #f5f9ff;
    border-color: #8fb8ff;
}

/* ============ Floating toast ============ */

QLabel#collectionToast {
    background: rgba(255, 255, 255, 242);
    color: #0c1e38;
    border: 1px solid rgba(37, 99, 235, 0.28);
    border-radius: 12px;
    padding: 9px 16px 9px 40px;
    font-size: 12.5px;
    font-weight: 500;
}

/* ============ Scrollbars ============ */

QScrollBar:vertical {
    width: 9px;
    margin: 0;
    background: #edf3fb;
    border: 0;
}

QScrollBar:horizontal {
    height: 9px;
    margin: 0;
    background: #edf3fb;
    border: 0;
}

QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: #c9d9ec;
    border-radius: 4px;
    min-height: 24px;
    min-width: 24px;
}

QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: #8fb8ff;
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
    color: #334b67;
    border-top: 1px solid #d8e5f5;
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

    侧边栏/标题栏/半透明面板在浅色真源里已是 B 的 rgba 雾面值，全局映射不会处理
    rgba，因此统一放到函数末尾的「夜间雾面覆盖」块里显式替换。
    """
    # 日志输出面板：浅色下是浅底深字，深色下修成纯黑蓝底 + 浅字（更有"终端"质感）
    qss = qss.replace(
        "QTextBrowser#collectionLogOutput {\n"
        "    background: #0b1220;",
        "QTextBrowser#collectionLogOutput {\n"
        "    background: #050a14;",
    )
    # tooltip：浅色下深底浅字，映射后深底被换，修回
    qss = qss.replace(
        "QToolTip {\n    background: #e8f1fd;\n    color: #0a1421;",
        "QToolTip {\n    background: #0c1e38;\n    color: #e8f1fd;",
    )
    qss = qss.replace(
        "QToolTip {\n    background: #29425f;",
        "QToolTip {\n    background: #0c1e38;",
    )
    # 未读角标：全局映射会把底 #dc2626 提亮成 #f87171、把白字 #ffffff 变成深字，
    # 结果白字压浅红对比度只有 2.8:1，夜间基本看不清。这里整块定点改回
    # 饱和红底 + 白字（对比度 4.8:1）。放在末尾覆盖，同选择器后者生效。
    qss += """
#mcAccountBadge {
    background: #dc2626;
    color: #ffffff;
    border-radius: 8px;
    min-width: 16px;
    max-height: 16px;
    font-size: 10.5px;
    font-weight: 700;
    padding: 0 4px;
}
"""

    # toast（浮动提示）：浅色下半透明白底，深色下用深卡片底
    qss = qss.replace(
        "QLabel#collectionToast {\n    background: rgba(255, 255, 255, 214);",
        "QLabel#collectionToast {\n    background: rgba(20, 36, 58, 235);",
    )
    qss = qss.replace(
        "border: 1px solid rgba(37, 99, 235, 0.20);",
        "border: 1px solid rgba(96, 158, 255, 0.35);",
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
    # 白字兜底：浅色里「蓝底/选中态白字」用的 #ffffff 被全局映射误换成 #14243a（深色），
    # 导致深色下蓝按钮上的白字变成深字、看不清。浅色源里没有 color:#14243a 的文字，
    # 所以深色 QSS 里所有 color:#14243a 都是 #ffffff 白字的误伤，统一修回白色。
    qss = qss.replace("color: #14243a;", "color: #ffffff;")
    # B 夜间：半透明雾面面板。浅色里的 rgba(...) 不会被十六进制 _DARK_MAP 命中，
    # 这里显式覆盖，避免夜间仍透出浅色白雾。
    qss += r"""
/* ============ B · 夜间雾面覆盖 ============ */
#sidebar {
    background: rgba(20, 36, 57, 0.64);
    border-right: 1px solid rgba(96, 158, 255, 0.16);
}

#brandArea {
    border-bottom: 1px solid rgba(96, 158, 255, 0.10);
}

#titleBar {
    background: rgba(10, 20, 34, 0.66);
    border-bottom: 1px solid rgba(96, 158, 255, 0.12);
}

#bottomBar {
    background: rgba(8, 17, 29, 0.55);
    border-top: 1px solid rgba(96, 158, 255, 0.16);
}

QPushButton#navButton:hover {
    background: rgba(96, 158, 255, 0.075);
    color: #e8f1fd;
}

#panel, QFrame#commentControlsCard, QFrame#embeddedPanel, QFrame#collectionControls {
    background: rgba(20, 36, 57, 0.70);
    border: 1px solid rgba(96, 158, 255, 0.16);
}

#statCard {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(28, 48, 74, 0.76),
        stop:1 rgba(17, 32, 52, 0.60));
    border: 1px solid rgba(96, 158, 255, 0.16);
}

QTableWidget {
    background: #1b3049;
    alternate-background-color: rgba(255, 255, 255, 0.018);
    border: 1px solid rgba(96, 158, 255, 0.09);
    border-radius: 10px;
    gridline-color: rgba(96, 158, 255, 0.09);
    selection-background-color: rgba(59, 130, 246, 0.14);
    selection-color: #e8f1fd;
}

QHeaderView::section {
    background: rgba(28, 46, 70, 0.82);
    color: #b7c9de;
    border-bottom: 1px solid rgba(96, 158, 255, 0.10);
}

QTableWidget::item {
    border-bottom: 1px solid rgba(96, 158, 255, 0.09);
}

QFrame#collectionLogPanel {
    background: rgba(20, 36, 57, 0.70);
    border: 1px solid rgba(96, 158, 255, 0.16);
}

QTextBrowser#collectionLogOutput {
    background: rgba(5, 12, 22, 0.48);
    color: #b9d1ea;
    border: 1px solid rgba(96, 158, 255, 0.12);
}

QPushButton#quickEntry {
    background: rgba(255, 255, 255, 0.055);
    color: #e8f1fd;
    border: 1px solid rgba(130, 170, 225, 0.20);
}

QPushButton#quickEntry:hover {
    background: rgba(255, 255, 255, 0.10);
    border-color: rgba(130, 170, 225, 0.32);
}

QPushButton#quickEntry:pressed {
    background: rgba(59, 130, 246, 0.14);
}

QTabWidget::pane {
    background: transparent;
    border: 0;
    border-radius: 0;
    top: 0;
}

QTabBar::tab:selected {
    color: #e8f1fd;
    background: rgba(24, 42, 66, 0.88);
    border: 1px solid rgba(96, 158, 255, 0.20);
}

QTabBar::tab:hover:!selected {
    color: #e8f1fd;
    background: rgba(96, 158, 255, 0.075);
}

QPushButton {
    background: rgba(255, 255, 255, 0.055);
    color: #e8f1fd;
    border-color: rgba(96, 158, 255, 0.16);
}

QPushButton:hover {
    background: rgba(255, 255, 255, 0.10);
    border-color: rgba(96, 158, 255, 0.30);
}

QPushButton:pressed {
    background: rgba(59, 130, 246, 0.14);
}

QPushButton:disabled {
    background: rgba(255, 255, 255, 0.03);
    color: #6f849e;
    border-color: rgba(96, 158, 255, 0.08);
}

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background: rgba(9, 20, 34, 0.66);
    color: #e8f1fd;
    border-color: rgba(130, 170, 225, 0.20);
}
"""
    return qss


# 主题名常量与默认值
THEME_LIGHT = "light"
THEME_DARK = "dark"
DEFAULT_THEME = THEME_LIGHT
