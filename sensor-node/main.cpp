#include <Arduino.h>
#include <WiFi.h>
#include <ArduinoOTA.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <deque>
#include "secrets.h"

// ====================================
// PINS & CALIBRATION
// ====================================
constexpr int LIGHT_PIN      = 34;
constexpr int SOUND_PIN      = 35;
constexpr int TEMP_PIN       = 4;
constexpr int INTERRUPT_PIN  = 27; // Push button connected to GND (active-LOW with INPUT_PULLUP)
constexpr int STATUS_LED_PIN = 2;  // Onboard or external status LED (HIGH = ACTIVE, LOW = PAUSED)

constexpr float LIGHT_BRIGHT_RAW = 0.0f;
constexpr float LIGHT_DARK_RAW   = 4095.0f;
constexpr float SOUND_QUIET_RAW  = 15.0f;
constexpr float SOUND_LOUD_RAW   = 160.0f;

constexpr int LIGHT_SAMPLES = 30;
constexpr unsigned long SOUND_WINDOW_MS = 150;
constexpr TickType_t SENSOR_PERIOD_TICKS = pdMS_TO_TICKS(2000);

// ====================================
// INTERRUPT & FOCUS MODE STATE (E2)
// ====================================
constexpr unsigned long DEBOUNCE_MS = 250;
volatile unsigned long lastIsrMillis = 0;
volatile bool isStudyActive = false;

// ====================================
// QUEUE, RETRY & BUFFER CONFIG (E1 + E4)
// ====================================
constexpr UBaseType_t SENSOR_QUEUE_LEN = 30;
constexpr UBaseType_t MANUAL_EVENT_QUEUE_LEN = 10;
constexpr int MAX_HTTP_RETRIES = 1;
constexpr uint16_t HTTP_TIMEOUT_MS = 1000;
constexpr TickType_t RETRY_BACKOFF_TICKS = pdMS_TO_TICKS(200);
constexpr size_t MAX_BUFFER_ITEMS = 60;

// ====================================
// OTA STATE (E6)
// ====================================
volatile bool otaInProgress = false;

struct SensorReading {
    uint32_t seq;
    int lightRaw;
    float brightness;
    char lightStatus[12];
    int soundRaw;
    float soundPercent;
    char soundStatus[12];
    float temperature;
    bool tempValid;
    bool systemActive;
    char eventType[24];
};

OneWire oneWire(TEMP_PIN);
DallasTemperature tempSensor(&oneWire);

// FreeRTOS synchronization primitives
QueueHandle_t sensorQueue = nullptr;
QueueHandle_t manualEventQueue = nullptr;
SemaphoreHandle_t bufferMutex = nullptr;
SemaphoreHandle_t stateMutex = nullptr;
SemaphoreHandle_t interruptSem = nullptr;
std::deque<String> pendingPayloads;

// ====================================
// THREAD-SAFE STATE HELPERS
// ====================================
bool getStudyActive() {
    bool active = false;
    if (xSemaphoreTake(stateMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        active = isStudyActive;
        xSemaphoreGive(stateMutex);
    }
    return active;
}

void setStudyActive(bool active) {
    if (xSemaphoreTake(stateMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        isStudyActive = active;
        xSemaphoreGive(stateMutex);
    }
    digitalWrite(STATUS_LED_PIN, active ? HIGH : LOW);
}

// ====================================
// EXTERNAL INTERRUPT ISR (E2)
// ====================================
void IRAM_ATTR onExternalTriggerISR() {
    unsigned long now = millis();
    if (now - lastIsrMillis >= DEBOUNCE_MS) {
        lastIsrMillis = now;
        BaseType_t xHigherPriorityTaskWoken = pdFALSE;
        xSemaphoreGiveFromISR(interruptSem, &xHigherPriorityTaskWoken);
        if (xHigherPriorityTaskWoken == pdTRUE) {
            portYIELD_FROM_ISR();
        }
    }
}

// ====================================
// SENSOR & PAYLOAD HELPERS
// ====================================
float toPercent(float value, float minRaw, float maxRaw) {
    if (maxRaw <= minRaw) return 0.0f;
    float percent = (value - minRaw) * 100.0f / (maxRaw - minRaw);
    return constrain(percent, 0.0f, 100.0f);
}

int readLightRaw() {
    long total = 0;
    for (int i = 0; i < LIGHT_SAMPLES; i++) {
        total += analogRead(LIGHT_PIN);
        vTaskDelay(pdMS_TO_TICKS(2));
    }
    return static_cast<int>(total / LIGHT_SAMPLES);
}

float readBrightnessPercent(int lightRaw) {
    float darknessRatio = toPercent(static_cast<float>(lightRaw), LIGHT_BRIGHT_RAW, LIGHT_DARK_RAW) / 100.0f;
    float curvedDarkness = powf(darknessRatio, 0.8f) * 100.0f;
    return constrain(100.0f - curvedDarkness, 0.0f, 100.0f);
}

const char* getLightStatus(float brightness) {
    if (brightness < 30.0f) return "DARK";
    if (brightness < 75.0f) return "NORMAL";
    return "BRIGHT";
}

int readSoundRaw() {
    int minValue = 4095;
    int maxValue = 0;
    unsigned long start = millis();

    while (millis() - start < SOUND_WINDOW_MS) {
        int value = analogRead(SOUND_PIN);
        if (value < minValue) minValue = value;
        if (value > maxValue) maxValue = value;
        vTaskDelay(pdMS_TO_TICKS(1));
    }
    return maxValue - minValue;
}

float readSoundPercent(int soundRaw) {
    return toPercent(static_cast<float>(soundRaw), SOUND_QUIET_RAW, SOUND_LOUD_RAW);
}

const char* getSoundStatus(float soundPercent) {
    if (soundPercent < 15.0f) return "QUIET";
    if (soundPercent < 50.0f) return "MODERATE";
    return "LOUD";
}

float readTemperatureC(bool& valid) {
    tempSensor.requestTemperatures();
    float temperature = tempSensor.getTempCByIndex(0);

    if (temperature == DEVICE_DISCONNECTED_C || !isfinite(temperature) ||
        temperature < -55.0f || temperature > 125.0f) {
        valid = false;
        return NAN;
    }
    valid = true;
    return temperature;
}

String buildJsonPayload(const SensorReading& r) {
    JsonDocument doc;
    doc["node_id"] = "NODE_01";
    doc["seq"] = r.seq;
    doc["system_active"] = r.systemActive;
    doc["event_type"] = r.eventType;
    doc["light_raw"] = r.lightRaw;
    doc["brightness_percent"] = round(r.brightness * 10.0f) / 10.0f;
    doc["light_status"] = r.lightStatus;
    doc["sound_raw"] = r.soundRaw;
    doc["sound_percent"] = round(r.soundPercent * 10.0f) / 10.0f;
    doc["sound_status"] = r.soundStatus;

    if (!r.tempValid || isnan(r.temperature)) {
        doc["temperature"] = nullptr;
    } else {
        doc["temperature"] = round(r.temperature * 100.0f) / 100.0f;
    }

    String out;
    serializeJson(doc, out);
    return out;
}

// ====================================
// RETRY & BUFFERING HELPERS (E4)
// ====================================
void enqueueBufferedPayload(const String& payload) {
    if (xSemaphoreTake(bufferMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
        if (pendingPayloads.size() >= MAX_BUFFER_ITEMS) {
            pendingPayloads.pop_front();
        }
        pendingPayloads.push_back(payload);
        xSemaphoreGive(bufferMutex);
    }
}

bool sendHttpWithRetry(const String& payload) {
    if (WiFi.status() != WL_CONNECTED) return false;

    for (int attempt = 1; attempt <= MAX_HTTP_RETRIES; attempt++) {
        HTTPClient http;
        http.setTimeout(HTTP_TIMEOUT_MS);
        http.begin(GATEWAY_URL);
        http.addHeader("Content-Type", "application/json");

        int code = http.POST(payload);
        http.end();

        if (code >= 200 && code < 300) {
            Serial.printf("[NetworkTask] Sent OK (attempt %d, HTTP %d)\n", attempt, code);
            return true;
        }

        Serial.printf("[NetworkTask] Retry %d/%d failed (HTTP %d)\n", attempt, MAX_HTTP_RETRIES, code);
        if (attempt < MAX_HTTP_RETRIES) {
            vTaskDelay(RETRY_BACKOFF_TICKS);
        }
    }
    return false;
}

bool flushOneBufferedPayload() {
    String nextPayload;
    bool hasItem = false;

    if (xSemaphoreTake(bufferMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        if (!pendingPayloads.empty()) {
            nextPayload = pendingPayloads.front();
            hasItem = true;
        }
        xSemaphoreGive(bufferMutex);
    }

    if (!hasItem) return false;

    if (sendHttpWithRetry(nextPayload)) {
        if (xSemaphoreTake(bufferMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
            if (!pendingPayloads.empty()) {
                pendingPayloads.pop_front();
            }
            xSemaphoreGive(bufferMutex);
        }
        return true;
    }

    return false;
}

// ====================================
// OTA SETUP (E6)
// ====================================
void setupOTA() {
    ArduinoOTA.setHostname(OTA_HOSTNAME);
    ArduinoOTA.setPassword(OTA_PASSWORD);

    ArduinoOTA.onStart([]() {
        otaInProgress = true;
        String type = (ArduinoOTA.getCommand() == U_FLASH) ? "sketch" : "filesystem";
        Serial.println("[OTA] Start updating " + type);
    });

    ArduinoOTA.onEnd([]() {
        otaInProgress = false;
        Serial.println("\n[OTA] Update complete");
    });

    ArduinoOTA.onProgress([](unsigned int progress, unsigned int total) {
        Serial.printf("[OTA] Progress: %u%%\r", (progress * 100U) / total);
    });

    ArduinoOTA.onError([](ota_error_t error) {
        otaInProgress = false;
        Serial.printf("[OTA] Error[%u]\n", error);
    });

    ArduinoOTA.begin();
    Serial.println("[OTA] Ready");
}

// ====================================
// FREERTOS TASKS (E1 + E2 + E4 + E6)
// ====================================
void InterruptTask(void* pvParameters) {
    (void)pvParameters;
    uint32_t toggleSeq = 0;

    for (;;) {
        if (xSemaphoreTake(interruptSem, portMAX_DELAY) == pdTRUE) {
            vTaskDelay(pdMS_TO_TICKS(35)); // Post-interrupt debounce settling
            if (digitalRead(INTERRUPT_PIN) == LOW && !otaInProgress) {
                bool nextState = !getStudyActive();
                setStudyActive(nextState);

                SensorReading ev{};
                ev.seq = ++toggleSeq;
                ev.systemActive = nextState;
                strlcpy(ev.eventType, "MODE_TOGGLE", sizeof(ev.eventType));
                ev.lightRaw = analogRead(LIGHT_PIN);
                ev.brightness = readBrightnessPercent(ev.lightRaw);
                strlcpy(ev.lightStatus, getLightStatus(ev.brightness), sizeof(ev.lightStatus));
                ev.soundRaw = analogRead(SOUND_PIN);
                ev.soundPercent = readSoundPercent(ev.soundRaw);
                strlcpy(ev.soundStatus, getSoundStatus(ev.soundPercent), sizeof(ev.soundStatus));
                ev.temperature = NAN;
                ev.tempValid = false;

                Serial.printf("[InterruptTask] Study Mode -> %s\n", nextState ? "ON (ACTIVE)" : "OFF (PAUSED)");
                xQueueSend(manualEventQueue, &ev, pdMS_TO_TICKS(50));
            }
        }
    }
}

void SensorTask(void* pvParameters) {
    (void)pvParameters;
    uint32_t seqCounter = 0;
    TickType_t lastWake = xTaskGetTickCount();

    for (;;) {
        if (getStudyActive() && !otaInProgress) {
            SensorReading reading{};
            reading.seq = ++seqCounter;
            reading.systemActive = true;
            strlcpy(reading.eventType, "PERIODIC_TELEMETRY", sizeof(reading.eventType));

            reading.lightRaw = readLightRaw();
            reading.brightness = readBrightnessPercent(reading.lightRaw);
            strlcpy(reading.lightStatus, getLightStatus(reading.brightness), sizeof(reading.lightStatus));

            reading.soundRaw = readSoundRaw();
            reading.soundPercent = readSoundPercent(reading.soundRaw);
            strlcpy(reading.soundStatus, getSoundStatus(reading.soundPercent), sizeof(reading.soundStatus));

            reading.temperature = readTemperatureC(reading.tempValid);

            Serial.printf("[RAW] lightRaw=%d | soundRaw=%d | temp=%.2f\n",
              reading.lightRaw,
              reading.soundRaw,
              reading.tempValid ? reading.temperature : -99.0f);

            if (xQueueSend(sensorQueue, &reading, pdMS_TO_TICKS(50)) != pdTRUE) {
                Serial.println("[SensorTask] sensorQueue full, dropping sample");
            }
        }

        vTaskDelayUntil(&lastWake, SENSOR_PERIOD_TICKS);
    }
}

void NetworkTask(void* pvParameters) {
    (void)pvParameters;
    SensorReading reading{};

    for (;;) {
        if (WiFi.status() == WL_CONNECTED && !otaInProgress) {
            bool dispatched = false;

            // Prioritize manual events (e.g. MODE_TOGGLE) first
            if (xQueueReceive(manualEventQueue, &reading, 0) == pdTRUE) {
                String payload = buildJsonPayload(reading);
                Serial.println("[NetworkTask] Payload: " + payload);
                if (!sendHttpWithRetry(payload)) {
                    enqueueBufferedPayload(payload);
                }
                dispatched = true;
            }

            // Next, drain at most one buffered item per loop iteration so live queue stays responsive
            if (!dispatched) {
                dispatched = flushOneBufferedPayload();
            }

            // Finally, process the next sensor reading from sensorQueue
            if (!dispatched && xQueueReceive(sensorQueue, &reading, pdMS_TO_TICKS(100)) == pdTRUE) {
                String payload = buildJsonPayload(reading);
                Serial.println("[NetworkTask] Payload: " + payload);
                if (!sendHttpWithRetry(payload)) {
                    enqueueBufferedPayload(payload);
                    Serial.println("[NetworkTask] Buffered payload for later retry");
                }
                dispatched = true;
            }

            if (!dispatched) {
                vTaskDelay(pdMS_TO_TICKS(100));
            }
        } else {
            vTaskDelay(pdMS_TO_TICKS(300));
        }
    }
}

void OtaTask(void* pvParameters) {
    (void)pvParameters;
    bool otaStarted = false;

    for (;;) {
        if (WiFi.status() == WL_CONNECTED) {
            if (!otaStarted) {
                setupOTA();
                otaStarted = true;
            }
            ArduinoOTA.handle();
        }
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}

void HealthTask(void* pvParameters) {
    (void)pvParameters;
    unsigned long lastReconnectTry = 0;

    for (;;) {
        if (WiFi.status() != WL_CONNECTED && !otaInProgress) {
            if (millis() - lastReconnectTry > 10000) {
                lastReconnectTry = millis();
                Serial.println("[HealthTask] WiFi disconnected, reconnecting...");
                WiFi.disconnect();
                WiFi.begin(WIFI_SSID, WIFI_PASS);
            }
        }

        size_t bufferedCount = 0;
        if (xSemaphoreTake(bufferMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
            bufferedCount = pendingPayloads.size();
            xSemaphoreGive(bufferMutex);
        }

        Serial.printf("[HealthTask] Active=%d | WiFi=%d | OTA=%d | FreeHeap=%u | Buffered=%u\n",
                      getStudyActive() ? 1 : 0,
                      WiFi.status() == WL_CONNECTED ? 1 : 0,
                      otaInProgress ? 1 : 0,
                      ESP.getFreeHeap(),
                      static_cast<unsigned int>(bufferedCount));

        vTaskDelay(pdMS_TO_TICKS(5000));
    }
}

void setup() {
    Serial.begin(115200);
    vTaskDelay(pdMS_TO_TICKS(800));

    analogReadResolution(12);
    analogSetPinAttenuation(LIGHT_PIN, ADC_11db);
    analogSetPinAttenuation(SOUND_PIN, ADC_11db);
    pinMode(LIGHT_PIN, INPUT);
    pinMode(SOUND_PIN, INPUT);

    pinMode(INTERRUPT_PIN, INPUT_PULLUP);
    pinMode(STATUS_LED_PIN, OUTPUT);
    digitalWrite(STATUS_LED_PIN, LOW);

    tempSensor.begin();
    tempSensor.setResolution(12);

    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASS);

    sensorQueue      = xQueueCreate(SENSOR_QUEUE_LEN, sizeof(SensorReading));
    manualEventQueue = xQueueCreate(MANUAL_EVENT_QUEUE_LEN, sizeof(SensorReading));
    bufferMutex      = xSemaphoreCreateMutex();
    stateMutex       = xSemaphoreCreateMutex();
    interruptSem     = xSemaphoreCreateBinary();

    attachInterrupt(digitalPinToInterrupt(INTERRUPT_PIN), onExternalTriggerISR, FALLING);

    xTaskCreatePinnedToCore(InterruptTask, "InterruptTask", 3072, nullptr, 4, nullptr, 1);
    xTaskCreatePinnedToCore(SensorTask,    "SensorTask",    4096, nullptr, 2, nullptr, 1);
    xTaskCreatePinnedToCore(NetworkTask,   "NetworkTask",   6144, nullptr, 2, nullptr, 0);
    xTaskCreatePinnedToCore(OtaTask,       "OtaTask",       4096, nullptr, 1, nullptr, 0);
    xTaskCreatePinnedToCore(HealthTask,    "HealthTask",    3072, nullptr, 1, nullptr, 0);
}

void loop() {
    vTaskDelay(pdMS_TO_TICKS(1000));
}