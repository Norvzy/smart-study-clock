# Smart Study Clock dashboard

This is one HTML file with no framework, package install, or Firebase SDK for the Realtime Database path `sensor_logs`.
It uses Firebase's REST live stream, so a new ESP32 → Pi → Firebase entry is
rendered automatically without refreshing the browser.

## Run it

1. Run `npm run dev` from this folder.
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

It also accepts `sensor_logs` as an array. The record with the latest numeric
`timestamp` is displayed.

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

This intentionally blocks the Pi from writing, so only use it after confirming
your writer does not need access or while testing a copied database. For a real
deployment, use Firebase Authentication: require `auth != null` for dashboard
reads and give the Pi a properly authenticated writer identity (or send Pi data
through a trusted server/Cloud Function). Do not put service-account credentials
or Firebase admin keys in `.env.local` or browser code.
