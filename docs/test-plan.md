# Smart Study Clock — Test Plan

Record the test date, tested commit hash, hardware setup, and raw logs for each run, then summarize the outcomes in `test-results.md`.

| ID | Test Procedure | Expected Result / Verification |
| --- | --- | --- |
| T01 | Start the Gateway, ESP32 node, AI detection script, and Web Dashboard in sequence and wait for updates from both sources. | Firebase stores a unified record containing both `esp` and `detection` objects, and the Dashboard displays the latest values. |
| T02 | Disconnect the temperature sensor, wait for a new telemetry record, then reconnect it. | Unreadable temperature displays as `None` on the Dashboard and automatically recovers once reconnected. |
| T03 | Temporarily disconnect Wi-Fi on the ESP32 node, then restore the connection. | Record recovery time and verify `seq` continuity before, during, and after reconnection (including `Buffered` queue flushing). |
| T04 | Simulate a temporary connection outage between the Raspberry Pi 5 and Firebase, then restore connectivity. | Record the outage start time and the exact timestamp when queued/new data resumes uploading to Firebase. |
| T05 | Test holding and not holding a phone under the demo lighting environment. | Record AI detection accuracy, Dashboard `Alert countdown` behavior, and physical bell/solenoid trigger conditions. |
| T06 | Trigger a configured alert condition intended for Discord notifications. | Record the triggered event and the timestamp when the alert message appears in the test Discord channel. |
| T07 | Press the mode toggle button (`GPIO 27`) and simulate stopping data transmission from the Pi 5 / ESP32. | Mode switches cleanly without button bounce, and the Dashboard transitions to `OFFLINE` without displaying `optimal` when data is stale. |
| T08 | Vary ambient light across dark (covered), normal room light, and bright (flashlight) conditions. | LDR (`0–4095`) converts accurately to brightness percentage and `DARK` / `NORMAL` / `BRIGHT` status, triggering the low-light warning banner only when `DARK`. |
| T09 | Test quiet room conditions versus loud noise near the sound sensor. | Sound sensor transitions accurately across `QUIET` / `MODERATE` / `LOUD`, triggering and clearing the noise warning banner appropriately. |
| T10 | Test ultrasonic distance measurement and person presence/absence in front of the desk. | `distance_cm` and `Person` (`Present` / `Absent`) update accurately in Firebase and reflect consistently on the Dashboard. |
| T11 | Trigger repeated alert conditions within a short interval. | Discord Webhook sends alerts reliably without excessive duplicate spam or missed notifications. |
| T12 | Run the full system continuously over an extended session and verify OTA availability. | ESP32 `FreeHeap` remains stable without memory leaks or queue drops, and `ArduinoOTA` remains reachable on the network. |
| T13 | Hard-refresh (`Ctrl+F5`) the Web Dashboard during active live streaming. | Dashboard immediately loads the latest record cleanly without `undefined` timestamps or stale placeholder states. |

## Performance Metrics

- **End-to-end latency:** Measure the elapsed time from a defined trigger event (e.g., `MODE_TOGGLE` press or sensor state change) until the Dashboard renders the updated record, using consistent start and end points across all trials.
- **Packet delivery rate:** Compare the number of unique `seq` packets received by the Gateway against the total `seq` packets sent by the node over the same window, multiplied by 100.
- **AI accuracy:** Label the ground-truth phone presence state for each test case before running, then divide the number of matching predictions by the total number of test cases.