// Experiment template: a minimal, self-contained ESP32-S3 sketch. It shares nothing with the TORQVA motor firmware (no motor outputs, no OTA, no Wi-Fi link) and is built
// only in the isolated build image. Edit freely; flash the result to a separate bench board.
#include <Arduino.h>

static const uint32_t kBlinkMs = 500;
static uint32_t last_toggle = 0;

void setup() {
    Serial.begin(115200);
    pinMode(LED_BUILTIN, OUTPUT);
    Serial.println("experiment: started");
}

void loop() {
    const uint32_t now = millis();
    if (now - last_toggle >= kBlinkMs) {
        last_toggle = now;
        digitalWrite(LED_BUILTIN, !digitalRead(LED_BUILTIN));
        Serial.printf("experiment: uptime %lu ms\n", (unsigned long)now);
    }
}
