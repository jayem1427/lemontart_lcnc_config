"""Webcam frames for the CAMERA PROBE tab, grabbed on a worker thread.

Needs OpenCV:  sudo apt install python3-opencv
Without it the tab still loads and says what to install.
"""

import threading
import time

try:
    import cv2
except Exception:               # ImportError, or a broken numpy/cv2 pairing
    cv2 = None


def available():
    return cv2 is not None


class Capture(object):
    """Keeps only the newest frame.  The Qt side polls latest() from a QTimer,
    so nothing here ever touches a widget or blocks the GUI thread."""

    def __init__(self, device=0, size=(1920, 1080)):
        self.device, self.size = device, size
        self._lock = threading.Lock()
        self._frame, self._stamp = None, 0.0
        self._run = False
        self._thread = None
        self.error = ""

    def start(self):
        if cv2 is None:
            self.error = "OpenCV missing: sudo apt install python3-opencv"
            return False
        if self._run:
            return True
        self._run = True
        self._thread = threading.Thread(target=self._loop, name="cam_probe_capture", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._run = False

    def latest(self):
        """(frame as RGB numpy array or None, time it was grabbed)."""
        with self._lock:
            return self._frame, self._stamp

    def _loop(self):
        cap = None
        while self._run:
            if cap is None:
                cap = cv2.VideoCapture(self.device)
                if not cap.isOpened():
                    self.error = "no camera on %r" % (self.device,)
                    cap.release()
                    cap = None
                    time.sleep(2.0)
                    continue
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.size[0])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.size[1])
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                self.error = ""
            ok, bgr = cap.read()
            if not ok:
                self.error = "camera stopped sending frames"
                cap.release()
                cap = None
                time.sleep(1.0)
                continue
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            with self._lock:
                self._frame, self._stamp = rgb, time.monotonic()
        if cap is not None:
            cap.release()
