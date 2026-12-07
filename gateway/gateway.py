import logging
from os import environ
from argparse import ArgumentParser
from collections import deque
from queue import SimpleQueue
from threading import Lock, Thread
from time import monotonic, sleep, time
from uuid import uuid4

import requests
from flask import Flask, jsonify, request
from werkzeug.serving import run_simple

app = Flask(__name__)
FIREBASE_URL = "https://smart-study-clock-23-default-rtdb.asia-southeast1.firebasedatabase.app/sensor_logs.json"


WEBHOOK = environ.get("DISCORD_WEBHOOK_URL", "")
LOW_TEMP_C = 18
HIGH_TEMP_C = 30
NODE_TIMEOUT_SECONDS = 60
firebase_records = SimpleQueue()
discord_readings = SimpleQueue()

messages = SimpleQueue()
alert_lock = Lock()
active_alerts = set()
last_seen = {}
last_mode = {}


def notify(category, event, device, detail):
    messages.put(f"**{category}** · {event} ({device}) — {detail}")


def check_alert(category, event, device, condition, detail):
    key = (device, event)
    if condition and key not in active_alerts:
        active_alerts.add(key)
        notify(category, event, device, detail)
    elif not condition:
        active_alerts.discard(key)


def observe_detection(data):
    if "phone_seconds" in data:
        check_alert("User Behavior", "PHONE_DETECTED", "Pi",
                    data["phone_seconds"] == 0, "Phone countdown reached zero.")
    if "face_seconds" in data and isinstance(data.get("person"), bool):
        expired = data["face_seconds"] == 0
        check_alert("User Behavior", "USER_ABSENT", "Pi",
                    expired and not data["person"], "No person detected; face timer expired.")
        check_alert("User Behavior", "SLEEP_DETECTED", "Pi",
                    expired and data["person"], "Possible sleep: person present, face timer expired.")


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
    print(f"[Discord] ESP toggle {node} seq={data.get('seq', '?')} active={mode}", flush=True)
    notify("System Status", "MODE_TOGGLE", node, f"System active: {mode}")


def observe_esp(data):
    node = data["node_id"]
    if (node, "NODE_OFFLINE") in active_alerts:
        active_alerts.remove((node, "NODE_OFFLINE"))
        notify("System Status", "NODE_RECOVERED", node, "Telemetry resumed.")
    last_seen[node] = monotonic()

    observe_mode(node, data)

    light = data.get("light_status")
    if isinstance(light, str):
        check_alert("Optimal Environment", "LOW_LIGHT", node,
                    light.upper() in {"DARK", "LOW", "LOW_LIGHT", "DIM"}, f"Light: {light}")
    sound = data.get("sound_status")
    if isinstance(sound, str):
        check_alert("Optimal Environment", "HIGH_NOISE", node,
                    sound.upper() in {"LOUD", "HIGH", "HIGH_NOISE", "NOISY"}, f"Sound: {sound}")
    temp = data.get("temperature")
    if type(temp) in (float, int):
        check_alert("Optimal Environment", "HIGH_TEMP", node, temp >= HIGH_TEMP_C, f"{temp} °C")
        check_alert("Optimal Environment", "LOW_TEMP", node, temp <= LOW_TEMP_C, f"{temp} °C")


def check_offline(now):
    with alert_lock:
        for node, seen in last_seen.items():
            if now - seen >= NODE_TIMEOUT_SECONDS:
                check_alert("System Status", "NODE_OFFLINE", node, True,
                            f"No telemetry for {NODE_TIMEOUT_SECONDS} seconds.")


def monitor_nodes():
    while True:
        sleep(1)
        check_offline(monotonic())


def send_discord(session, message):
    if not WEBHOOK.startswith("https://discord.com/api/webhooks/"):
        print("[Discord] Set DISCORD_WEBHOOK_URL to the full Discord webhook URL.", flush=True)
        return False

    try:
        while True:
            response = session.post(
                WEBHOOK, params={"wait": "true"},
                json={"content": message, "allowed_mentions": {"parse": []}},
                timeout=(3, 10), allow_redirects=False,
            )
            status = response.status_code
            if status == 429:
                delay = max(0.5, float(response.json()["retry_after"]))
                print(f"[Discord] Rate limited. Retrying in {delay:g}s.", flush=True)
                sleep(delay)
                continue
            if 200 <= status < 300:
                print(f"[Discord] Sent: {message}", flush=True)
                return True
            hints = {
                401: "Check the webhook token.",
                403: "Check webhook and channel permissions.",
                404: "Copy the current webhook URL from Discord.",
            }
            print(f"[Discord] HTTP {status}. {hints.get(status, 'Discord rejected the request.')}", flush=True)
            return False
    except (requests.RequestException, ValueError, TypeError, KeyError) as error:
        # Exception text can contain the webhook token. Log only its type.
        print(f"[Discord] Delivery unconfirmed ({type(error).__name__}).", flush=True)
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


class ReadingPairs:
    """Consume ESP messages in arrival order and use the latest unused Pi reading."""

    def __init__(self):
        self.esp = deque()
        self.detection = None
        self.lock = Lock()

    def submit(self, source, data):
        with self.lock:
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


FIREBASE_AUTH_ENV = (
    "FIREBASE_API_KEY",
    "FIREBASE_GATEWAY_EMAIL",
    "FIREBASE_GATEWAY_PASSWORD",
)


def sign_in_firebase(session):
    response = session.post(
        "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword",
        params={"key": environ["FIREBASE_API_KEY"]},
        json={
            "email": environ["FIREBASE_GATEWAY_EMAIL"],
            "password": environ["FIREBASE_GATEWAY_PASSWORD"],
            "returnSecureToken": True,
        },
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    try:
        payload = response.json()
        token = payload["idToken"]
        renew_at = monotonic() + max(0, int(payload["expiresIn"]) - 60)
    except (KeyError, TypeError, ValueError):
        raise requests.RequestException("Invalid Firebase sign-in response") from None
    if not isinstance(token, str) or not token:
        raise requests.RequestException("Missing Firebase ID token")
    return token, renew_at


def upload_firebase():
    with requests.Session() as session:
        id_token = None
        renew_at = 0.0
        while True:
            record = firebase_records.get()
            # A stable key makes retries of this pair safe after a network timeout.
            key = f"{record['timestamp']}-{uuid4().hex}"
            url = f"{FIREBASE_URL.removesuffix('.json')}/{key}.json"
            delay = 1
            while True:
                try:
                    if id_token is None or monotonic() >= renew_at:
                        id_token, renew_at = sign_in_firebase(session)
                    response = session.put(
                        url,
                        params={"auth": id_token},
                        json=record,
                        timeout=10,
                        allow_redirects=False,
                    )
                    if 200 <= response.status_code < 300:
                        break
                    if response.status_code == 401:
                        id_token = None
                    logging.warning("Firebase write failed with HTTP %d", response.status_code)
                except requests.RequestException as error:
                    # Exception URLs can contain credentials.
                    status = error.response.status_code if error.response is not None else "unavailable"
                    logging.warning("Firebase request failed with status %s", status)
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
    return jsonify(result), status


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--test-discord", action="store_true",
                        help="Send one test message and exit.")
    args = parser.parse_args()
    if args.test_discord:
        with requests.Session() as session:
            sent = send_discord(session, "SmartStudyClock gateway test.")
        raise SystemExit(0 if sent else 1)

    missing = [name for name in FIREBASE_AUTH_ENV if not environ.get(name)]
    if missing:
        parser.error("Set Firebase environment variables " + ", ".join(missing))

    Thread(target=upload_firebase, daemon=True).start()
    if WEBHOOK:
        Thread(target=process_discord_readings, daemon=True).start()
        print("[Discord] Alerts enabled.", flush=True)
        Thread(target=send_messages, daemon=True).start()
        Thread(target=monitor_nodes, daemon=True).start()
    else:
        print("[Discord] Set DISCORD_WEBHOOK_URL to enable alerts.", flush=True)
    logging.getLogger("werkzeug").disabled = True
    run_simple("0.0.0.0", 5000, app, threaded=True)
