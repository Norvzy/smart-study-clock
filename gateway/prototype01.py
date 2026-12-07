import fcntl
from contextlib import ExitStack
from collections import deque
from math import ceil
from os import environ, getpid
from pathlib import Path
from threading import Condition, Event, Thread

from time import monotonic, sleep

import requests
import cv2
from gpiozero import AngularServo, DistanceSensor
from ultralytics import YOLOE

MODEL = "yoloe-26n-seg.pt"
DETECTION_SIZE = 416
FACE_WIDTH = 320
PHONE_LABELS = ["cell phone", "back of a smartphone", "phone in a case"]
FACE_MODEL = Path(__file__).with_name("face_detection_yunet_2023mar.onnx")
SERVO_TRAVEL = 180  # Use 90 if the servo's total physical travel is 90 degrees.
SWING_SECONDS = 0.2
COUNTDOWN_SECONDS = 10
STABLE_SECONDS = 3
GATEWAY_URL = environ.get("GATEWAY_URL", "http://127.0.0.1:5000/data")


class DetectionCountdown:
    def __init__(self):
        self.active = False
        self.changed_at = None
        self.started_at = None

    def update(self, should_count, now):
        if should_count == self.active:
            self.changed_at = None
        elif self.changed_at is None:
            self.changed_at = now
        elif now - self.changed_at >= STABLE_SECONDS:
            self.active = should_count
            self.started_at = self.changed_at + STABLE_SECONDS if should_count else None
            self.changed_at = None

        if self.started_at is None:
            return COUNTDOWN_SECONDS
        return max(0, ceil(COUNTDOWN_SECONDS - (now - self.started_at)))


def move_servo(servo, swing, stop):
    while not stop.is_set():
        if not swing.wait(timeout=0.1):
            continue
        while swing.is_set() and not stop.is_set():
            servo.angle = 90
            if stop.wait(SWING_SECONDS):
                return
            servo.angle = 0
            if stop.wait(SWING_SECONDS):
                return
        servo.detach()


def capture_latest(camera, latest, ready, stop):
    try:
        while not stop.is_set():
            ok, frame = camera.read()
            if not ok:
                break
            with ready:
                latest.append(frame)
                ready.notify()
    finally:
        camera.release()
        with ready:
            latest.append(None)
            ready.notify()


def upload_latest(pending, stop):
    with requests.Session() as session:
        session.headers.update({"X-Sensor-Source": "detection"})
        while not stop.wait(1):
            try:
                payload = pending.pop()
            except IndexError:
                continue
            try:
                response = session.post(GATEWAY_URL, json=payload, timeout=(3, 15))
                response.raise_for_status()
            except requests.RequestException as error:
                print(f"[Gateway] Upload failed: {error}", flush=True)


def open_gpio():
    for attempt in range(6):
        with ExitStack() as pins:
            target = "servo GPIO17"
            try:
                servo = pins.enter_context(AngularServo(
                    17, min_angle=0, max_angle=SERVO_TRAVEL, initial_angle=None
                ))
                target = "ultrasonic GPIO23/24"
                sensor = pins.enter_context(DistanceSensor(
                    trigger=23, echo=24, max_distance=4.0, partial=True
                ))
            except Exception as error:
                if "gpio busy" not in str(error).lower():
                    raise
                if attempt == 5:
                    raise SystemExit(f"{target} is still busy. Check for another running hardware program.") from None
                if attempt == 0:
                    print(f"{target} is busy. Waiting up to 5 seconds for release.", flush=True)
            else:
                return pins.pop_all(), servo, sensor
        sleep(1)


def run_once():
    # Keep the same lock across script names and automatic/manual launches.
    with (Path.home() / ".smart-study-detector.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            owner = lock.read().strip() or "unknown"
            raise SystemExit(f"SmartStudyClock detector already running (PID {owner}).") from None
        lock.seek(0)
        lock.truncate()
        lock.write(str(getpid()))
        lock.flush()
        main()


def main():
    if not FACE_MODEL.is_file():
        raise SystemExit(f"Save the YuNet model beside the script: {FACE_MODEL}")
    face_detector = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (320, 320))
    detector = YOLOE(MODEL)
    detector.set_classes(["person", *PHONE_LABELS])
    phone_timer = DetectionCountdown()
    face_timer = DetectionCountdown()
    swing = Event()
    stop = Event()

    pins, servo, ultrasonic = open_gpio()
    with pins:
        camera = cv2.VideoCapture(0)
        worker = Thread(target=move_servo, args=(servo, swing, stop))
        pending = deque(maxlen=1)
        uploader = Thread(target=upload_latest, args=(pending, stop), daemon=True)
        uploader.start()
        reader = None
        worker.start()
        try:
            if not camera.isOpened():
                raise SystemExit("Could not open the webcam.")
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            latest = deque(maxlen=1)
            ready = Condition()
            reader = Thread(target=capture_latest, args=(camera, latest, ready, stop), daemon=True)
            reader.start()

            while True:
                with ready:
                    ready.wait_for(lambda: bool(latest))
                    frame = latest.pop()
                if frame is None:
                    raise SystemExit("Could not read from the webcam.")

                result = detector.predict(frame, imgsz=DETECTION_SIZE, verbose=False)[0]
                labels = {result.names[i] for i in result.boxes.cls.int().tolist()}
                height, width = frame.shape[:2]
                face_width = min(width, FACE_WIDTH)
                size = (face_width, max(1, round(height * face_width / width)))
                small_frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
                face_detector.setInputSize(size)
                _, detections = face_detector.detect(small_frame)
                face_now = detections is not None and len(detections) > 0
                phone = any(label in labels for label in PHONE_LABELS)
                now = monotonic()
                phone_seconds = phone_timer.update(phone, now)
                face_seconds = face_timer.update(not face_now, now)
                if phone_seconds == 0 or face_seconds == 0:
                    swing.set()
                else:
                    swing.clear()

                distance_m = ultrasonic.distance
                distance_cm = round(distance_m * 100, 1) if distance_m > 0 else None
                person = "person" in labels or face_now
                pending.append({
                    "person": person,
                    "face": face_now,
                    "phone": phone,
                    "phone_seconds": phone_seconds,
                    "face_seconds": face_seconds,
                    "distance_cm": distance_cm,
                })
                print({
                    "Person": person,
                    "Face": face_now,
                    "Phone": phone,
                    "Phone seconds": phone_seconds,
                    "Face seconds": face_seconds,
                    "distance": distance_cm,
                }, flush=True)
        finally:
            stop.set()
            worker.join()
            if reader is None:
                camera.release()
            else:
                reader.join(timeout=1)


if __name__ == "__main__":
    try:
        run_once()
    except KeyboardInterrupt:
        pass
