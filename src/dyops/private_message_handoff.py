"""Thread-safe, in-memory operator view of an existing browser challenge."""
import queue
import threading


class VerificationViewSession:
    def __init__(self):
        self.actions = queue.Queue()
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.ready = threading.Event()
        self._lock = threading.Lock()
        self._frame = None
        self._revision = 0

    def publish(self, png, width, height, geometry):
        with self._lock:
            self._revision += 1
            self._frame = (self._revision, png, width, height, geometry)

    def snapshot(self):
        with self._lock:
            return self._frame

    def input(self, kind, x=0, y=0, geometry=None, text=""):
        if not self.finished.is_set() and not self.cancelled.is_set():
            self.actions.put((kind, x, y, geometry, text))

    def close(self):
        self.finished.set()
        with self._lock:
            self._frame = None
