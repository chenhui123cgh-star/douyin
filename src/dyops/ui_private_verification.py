"""Human input is forwarded to the original headless page, not a copied session."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QScrollArea, QVBoxLayout


class VerificationCanvas(QLabel):
    def __init__(self, session):
        super().__init__("正在加载原会话的验证码画面…")
        self.session = session
        self.geometry_key = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def forward(self, kind, event):
        if self.geometry_key is None:
            return
        position = event.position()
        self.session.input(kind, position.x() / max(1, self.width()),
                           position.y() / max(1, self.height()), self.geometry_key)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self.forward("down", event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.forward("move", event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.forward("up", event)

    def keyPressEvent(self, event):
        keys = {Qt.Key.Key_Backspace: "Backspace", Qt.Key.Key_Delete: "Delete",
                Qt.Key.Key_Tab: "Tab", Qt.Key.Key_Return: "Enter", Qt.Key.Key_Enter: "Enter",
                Qt.Key.Key_Left: "ArrowLeft", Qt.Key.Key_Right: "ArrowRight"}
        if event.key() in keys:
            self.session.input("key", text=keys[event.key()])
        elif event.text() and event.text().isprintable():
            self.session.input("text", text=event.text())


class PrivateVerificationDialog(QDialog):
    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self._revision = 0
        self.setWindowTitle("原会话人工验证 · Edge 无头画面")
        layout = QVBoxLayout(self)
        note = QLabel("请直接在下方点击或拖动完成验证。画面来自原 Edge 会话，不会另开浏览器或复制验证链接。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.canvas = VerificationCanvas(session)
        scroll = QScrollArea()
        scroll.setWidget(self.canvas)
        layout.addWidget(scroll)
        stop = QPushButton("取消验证并停止当前任务")
        stop.clicked.connect(self.reject)
        layout.addWidget(stop)
        self.resize(500, 550)
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.refresh_frame)
        self.timer.start()

    def refresh_frame(self):
        if self.session.finished.is_set():
            self.timer.stop()
            self.accept()
            return
        frame = self.session.snapshot()
        if frame is None or frame[0] == self._revision:
            return
        revision, png, width, height, geometry = frame
        pixmap = QPixmap()
        if not pixmap.loadFromData(png):
            return
        self._revision = revision
        self.canvas.geometry_key = geometry
        self.canvas.setPixmap(pixmap)
        self.canvas.setFixedSize(width, height)

    def reject(self):
        self.session.cancelled.set()
        self.timer.stop()
        super().reject()

    def closeEvent(self, event):
        if not self.session.finished.is_set():
            self.session.cancelled.set()
        self.timer.stop()
        super().closeEvent(event)
