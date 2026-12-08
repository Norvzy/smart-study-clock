# Smart Study Clock dashboard

This is one HTML file with no framework, package install, or Firebase SDK for the Realtime Database path `sensor_logs`.
It uses Firebase's REST live stream, so a new ESP32 → Pi → Firebase entry is
rendered automatically without refreshing the browser.

## Run it

Install Node.js (with npm) and Python 3. From the `dashboard/` directory:

1. Run `npm run dev`.
2. Open http://localhost:3000.

The database URL is already in `index.html`. No API key is needed for this REST
stream, but the Firebase rules must permit reading `sensor_logs`.

The dashboard accepts Unix timestamps in seconds or milliseconds.

## Expected data

The gateway writes paired records under `sensor_logs`. The outer timestamp is used for ordering, and sensor values are read from `esp`.

```json
{
  "timestamp": 1794988800,
  "esp": { "node_id": "NODE_01", "brightness_percent": 67, "sound_percent": 23, "temperature": 26.4 },
  "detection": { "person": true, "phone": false }
}
```

The dashboard also accepts older flat records such as:

```json
{
  "sensor_logs": {
    "-Oabc123": {
      "node_id": "study-clock-01",
      "light": 812,
      "light_raw": 812,
      "brightness_percent": 67,
      "light_status": "Good for studying",
      "sound": 41,
      "sound_raw": 41,
      "sound_percent": 23,
      "sound_status": "Quiet",
      "temperature": 26.4,
      "timestamp": 1794988800000
    }
  }
}
```

It also accepts `sensor_logs` as an array. The latest sensor record is used
for the live display. Live AI readings expire after 10 seconds.

## Study Sessions

The Gateway starts a study session when it starts on the Raspberry Pi. It
records the end time during its shutdown procedure. It saves a summary under
`sensor_logs` at startup, when a new detection alert is counted, and at
shutdown. The summary stores the session ID, node ID, start and end times,
and separate counts for phone and missing-face alerts. Each continuous alert
counts once when its countdown reaches zero.

The dashboard shows the latest 20 sessions and calculates duration from the
saved start and end times. When the latest session has an end time, the
dashboard hides live readings and keeps the saved statistics visible.

## Database rules: important

Realtime Database rules are enforced independently of the app. Do **not** leave
the entire database in test mode (`.read: true`, `.write: true` at the root): it
lets anyone who knows the URL change or delete your data.

For a short local read-only demonstration, the narrowest simple rule is:

```json
{
  "rules": {
    "sensor_logs": {
      ".read": true,
      ".write": false
    }
  }
}
```

These rules are for a read-only demo with existing data. For a live demo, the
Pi needs write access to `sensor_logs`.

The current dashboard opens an unauthenticated REST stream. If you require
authentication for reads, update the dashboard to sign in and supply a valid
Firebase ID token when opening the stream. Grant the Pi write access through
its own authenticated writer identity or use a trusted backend. Keep service
account credentials and Firebase admin keys out of browser code.
