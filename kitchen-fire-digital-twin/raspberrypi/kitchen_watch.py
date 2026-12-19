#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kitchen_watch.py  -  [Raspberry Pi] AIoT device: detect people and cookware in the kitchen camera, send to Mobius

  - MediaPipe Object Detector (EfficientDet-Lite0, 80 COCO classes) detects 'person' and cookware
    (oven, bowl, cup, ...) in every frame
  - Debounced state (person missing for 3 s in a row = "away") is sent to Mobius 'status' through nCube
  - Server alert level (alert) and admin commands (command) arrive as nCube subscription notifications
    and are shown on screen
  - Camera view is shown (1) in a window on the Pi monitor and (2) in a browser: http://<PI_IP>:8080

Run (start nCube first: node thyme.js)
  python kitchen_watch.py                      # default: camera + monitor window + browser view + Mobius
  python kitchen_watch.py --no-ncube           # screen and detection only, no Mobius
  python kitchen_watch.py --video kitchen.mp4  # use a video file instead of the camera
  python kitchen_watch.py --no-window          # no monitor window (e.g. over SSH) - use the browser view
  Press q in the window to quit

Setup
  pip install mediapipe opencv-python numpy
"""

import argparse
import json
import os
import queue
import shutil
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

from camera import Camera

BASE = Path(__file__).resolve().parent
MODEL_PATH = BASE / "models" / "efficientdet_lite0.tflite"
MODEL_URLS = [
    "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float32/latest/efficientdet_lite0.tflite",
    "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/int8/latest/efficientdet_lite0.tflite",
]

# ---------------------------------------------------------------- settings
NCUBE_HOST, NCUBE_PORT = "127.0.0.1", 3105     # ae.tasport in conf.js
STATUS_CNT, COMMAND_CNT, ALERT_CNT = "status", "command", "alert"

CAMERA = "auto"          # "auto" / "picamera2" / "opencv"
CAMERA_INDEX = 0
ROTATE = 0               # set 90 / 180 / 270 if the camera is mounted rotated
MAX_FPS = 10             # detections per second
SCORE_THRESHOLD = 0.35   # minimum detection score
PERSON_LABELS = {"person"}
COOKING_LABELS = {"oven", "bowl", "cup", "bottle", "wine glass", "microwave", "spoon", "knife", "fork", "sink"}

PERSON_ON_SEC = 1.0      # person seen this long in a row -> present
PERSON_OFF_SEC = 3.0     # person missing this long in a row -> away
COOK_ON_SEC = 1.0        # cookware seen this long -> cookware present
COOK_OFF_SEC = 5.0       # cookware missing this long -> no cookware
HEARTBEAT_SEC = 2.0      # send to Mobius at least this often
STREAM_PORT = 8080       # browser view port

LEVEL_NAMES = {0: "SAFE", 1: "CAUTION", 2: "WARNING", 3: "FIRE", 4: "HOUSE BURNED"}
LEVEL_COLORS = {0: (80, 200, 80), 1: (0, 220, 255), 2: (0, 140, 255), 3: (0, 0, 255), 4: (0, 0, 160)}


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- model
def ensure_model():
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 1_000_000:
        return True
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    for url in MODEL_URLS:
        print(f"- Downloading object detection model: {url}")
        tmp = MODEL_PATH.with_suffix(".part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
            if tmp.stat().st_size > 1_000_000:
                tmp.replace(MODEL_PATH)
                return True
        except Exception as e:  # noqa: BLE001
            print(f"  ! Failed: {e}")
        if tmp.exists():
            tmp.unlink()
    print(f"Could not download the model. Download it from the URL above on another computer and put it at {MODEL_PATH}")
    return False


class Detector:
    """MediaPipe Object Detector -> [(label, score, (x1, y1, x2, y2)), ...]"""

    def __init__(self):
        import mediapipe as mp
        from mediapipe.tasks import python as mpt
        from mediapipe.tasks.python import vision
        self.mp = mp
        self.det = vision.ObjectDetector.create_from_options(vision.ObjectDetectorOptions(
            base_options=mpt.BaseOptions(model_asset_path=str(MODEL_PATH)),
            running_mode=vision.RunningMode.VIDEO, max_results=15, score_threshold=SCORE_THRESHOLD))
        self.last_ts = -1

    def detect(self, bgr, ts_ms):
        ts_ms = int(ts_ms)
        if ts_ms <= self.last_ts:
            ts_ms = self.last_ts + 1
        self.last_ts = ts_ms
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        res = self.det.detect_for_video(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb), ts_ms)
        out = []
        for d in res.detections:
            c = d.categories[0]
            b = d.bounding_box
            out.append((c.category_name, float(c.score),
                        (b.origin_x, b.origin_y, b.origin_x + b.width, b.origin_y + b.height)))
        return out

    def close(self):
        self.det.close()


# ---------------------------------------------------------------- debounce
class Debounce:
    """State changes only after the raw value stays the same for on_sec (turning on) / off_sec (turning off)."""

    def __init__(self, on_sec, off_sec):
        self.on_sec, self.off_sec = on_sec, off_sec
        self.state = False
        self.since = None

    def update(self, raw, t):
        if raw == self.state:
            self.since = None
            return self.state
        if self.since is None:
            self.since = t
        if t - self.since >= (self.on_sec if raw else self.off_sec):
            self.state = raw
            self.since = None
        return self.state


# ---------------------------------------------------------------- nCube (TAS socket)
class NCubeLink:
    """nCube-Thyme TAS socket. Message: {"ctname": container, "con": content}<EOF>
    Send 'hello' for each container first, so nCube forwards that container's notifications here."""

    def __init__(self, host=NCUBE_HOST, port=NCUBE_PORT):
        self.host, self.port = host, port
        self.sock = None
        self.lock = threading.Lock()
        self.inbox = queue.Queue()
        self.connected = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _connect(self):
        while True:
            try:
                s = socket.create_connection((self.host, self.port), timeout=5)
                s.settimeout(None)
                self.sock = s
                for ct in (STATUS_CNT, COMMAND_CNT, ALERT_CNT):
                    self._raw({"ctname": ct, "con": "hello"})
                self.connected = True
                print(f"nCube connected ({self.host}:{self.port})")
                return
            except OSError as e:
                self.connected = False
                print(f"Cannot connect to nCube ({e}). Is node thyme.js running? Retrying in 3 s")
                time.sleep(3)

    def _raw(self, obj):
        data = (json.dumps(obj, ensure_ascii=True) + "<EOF>").encode("ascii")
        with self.lock:
            self.sock.sendall(data)

    def send(self, ctname, con_obj):
        if not self.connected:
            return False
        try:
            self._raw({"ctname": ctname, "con": json.dumps(con_obj, ensure_ascii=False)})
            return True
        except OSError:
            self.connected = False
            return False

    def _loop(self):
        self._connect()
        buf = b""
        while True:
            try:
                chunk = self.sock.recv(4096)
            except OSError:
                chunk = b""
            if not chunk:
                self.connected = False
                time.sleep(1)
                self._connect()
                buf = b""
                continue
            buf += chunk
            while b"<EOF>" in buf:
                line, buf = buf.split(b"<EOF>", 1)
                try:
                    msg = json.loads(line.decode("utf-8"))
                except ValueError:
                    continue
                ct, con = msg.get("ctname"), msg.get("con")
                if ct not in (COMMAND_CNT, ALERT_CNT) or con in (None, "hello"):
                    continue
                if isinstance(con, str):
                    try:
                        con = json.loads(con)
                    except ValueError:
                        pass
                self.inbox.put((ct, con))


# ---------------------------------------------------------------- browser view (MJPEG)
class Stream:
    def __init__(self, port):
        self.jpeg = None
        self.cond = threading.Condition()
        stream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path in ("/", "/index.html"):
                    body = ("<html><head><meta charset='utf-8'><title>Kitchen Watch</title></head>"
                            "<body style='margin:0;background:#111;display:flex;justify-content:center'>"
                            "<img src='/stream' style='max-width:100%;height:auto'></body></html>").encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/frame.jpg":
                    with stream.cond:
                        data = stream.jpeg
                    if data is None:
                        self.send_error(503)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                elif self.path == "/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.end_headers()
                    try:
                        while True:
                            with stream.cond:
                                stream.cond.wait(timeout=2)
                                data = stream.jpeg
                            if data is None:
                                continue
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                             + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                    except (BrokenPipeError, ConnectionResetError):
                        return
                else:
                    self.send_error(404)

        self.server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def update(self, bgr):
        ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            with self.cond:
                self.jpeg = buf.tobytes()
                self.cond.notify_all()


def my_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


# ---------------------------------------------------------------- drawing
def draw(frame, dets, info):
    out = frame.copy()
    for label, score, (x1, y1, x2, y2) in dets:
        if label in PERSON_LABELS:
            color = (80, 220, 80)
        elif label in COOKING_LABELS:
            color = (0, 165, 255)
        else:
            color = (160, 160, 160)
        cv2.rectangle(out, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)
        cv2.putText(out, f"{label} {score:.2f}", (int(x1) + 3, max(15, int(y1) - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2, cv2.LINE_AA)
    level = info["level"]
    lines = [
        (f"PERSON  : {'YES' if info['person'] else 'NO'}", (80, 220, 80) if info["person"] else (0, 0, 255)),
        (f"COOKING : {'YES' if info['cooking'] else 'NO'}  {info['cook_labels']}", (0, 165, 255)),
        (f"AWAY    : {info['away']:.1f} s" if info["away"] > 0 else "AWAY    : -", (255, 255, 255)),
        (f"SERVER  : LV{level} {LEVEL_NAMES.get(level, '')}", LEVEL_COLORS.get(level, (255, 255, 255))),
        (f"MOBIUS  : {info['link']}", (200, 200, 200)),
        (f"LAST CMD: {info['last_cmd']}", (200, 200, 200)),
        (f"FPS {info['fps']:.1f}", (160, 160, 160)),
    ]
    panel_h = 22 * len(lines) + 12
    overlay = out.copy()
    cv2.rectangle(overlay, (0, 0), (330, panel_h), (0, 0, 0), -1)
    out = cv2.addWeighted(overlay, 0.55, out, 0.45, 0)
    for i, (t, c) in enumerate(lines):
        cv2.putText(out, t, (10, 24 + 22 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.55, c, 1, cv2.LINE_AA)
    if level >= 2 and int(time.time() * 2) % 2 == 0:
        cv2.rectangle(out, (0, 0), (out.shape[1] - 1, out.shape[0] - 1), LEVEL_COLORS[level], 10)
    if info.get("banner") and time.time() < info.get("banner_until", 0):
        h, w = out.shape[:2]
        cv2.rectangle(out, (0, h - 50), (w, h), (0, 0, 0), -1)
        cv2.putText(out, info["banner"], (12, h - 17), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2, cv2.LINE_AA)
    return out


def can_show_window():
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Kitchen unattended-cooking AIoT device")
    ap.add_argument("--video", help="video file instead of the camera")
    ap.add_argument("--no-ncube", action="store_true", help="screen only, do not send to Mobius")
    ap.add_argument("--no-window", action="store_true", help="do not open a monitor window")
    ap.add_argument("--port", type=int, default=STREAM_PORT, help="browser view port (0 = off)")
    ap.add_argument("--seconds", type=float, default=0, help="quit after this many seconds (for testing)")
    args = ap.parse_args()

    if not ensure_model():
        sys.exit(1)
    cam = Camera(CAMERA, CAMERA_INDEX, video=args.video, rotate=ROTATE)
    det = Detector()
    link = None if args.no_ncube else NCubeLink()
    stream = Stream(args.port) if args.port else None
    window = (not args.no_window) and can_show_window()
    if stream:
        print(f"Browser view: http://{my_ip()}:{args.port}  (open on a computer on the same Wi-Fi)")
    if not window:
        print("Running without a monitor window. (Run from a terminal on the Pi desktop, or use DISPLAY=:0, to get a window)")

    person_db = Debounce(PERSON_ON_SEC, PERSON_OFF_SEC)
    cook_db = Debounce(COOK_ON_SEC, COOK_OFF_SEC)
    info = {"person": False, "cooking": False, "cook_labels": "", "away": 0.0, "level": 0,
            "link": "off" if link is None else "connecting", "last_cmd": "-", "fps": 0.0,
            "banner": "", "banner_until": 0}
    server_stove = None               # stove state reported by the server (inside alert)
    away_since = None
    last_sent, last_sent_state = 0.0, None
    seq = 0
    t0 = time.monotonic()
    frames, fps_t = 0, time.monotonic()
    next_t = 0.0
    print(f"Camera: {cam.kind}. Watching started. (q in the window or Ctrl+C to quit)")
    try:
        while True:
            if args.seconds and time.monotonic() - t0 > args.seconds:
                break
            frame = cam.read()
            if frame is None:
                time.sleep(0.05)
                continue
            now = time.monotonic()
            if now < next_t:
                if window and (cv2.waitKey(1) & 0xFF) == ord("q"):
                    break
                continue
            next_t = now + 1.0 / MAX_FPS
            dets = det.detect(frame, (now - t0) * 1000)
            person_raw = any(l in PERSON_LABELS for l, _, _ in dets)
            cook_found = sorted({l for l, _, _ in dets if l in COOKING_LABELS})
            person = person_db.update(person_raw, now)
            cooking = cook_db.update(bool(cook_found), now)
            info.update(person=person, cooking=cooking, cook_labels=",".join(cook_found)[:28])

            # messages from the server (alert level, admin command)
            if link is not None:
                info["link"] = "connected" if link.connected else "offline"
                while not link.inbox.empty():
                    ct, con = link.inbox.get()
                    if ct == ALERT_CNT and isinstance(con, dict):
                        info["level"] = int(con.get("level", 0))
                        server_stove = con.get("stove", server_stove)
                    elif ct == COMMAND_CNT:
                        cmd = con.get("cmd") if isinstance(con, dict) else str(con)
                        info["last_cmd"] = str(cmd)[:24]
                        info["banner"] = f"ADMIN COMMAND: {cmd}"
                        info["banner_until"] = time.time() + 5

            # away time for the screen only (the server makes the decision)
            watching = cooking if server_stove is None else bool(server_stove)
            if watching and not person:
                away_since = away_since or now
                info["away"] = now - away_since
            else:
                away_since = None
                info["away"] = 0.0

            # send to Mobius when the state changes and periodically
            state = (person, cooking)
            if link is not None and (state != last_sent_state or now - last_sent >= HEARTBEAT_SEC):
                seq += 1
                counts = {}
                for l, _, _ in dets:
                    counts[l] = counts.get(l, 0) + 1
                link.send(STATUS_CNT, {"seq": seq, "person": person, "cooking_obj": cooking,
                                       "person_count": counts.get("person", 0), "labels": counts,
                                       "fps": round(info["fps"], 1), "time": now_iso()})
                last_sent, last_sent_state = now, state

            frames += 1
            if now - fps_t >= 1.0:
                info["fps"] = frames / (now - fps_t)
                frames, fps_t = 0, now

            view = draw(frame, dets, info)
            if stream:
                stream.update(view)
            if window:
                try:
                    cv2.imshow("Kitchen Watch (q: quit)", view)
                    if (cv2.waitKey(1) & 0xFF) == ord("q"):
                        break
                except cv2.error as e:
                    print(f"! Cannot open a monitor window ({e}). Using the browser view only.")
                    window = False
    except KeyboardInterrupt:
        pass
    finally:
        print("Stopped.")
        det.close()
        cam.close()
        if window:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
