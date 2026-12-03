#include "sensors/adxl345_vib.h"
#include <Arduino.h>
#include <Wire.h>
#include <string.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>

using namespace torqva;

namespace torqva_hw {

namespace {
// ADXL345 registers used beyond the basic driver (drivers/adxl345.h).
constexpr uint8_t REG_BW_RATE = 0x2C;      // 0x0C = 400 Hz output data rate, 200 Hz bandwidth, normal power
constexpr uint8_t REG_INT_SOURCE = 0x30;   // bit 0 = overrun (cleared by reading)
constexpr uint8_t REG_FIFO_CTL = 0x38;     // 0x80 stream mode | 0x10 watermark 16
constexpr uint8_t REG_FIFO_STATUS = 0x39;  // bits 5:0 = entries
constexpr uint8_t BW_400HZ = 0x0C;
constexpr uint8_t FIFO_STREAM_WM16 = 0x80 | 0x10;
constexpr uint32_t DRAIN_PERIOD_MS = 20;   // the 32-entry FIFO holds 80 ms at 400 Hz: draining every 20 ms leaves a 4x margin

SemaphoreHandle_t g_mu = nullptr;
VibrationAnalyzer g_an;
VibrationFeatures g_win;                    // latest completed window (valid=false until the first one)
AccelSample g_last = {0, 0, 0, 0, false};
uint32_t g_last_ms = 0;
volatile bool g_ok = false;
// Overrun diagnostics: longest gap between drains in the current window, uptime of the last overrun, and a long-window rate estimate
uint32_t g_prev_drain_ms = 0, g_gap_max_ms = 0, g_last_ovr_ms = 0;
uint32_t g_rate_t0 = 0, g_rate_n = 0; float g_rate_hold = 0.0f;
volatile float g_rpm = 0.0f;
volatile bool g_rpm_valid = false;

bool rd(uint8_t reg, uint8_t* buf, uint8_t n) {
    Wire.beginTransmission(ADXL345_I2C_ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) return false;
    if (Wire.requestFrom((int)ADXL345_I2C_ADDR, (int)n) != n) return false;
    for (uint8_t i = 0; i < n; i++) buf[i] = (uint8_t)Wire.read();
    return true;
}
bool wr(uint8_t reg, uint8_t v) {
    Wire.beginTransmission(ADXL345_I2C_ADDR);
    Wire.write(reg); Wire.write(v);
    return Wire.endTransmission() == 0;
}

bool configure() {
    uint8_t id = 0;
    if (!rd(ADXL345_REG_DEVID, &id, 1) || !adxl345_devid_ok(id)) return false;
    // Standby while changing the rate, then measure with FIFO stream so no sample is lost between polls.
    if (!wr(ADXL345_REG_POWER_CTL, 0x00)) return false;
    if (!wr(REG_BW_RATE, BW_400HZ)) return false;
    if (!wr(ADXL345_REG_DATA_FORMAT, ADXL345_FORMAT_FULL_RES_16G)) return false;
    if (!wr(REG_FIFO_CTL, 0x00) || !wr(REG_FIFO_CTL, FIFO_STREAM_WM16)) return false;     // bypass then stream clears the FIFO
    uint8_t src = 0;
    (void)rd(REG_INT_SOURCE, &src, 1);                                                    // clear a stale overrun flag
    return wr(ADXL345_REG_POWER_CTL, ADXL345_POWER_MEASURE);
}

void task_fn(void*) {
    bool ok = configure();
    g_ok = ok;
    uint8_t fails = 0;
    uint32_t last_ok_ms = millis();
    float rmin = 0, rmax = 0; bool rvalid = true; bool rany = false;
    TickType_t wake = xTaskGetTickCount();
    for (;;) {
        const uint32_t now = millis();
        if (g_prev_drain_ms && (uint32_t)(now - g_prev_drain_ms) > g_gap_max_ms) g_gap_max_ms = now - g_prev_drain_ms;
        g_prev_drain_ms = now;
        if (!ok) {
            if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { g_win.valid = false; g_win.quality = VIB_FAULT; g_last.valid = false; xSemaphoreGive(g_mu); }
            vTaskDelay(pdMS_TO_TICKS(1000));
            ok = configure(); g_ok = ok; fails = 0; g_an.reset(); last_ok_ms = millis();
            continue;
        }
        uint8_t st = 0, src = 0;
        if (!rd(REG_FIFO_STATUS, &st, 1)) {
            if (++fails >= 5) { ok = false; g_ok = false; }
            vTaskDelayUntil(&wake, pdMS_TO_TICKS(DRAIN_PERIOD_MS));
            continue;
        }
        fails = 0;
        if (rd(REG_INT_SOURCE, &src, 1) && (src & 0x01)) { g_an.note_overrun(); g_last_ovr_ms = now; g_rate_t0 = 0; g_rate_n = 0; }      // samples were lost before this drain: the current window is rejected
        uint8_t entries = st & 0x3F;
        if (entries > 32) entries = 32;
        AccelSample last = {0, 0, 0, 0, false};
        for (uint8_t i = 0; i < entries; i++) {
            uint8_t raw[6];
            if (!rd(ADXL345_REG_DATAX0, raw, 6)) { g_an.note_overrun(); break; }
            const int16_t x = (int16_t)((uint16_t)raw[0] | ((uint16_t)raw[1] << 8));
            const int16_t y = (int16_t)((uint16_t)raw[2] | ((uint16_t)raw[3] << 8));
            const int16_t z = (int16_t)((uint16_t)raw[4] | ((uint16_t)raw[5] << 8));
            g_an.add(x, y, z, now);
            last = adxl345_decode(raw);
            if (g_an.window_ready()) {
                VibrationFeatures f = g_an.finish(millis(), rany && rvalid ? rmin : 0.0f, rany && rvalid ? rmax : 0.0f);
                f.gap_max_ms = (uint16_t)(g_gap_max_ms > 65535u ? 65535u : g_gap_max_ms); g_gap_max_ms = 0;
                f.last_overrun_ms = g_last_ovr_ms;
                // The per-window rate is measured between DRAIN times, so it is only good to about one drain period (+-5 % over a 0.64 s window): the reported rate is the
                // sample count over the whole time since the last overrun (up to 20 s), which converges on the sensor's real output rate.
                if (g_rate_t0 && now - g_rate_t0 >= 2000u) f.sample_rate_hz = (float)g_rate_n * 1000.0f / (float)(now - g_rate_t0);
                else if (g_rate_hold > 0.0f) f.sample_rate_hz = g_rate_hold;
                if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { g_win = f; xSemaphoreGive(g_mu); }
                rany = false; rvalid = true;
            }
        }
        if (entries > 0) {
            if (g_rate_t0 == 0) { g_rate_t0 = now; g_rate_n = 0; } else g_rate_n += entries;     // the first drain only starts the clock: its samples predate it
            if (now - g_rate_t0 >= 20000u) { g_rate_hold = (float)g_rate_n * 1000.0f / (float)(now - g_rate_t0); g_rate_t0 = now; g_rate_n = 0; }
            last_ok_ms = now;
            if (last.valid && xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { g_last = last; g_last_ms = now; xSemaphoreGive(g_mu); }
        } else if ((uint32_t)(now - last_ok_ms) > 2000u) { ok = false; g_ok = false; }   // the sensor answers but produces no samples
        const float r = g_rpm; const bool rv = g_rpm_valid;
        if (!rv || r <= 0.0f) rvalid = false;
        else if (!rany) { rmin = rmax = r; rany = true; }
        else { if (r < rmin) rmin = r; if (r > rmax) rmax = r; }
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(DRAIN_PERIOD_MS));
    }
}
}  // namespace

bool vib_start(int, int) {
    if (!g_mu) g_mu = xSemaphoreCreateMutex();
    memset(&g_win, 0, sizeof(g_win));
    g_win.quality = VIB_NO_DATA;
    Wire.setClock(400000);                                  // 400 kHz: ~10 % of the bus at 400 samples/s; the ADXL345 supports it
    xTaskCreatePinnedToCore(task_fn, "adxl_vib", 6144, nullptr, 2, nullptr, 1);
    return true;
}

void vib_get(AccelSample* last_sample, uint32_t* sample_ms, VibrationFeatures* window) {
    if (last_sample) *last_sample = AccelSample{0, 0, 0, 0, false};
    if (sample_ms) *sample_ms = 0;
    if (window) { memset(window, 0, sizeof(*window)); window->quality = VIB_NO_DATA; }
    if (!g_mu) return;
    if (xSemaphoreTake(g_mu, 0) == pdTRUE) {
        if (last_sample) *last_sample = g_last;
        if (sample_ms) *sample_ms = g_last_ms;
        if (window) *window = g_win;
        xSemaphoreGive(g_mu);
    }
}

void vib_set_rpm(float rpm, bool valid) { g_rpm = rpm; g_rpm_valid = valid; }
bool vib_sensor_ok() { return g_ok; }

}  // namespace torqva_hw
