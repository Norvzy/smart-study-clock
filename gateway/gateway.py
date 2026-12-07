import json
import logging
from argparse import ArgumentParser
from collections import deque
from os import environ
from pathlib import Path
from queue import SimpleQueue
from signal import SIGTERM, signal
from threading import Event, Lock, Thread
from time import monotonic, sleep, time
from uuid import uuid4

import requests
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

app = Flask(__name__)
FIREBASE_URL = "https://smart-study-clock-23-default-rtdb.asia-southeast1.firebasedatabase.app/sensor_logs.json"


<<<<<<< HEAD
=======
SHUTDOWN_FLUSH_SECONDS = 15
>>>>>>> 3bf741d (Track study sessions on Raspberry Pi)
WEBHOOK = environ.get("DISCORD_WEBHOOK_URL", "").strip()
LOW_TEMP_C = 18
HIGH_TEMP_C = 30
firebase_records = SimpleQueue()
discord_readings = SimpleQueue()

messages = SimpleQueue()
alert_lock = Lock()
active_alerts = set()
last_mode = {}


def check_alert(event, device, condition, detail):
    key = (device, event)
    if condition and key not in active_alerts:
        active_alerts.add(key)
        messages.put(detail)
    elif not condition:
        active_alerts.discard(key)


def observe_detection(data):
    if "phone_seconds" in data:
        check_alert("PHONE_DETECTED", "Pi",
                    data["phone_seconds"] == 0, "📱 Phone detected! Get back to your study.")
    if "face_seconds" in data and isinstance(data.get("person"), bool):
        expired = data["face_seconds"] == 0
        check_alert("USER_ABSENT", "Pi",
                    expired and not data["person"], "🪑 Your desk looks empty.")
        check_alert("FACE_OUT_OF_VIEW", "Pi",
                    expired and data["person"], "👀 I can't see your face! Make sure I can see you clearly.")


def observe_mode(node, data):
    if str(data.get("event_type", "")).strip().upper() != "MODE_TOGGLE":
        return
    raw = str(data.get("system_active")).strip().lower()
    if raw not in {"true", "false", "1", "0"}:
        return
    mode = raw in {"true", "1"}
    if last_mode.get(node) == mode:
        return
    last_mode[node] = mode
    messages.put("🟢 Environment sensors enabled." if mode else "⚪ Environment sensors disabled.")


def observe_esp(data):
    node = data["node_id"]
    observe_mode(node, data)

    light = data.get("light_status")
    if isinstance(light, str):
        check_alert("LOW_LIGHT", node,
                    light.upper() in {"DARK", "LOW", "LOW_LIGHT", "DIM"}, "💡 Your desk looks a little dark.")
    sound = data.get("sound_status")
    if isinstance(sound, str):
        check_alert("HIGH_NOISE", node,
                    sound.upper() in {"LOUD", "HIGH", "HIGH_NOISE", "NOISY"}, "🔊 It’s getting loud nearby.")
    temp = data.get("temperature")
    if type(temp) in (float, int):
        check_alert("HIGH_TEMP", node, temp >= HIGH_TEMP_C, f"🌡️ It’s warm at your desk ({temp:g} °C).")
        check_alert("LOW_TEMP", node, temp <= LOW_TEMP_C, f"🧣 It’s chilly at your desk ({temp:g} °C).")


def send_discord(session, message, *, shutting_down=False):
    if not WEBHOOK.startswith("https://discord.com/api/webhooks/"):
        return False

    try:
        while True:
            response = session.post(
                WEBHOOK, params={"wait": "true"},
                json={"content": message, "allowed_mentions": {"parse": []}},
                timeout=(1, 3) if shutting_down else (3, 10), allow_redirects=False,
            )
            status = response.status_code
            if status == 429 and not shutting_down:
                delay = max(0.5, float(response.json()["retry_after"]))
                sleep(delay)
                continue
            if 200 <= status < 300:
                return True
            return False
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return False


def send_messages():
    with requests.Session() as session:
        while True:
            send_discord(session, messages.get())


def identify_source(data, header):
    if header == "detection":
        return "detection"
    if isinstance(data.get("node_id"), str) and data["node_id"]:
        return "esp"
    # Earlier Pi scripts send the countdowns without a source header.
    if {"person", "phone_seconds", "face_seconds"}.issubset(data):
        return "detection"
    return None


class StudySessions:
    """Track a Pi runtime session from the detector reports received by the Gateway."""

    def __init__(self):
        self.active = {}

    def start(self):
        if self.active:
            return
        session = {
            "id": uuid4().hex,
            "node_id": "Pi",
            "started_at": int(time() * 1000),
            "ended_at": None,
            "face_missing": 0,
            "phone_detected": 0,
            "alerts": set(),
        }
        self.active[session["id"]] = session
        self.publish(session)

    def submit(self, source, data):
        if source != "detection":
            return

        for session in self.active.values():
            changed = False
            for name, flag, value, countdown in (
                ("face_missing", "face", False, "face_seconds"),
                ("phone_detected", "phone", True, "phone_seconds"),
            ):
                seconds = data.get(countdown)
                if not isinstance(data.get(flag), bool) or type(seconds) not in (int, float):
                    continue
                if data[flag] is value and seconds == 0:
                    if name not in session["alerts"]:
                        session["alerts"].add(name)
                        session[name] += 1
                        changed = True
                else:
                    session["alerts"].discard(name)
            if changed:
                self.publish(session)

    def close_all(self):
        ended_at = int(time() * 1000)
        for session in self.active.values():
            session["ended_at"] = ended_at
            self.publish(session)
        self.active.clear()

    @staticmethod
    def publish(session):
        # Keep the queued snapshot independent from future counter updates.
        summary = {key: value for key, value in session.items() if key != "alerts"}
        firebase_records.put({"timestamp": int(time() * 1000), "study_session": summary})


class ReadingPairs:
    """Consume ESP messages in arrival order and use the latest unused Pi reading."""

    def __init__(self):
        self.esp = deque()
        self.detection = None
        self.study_sessions = StudySessions()
        self.lock = Lock()
        self.shutdown_saved = None

    def finish_study_sessions(self):
        with self.lock:
            if self.shutdown_saved is None:
                self.study_sessions.close_all()
                self.shutdown_saved = Event()
                firebase_records.put(self.shutdown_saved)
            saved = self.shutdown_saved
        return saved.wait(SHUTDOWN_FLUSH_SECONDS)

    def submit(self, source, data):
        with self.lock:
            if self.shutdown_saved is not None:
                return {"status": "shutting_down"}, 503
            self.study_sessions.submit(source, data)
            reading = (data, int(time()))
            if source == "esp":
                self.esp.append(reading)
            else:
                self.detection = reading

            if not self.esp or self.detection is None:
                missing = "esp" if not self.esp else "detection"
                return {"status": "waiting", "waiting_for": missing}, 200

            esp, esp_time = self.esp[0]
            detection, detection_time = self.detection
            record = {
                "timestamp": int(time()),
                "updated_by": source,
                "esp": esp,
                "esp_received_at": esp_time,
                "detection": detection,
                "detection_received_at": detection_time,
            }
            firebase_records.put(record)
            self.esp.popleft()
            self.detection = None
            return {"status": "queued"}, 200


def firebase_credentials():
    names = ("FIREBASE_API_KEY", "FIREBASE_GATEWAY_EMAIL", "FIREBASE_GATEWAY_PASSWORD")
    path = Path.home() / ".config" / "smartstudyclock" / "firebase.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    values = tuple(environ.get(name, saved.get(name)) for name in names)
    if all(value is None for value in values):
        return None
    if not all(values):
        raise ValueError("Incomplete Firebase settings. Run setup-firebase.sh.")
    return values


def firebase_sign_in(session, credentials):
    api_key, email, password = credentials
    reply = session.post(
        "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword",
        params={"key": api_key},
        json={"email": email, "password": password, "returnSecureToken": True},
        timeout=10,
    )
    reply.raise_for_status()
    data = reply.json()
    return data["idToken"], monotonic() + max(0, int(data["expiresIn"]) - 60)


def sign_in_error(response):
    prefix = f"sign-in HTTP {response.status_code}"
    try:
        error = response.json()["error"]
        codes = [item.get("reason") for item in error.get("details", []) if isinstance(item, dict)]
        message = str(error.get("message", "")).split(" : ", 1)[0]
        codes.append(message)
        if message.startswith("API key not valid"):
            codes.append("API_KEY_INVALID")
    except (ValueError, TypeError, KeyError, AttributeError):
        return prefix
    for code in codes:
        if code in ("INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "INVALID_EMAIL",
                    "EMAIL_NOT_FOUND", "USER_DISABLED", "API_KEY_INVALID",
                    "OPERATION_NOT_ALLOWED", "PASSWORD_LOGIN_DISABLED",
                    "CONFIGURATION_NOT_FOUND", "TOO_MANY_ATTEMPTS_TRY_LATER",
                    "API_KEY_SERVICE_BLOCKED", "API_KEY_HTTP_REFERRER_BLOCKED"):
            return f"{prefix}: {code}"
    return prefix


def log_safe_fields(value):
    if isinstance(value, list):
        return [log_safe_fields(item) for item in value]
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            name = key.lower().replace("_", "").replace("-", "")
            private = any(word in name for word in ("password", "apikey", "token", "secret", "webhook", "auth"))
            safe[key] = "[redacted]" if private else log_safe_fields(item)
        return safe
    return value


def without_null_fields(value):
    if isinstance(value, dict):
        return {key: without_null_fields(item) for key, item in value.items() if item is not None}
    return value


def upload_firebase():
    token = None
    expires = 0
    with requests.Session() as session:
        while True:
            record = firebase_records.get()
            if isinstance(record, Event):
                record.set()
                continue
            # A stable key makes retries of this pair safe after a network timeout.
            if "study_session" in record:
                key = "session-" + record["study_session"]["id"]
            else:
                key = f"{record['timestamp']}-{uuid4().hex}"
            url = f"{FIREBASE_URL.removesuffix('.json')}/{key}.json"
            delay = 1
            while True:
                try:
                    try:
                        credentials = firebase_credentials()
                    except (OSError, ValueError, AttributeError):
                        print("[Firebase] Cannot read credentials. Retrying in 10s.", flush=True)
                        sleep(10)
                        continue
                    if credentials and (not token or monotonic() >= expires):
                        token, expires = firebase_sign_in(session, credentials)
                    response = session.put(
                        url, params={"auth": token} if token else None, json=record, timeout=10, allow_redirects=False
                    )
                    reason = f"HTTP {response.status_code}"
                    if response.status_code == 401:
                        token = None
                    if response.status_code == 200:
                        saved = response.json()
                        if without_null_fields(saved) == without_null_fields(record):
                            payload = json.dumps(log_safe_fields(saved), ensure_ascii=False)
                            print(f"[Firebase] Uploaded /sensor_logs/{key}: {payload}", flush=True)
                            break
                        reason = "write confirmation missing from response"
                except requests.HTTPError as error:
                    reason = sign_in_error(error.response)
                except (requests.RequestException, ValueError, KeyError) as error:
                    reason = type(error).__name__
                print(f"[Firebase] Upload failed ({reason}). Retrying in {delay}s.", flush=True)
                sleep(delay)
                delay = min(60, delay * 2)


def process_discord_readings():
    while True:
        source, data = discord_readings.get()
        with alert_lock:
            if source == "esp":
                observe_esp(data)
            else:
                observe_detection(data)


pairs = ReadingPairs()


@app.post("/internal/finish-study-sessions")
def finish_study_sessions():
    if request.remote_addr != "127.0.0.1":
        return jsonify(status="forbidden"), 403
    if request.get_json(silent=True) != {"action": "shutdown"}:
        return jsonify(status="invalid_request"), 400
    saved = pairs.finish_study_sessions()
    return jsonify(status="saved" if saved else "pending"), 200 if saved else 503


def stop_gateway(_signum, _frame):
    raise KeyboardInterrupt


@app.route("/data", methods=["POST"])
def receive_data():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="Expected a JSON object"), 400

    source = identify_source(data, request.headers.get("X-Sensor-Source"))
    if source is None:
        return jsonify(status="error", message="Unrecognized sensor source"), 400

    if WEBHOOK:
        discord_readings.put((source, data))
    result, status = pairs.submit(source, data)
    print(f"{source} ready", flush=True)
    return jsonify(result), status


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--test-discord", action="store_true",
                        help="Send one test message and exit.")
    parser.add_argument("--button-off", action="store_true",
                        help="Save active study sessions, send the button OFF notification, and exit.")
    parser.add_argument("--test-firebase", action="store_true",
                        help="Check Firebase sign-in and exit without writing sensor data.")
    args = parser.parse_args()
    if args.test_firebase:
        try:
            credentials = firebase_credentials()
            if not credentials:
                raise SystemExit("[Firebase] Missing credentials. Run setup-firebase.sh.")
            with requests.Session() as session:
                firebase_sign_in(session, credentials)
        except requests.HTTPError as error:
            raise SystemExit("[Firebase] " + sign_in_error(error.response)) from None
        except (requests.RequestException, OSError, ValueError, KeyError, AttributeError) as error:
            raise SystemExit(f"[Firebase] Sign-in check failed ({type(error).__name__}).") from None
        print("[Firebase] Sign-in successful.", flush=True)
        raise SystemExit(0)
    if args.button_off:
        try:
            response = requests.post(
                "http://127.0.0.1:5000/internal/finish-study-sessions",
                json={"action": "shutdown"},
                timeout=SHUTDOWN_FLUSH_SECONDS + 2,
            )
            response.raise_for_status()
        except requests.RequestException:
            raise SystemExit("Could not confirm that the Gateway saved study sessions.")
        with requests.Session() as session:
            send_discord(session, "🌙 **Shutdown** · Your clock is off.",
                         shutting_down=True)
        raise SystemExit(0)
    if args.test_discord:
        with requests.Session() as session:
            sent = send_discord(session, "🔔 Test message received!")
        raise SystemExit(0 if sent else 1)

    logging.getLogger("werkzeug").disabled = True
    with make_server("0.0.0.0", 5000, app, threaded=True) as server:
        Thread(target=upload_firebase, daemon=True).start()
        if WEBHOOK:
            messages.put("👋 **Startup** · Your clock is ready.")
            Thread(target=send_messages, daemon=True).start()
            Thread(target=process_discord_readings, daemon=True).start()
        signal(SIGTERM, stop_gateway)
        try:
            pairs.study_sessions.start()
            server.serve_forever()
        except KeyboardInterrupt:
            if not pairs.finish_study_sessions():
                raise SystemExit("Timed out waiting for Firebase to save study sessions.")
