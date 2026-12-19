# -*- coding: utf-8 -*-
"""
camera.py  -  [Raspberry Pi] read BGR frames from a camera

  Pi camera (Picamera2) -> if not available, USB webcam (OpenCV) -> or a video file (--video)
"""

import sys
import time

FRAME_SIZE = (640, 480)


class Camera:
    def __init__(self, kind="auto", index=0, video=None, rotate=0):
        import cv2
        self.cv2 = cv2
        self.picam = None
        self.cap = None
        self.video = video
        self.rotate = rotate
        self.kind = ""
        self.bad_frames = 0
        if video:
            self.cap = cv2.VideoCapture(str(video))
            if not self.cap.isOpened():
                sys.exit(f"Cannot open video file: {video}")
            fps = self.cap.get(cv2.CAP_PROP_FPS)
            self.frame_dt = 1.0 / fps if fps and 1 <= fps <= 120 else 1 / 30
            self.next_t = time.monotonic()
            self.kind = "video"
            return
        if kind in ("auto", "picamera2"):
            try:
                from picamera2 import Picamera2
                self.picam = Picamera2()
                cfg = self.picam.create_preview_configuration(main={"format": "RGB888", "size": FRAME_SIZE})
                self.picam.configure(cfg)
                self.picam.start()
                time.sleep(1.0)
                self.kind = "picamera2"
                return
            except Exception as e:  # noqa: BLE001
                if kind == "picamera2":
                    sys.exit(f"Cannot open Pi camera: {e}")
                print(f"! Cannot open Pi camera ({e}) - trying USB webcam.")
                if "busy" in str(e).lower():
                    print("  -> Another program is using the camera. Close it and run again.")
                self.picam = None
        self.cap = cv2.VideoCapture(index)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_SIZE[0])
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_SIZE[1])
        if not self.cap.isOpened():
            sys.exit("No camera found. Check the Pi camera cable or plug in a USB webcam.")
        self.kind = "opencv"

    def _read(self):
        if self.picam is not None:
            try:
                return self.picam.capture_array()   # RGB888 format comes out in BGR order (same as OpenCV)
            except Exception as e:  # noqa: BLE001
                # USB webcams sometimes send a broken JPEG frame: skip it and keep going
                self.bad_frames += 1
                if self.bad_frames in (1, 10) or self.bad_frames % 100 == 0:
                    print(f"! Skipped a broken camera frame ({type(e).__name__}), total {self.bad_frames}")
                time.sleep(0.02)
                return None
        if self.video:                               # play video files at real speed, loop at the end
            now = time.monotonic()
            if now < self.next_t:
                time.sleep(self.next_t - now)
            self.next_t = max(self.next_t + self.frame_dt, time.monotonic() - 0.5)
        ok, frame = self.cap.read()
        if not ok and self.video:
            self.cap.set(self.cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        return frame if ok else None

    def read(self):
        frame = self._read()
        if frame is not None and self.rotate in (90, 180, 270):
            code = {90: self.cv2.ROTATE_90_CLOCKWISE, 180: self.cv2.ROTATE_180,
                    270: self.cv2.ROTATE_90_COUNTERCLOCKWISE}[self.rotate]
            frame = self.cv2.rotate(frame, code)
        return frame

    def close(self):
        if self.picam is not None:
            self.picam.stop()
        if self.cap is not None:
            self.cap.release()
