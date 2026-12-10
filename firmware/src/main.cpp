// TORQVA device firmware (ESP32-S3). Thin hardware layer around torqva_core::Device.
//
// SAFETY POSTURE OF THIS BUILD:
//  * All motor outputs are driven to the OFF state before anything else runs.
//  * Motor commands require a provisioned key, an authenticated session, the configured hardware checks,
//    approved limits and TORQVA_CONTROL_ENABLED=1. Telemetry works when control is unavailable.
//  * Software builds and tests do not establish physical hardware readiness.
#include <Arduino.h>
#include <Wire.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <Adafruit_INA219.h>
#include <esp_task_wdt.h>
#include <esp_system.h>
#include <driver/gpio.h>
#include <rom/ets_sys.h>
#include <Preferences.h>
#include <esp_ota_ops.h>
#include "drivers/adxl345.h"
#ifndef TORQVA_OLED
#define TORQVA_OLED 1          // local SH1106 status display on the software-I2C pins 4/5 (annunciation only; never a decision input)
#endif
#if TORQVA_OLED
#include <U8g2lib.h>
#endif
#include "drivers/config_pins.h"
#include "shared/device.h"
#include "sensors/acoustic.h"
#include "sensors/hall_qualifier.h"                                  // tells a genuine shaft signal from a toggling input (noise / floating / miswired)
#include "sensors/rfid_auth.h"
#include "sensors/sample_guard.h"
#include "sensors/ina_sampler.h"
#include "sensors/pulse_age.h"
#include "sensors/inmp441_mic.h"
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
#include "sensors/edge_ai_glue.h"                                    // Edge Neural AI (advisory, build-flag gated): acoustic neural anomaly detection on the device
#endif
#include "sensors/adxl345_vib.h"
#include "sensors/rc522_driver.h"
#include "communication/wifi_link.h"
#include "communication/ota_esp32.h"
#include "communication/usb_out.h"                                   // the only USB serial writer: whole lines or nothing, never waits on the host (1.1.2)

using namespace torqva;

// A production motor build loads its per-device authentication key from NVS; no key is embedded in the image.
// OTA LED bench profile (platformio env:esp32s3_ota_led_*): an ESP32-S3 with ONE LED on GPIO 5 and no motor hardware. Motor control is compiled out, the
// PWM peripheral is never set up, no sensor is initialised (every reading is reported invalid, nothing is invented) and the OLED is off so GPIO 5 is free.
// See docs/testing/TORQVA_OTA_LED_BENCH_TEST.md. Production builds never define TORQVA_OTA_LED_BENCH and are unchanged.
#ifndef TORQVA_OTA_LED_BENCH
#define TORQVA_OTA_LED_BENCH 0
#endif
#if TORQVA_OTA_LED_BENCH
#if defined(TORQVA_CONTROL_ENABLED)
#error "the OTA LED bench profile must never be built with motor control enabled (TORQVA_CONTROL_ENABLED)"
#endif
#if !defined(TORQVA_OLED) || TORQVA_OLED
#error "the OTA LED bench profile uses GPIO 5 (the OLED clock) for its LED: build it with -DTORQVA_OLED=0"
#endif
#if !defined(TORQVA_BENCH_BLINK_MS) || TORQVA_BENCH_BLINK_MS < 50
#error "the OTA LED bench profile needs -DTORQVA_BENCH_BLINK_MS (LED half-period, >= 50 ms)"
#endif
#elif defined(TORQVA_BENCH_BLINK_MS)
#error "TORQVA_BENCH_BLINK_MS belongs to the OTA LED bench profile only"
#endif
// The same authenticated device protocol can use the Wi-Fi link in a dedicated production build.
// The backend owns one authoritative transport; USB remains available for recovery.
// Device identity reported to the backend bridge. A label (NOT authentication, NOT a secret); set per unit with -DTORQVA_DEVICE_ID=\"...\". The default is deliberately
// recognisable as unprovisioned, and the bridge reports an unprovisioned or mismatching identity as unverified.
#ifndef TORQVA_DEVICE_ID
#define TORQVA_DEVICE_ID "UNPROVISIONED"
#endif
//  TORQVA_TRANSPORT_SECURED   1 = the owner accepts the AUTHENTICATED USB link as the trust boundary: per-device key, HMAC-SHA-256 sessions and commands, replay protection, session expiry.
//                             It is NOT ENCRYPTED and is valid only for a direct USB connection to a controlled local PC (not network-exposed, not USB-over-IP). Without a provisioned key no session
//                             can exist, so motion stays refused (NO_SECURE_SESSION) whatever this flag says.
#ifndef TORQVA_TRANSPORT_SECURED
#define TORQVA_TRANSPORT_SECURED 0
#endif
// Task watchdog timeout. ASSUMPTION (engineering choice to be reviewed, not a validated figure): the control task period is 10 ms and a normal iteration is
// well under 1 ms, so 2 s is generous while still being shorter than a human reaction. It is a panic-reset watchdog: a reset leaves the pins high-impedance until
// setup() runs outputs_off(), so the driver-enable and relay nets MUST be pulled to the OFF level in hardware (documented requirement; not verifiable here).
#ifndef TORQVA_WDT_TIMEOUT_S
#define TORQVA_WDT_TIMEOUT_S 2
#endif
// Raw acceleration older than this is not valid. ASSUMPTION: read at 10 Hz; 1 s tolerates a few missed reads.
#define TORQVA_ACCEL_STALE_MS 1000u
// A sensor reading older than this is not valid. ASSUMPTION: DS18B20 is read every 1 s, the INA219 every cycle; 3 s tolerates two lost conversions.
#define TORQVA_TEMP_STALE_MS 3000u
#define TORQVA_INA219_ADDR 0x40            // Adafruit default address; change if the A0/A1 straps differ


// Firmware identity embedded in the image, read by the backend's release validation (backend/torqva/device/firmware/firmware.py) so a release version is taken from
// the binary, never from what an uploader types. Kept by setup() below so the linker cannot drop it.
#if TORQVA_OTA_LED_BENCH
extern "C" const char TORQVA_FW_ID[] __attribute__((used)) = "TORQVA_FW_ID:ver=" TORQVA_FW_VERSION ";chip=esp32s3;proto=1;prof=ota_led_bench;";
#elif defined(TORQVA_SRC_HASH)
// src= is the same source fingerprint the board reports in its identity frame (tools/src_hash.py). Carried in the image so an image uploaded by hand can be checked
// against what the board reports after the update, without trusting the uploader.
extern "C" const char TORQVA_FW_ID[] __attribute__((used)) = "TORQVA_FW_ID:ver=" TORQVA_FW_VERSION ";chip=esp32s3;proto=1;src=" TORQVA_SRC_HASH ";";
#else
extern "C" const char TORQVA_FW_ID[] __attribute__((used)) = "TORQVA_FW_ID:ver=" TORQVA_FW_VERSION ";chip=esp32s3;proto=1;";
#endif

// ---------- hardware outputs ----------
using namespace torqva_pins;


// Drive a pin LOW only if it is configured (an UNCONFIGURED pin is never touched).
static void out_low(int pin) {
    if (pin == UNCONFIGURED) return;
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
}

static bool g_pwm_ok = false;           // the driver is eligible to operate only if the PWM peripheral was set up (see setup())

static void pwm_write(float duty_pct);

// Everything that can energise or annunciate goes to the OFF level. Driver enables and PWM first. The OLED and ADXL345 pins are RESERVED and deliberately left untouched
// (this firmware drives no display and reads no accelerometer, so it must not drive those lines).
static void outputs_off() {
    pwm_write(0);
    out_low(R_EN);   out_low(L_EN);
    out_low(RPWM);   out_low(LPWM);
    out_low(MOTOR_RELAY);                       // UNCONFIGURED: nothing happens
    out_low(LED_MOTOR); out_low(LED_TEMP); out_low(LED_ACCEL); out_low(LED_INA); out_low(LED_MIC); out_low(BUZZER);
}

// Returns true only if the PWM peripheral was set up for the RPWM pin. LPWM is never driven (unidirectional): it is held LOW as a plain output.
static bool pwm_begin() {
#if TORQVA_OTA_LED_BENCH
    return false;                                       // bench: the PWM peripheral is never attached to the driver pin
#elif ESP_ARDUINO_VERSION_MAJOR >= 3
    return ledcAttach(RPWM, PWM_FREQ_HZ, PWM_RES_BITS);
#else
    if (ledcSetup(0, PWM_FREQ_HZ, PWM_RES_BITS) == 0) return false;
    ledcAttachPin(RPWM, 0);
    return true;
#endif
}

static void pwm_write(float duty_pct) {
#if TORQVA_OTA_LED_BENCH
    (void)duty_pct; return;                             // bench: no PWM channel exists; RPWM stays a plain LOW output (outputs_off)
#endif
    if (!g_pwm_ok) return;                              // early boot and setup failure leave the GPIOs driven low
    if (duty_pct < 0) duty_pct = 0;
    if (duty_pct > 100) duty_pct = 100;
    const uint32_t max = (1u << PWM_RES_BITS) - 1;
    const uint32_t v = (uint32_t)(duty_pct * 0.01f * max + 0.5f);
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcWrite(RPWM, v);
#else
    ledcWrite(0, v);
#endif
}

static void apply(const HalOut& o) {
    if (!g_pwm_ok || !o.driver_enable || !o.relay_on) {
        pwm_write(0);
        digitalWrite(R_EN, LOW);
        digitalWrite(L_EN, LOW);
        if (MOTOR_RELAY != UNCONFIGURED) digitalWrite(MOTOR_RELAY, LOW);
        return;
    }
    if (MOTOR_RELAY != UNCONFIGURED) digitalWrite(MOTOR_RELAY, HIGH);
    digitalWrite(R_EN, HIGH);
    digitalWrite(L_EN, HIGH);
    pwm_write(o.duty_pct);
}

// Five individual sensor-health LEDs + non-blocking 2 s sensor-fail buzzer + latched-trip alarm.
// Solid ON = valid/working (1), fast blink (150 ms) = FAULT (2), OFF = unknown/untested (0).
static uint32_t g_buzz_until_ms = 0;
static uint8_t g_prev_sens[5] = {0, 0, 0, 0, 0};

static void drive_health_led(int pin, uint8_t st, uint32_t now_ms) {
    if (pin == UNCONFIGURED) return;
    if (st == 1) digitalWrite(pin, HIGH);
    else if (st == 2) digitalWrite(pin, ((now_ms / 150u) & 1u) ? HIGH : LOW);
    else digitalWrite(pin, LOW);
}

static void indicators(const HalIn& in, const HalOut& o, bool latched) {
    (void)o;
    const uint32_t now = in.now_ms;
    drive_health_led(LED_MOTOR, in.sensor_states[0], now);
    drive_health_led(LED_TEMP,  in.sensor_states[1], now);
    drive_health_led(LED_ACCEL, in.sensor_states[2], now);
    drive_health_led(LED_INA,   in.sensor_states[3], now);
    drive_health_led(LED_MIC,   in.sensor_states[4], now);
    for (int i = 0; i < 5; i++) {
        if (in.sensor_states[i] == 2 && g_prev_sens[i] != 2) {
            const uint32_t end_ms = now + SENSOR_FAIL_BEEP_MS;
            if ((int32_t)(end_ms - g_buzz_until_ms) > 0) g_buzz_until_ms = end_ms;
        }
        g_prev_sens[i] = in.sensor_states[i];
    }
#if TORQVA_OTA_LED_BENCH
    // The bench LED on GPIO 5 (OLED_SCL in the production map; the OLED is compiled out here) shows which image runs: its half-period is this build's.
    digitalWrite(torqva_pins::OLED_SCL, ((millis() / (uint32_t)(TORQVA_BENCH_BLINK_MS)) & 1u) ? HIGH : LOW);
#endif
    static uint32_t last_toggle = 0; static bool beep = false;
    if (latched) {
        if ((uint32_t)(now - last_toggle) >= 300) { last_toggle = now; beep = !beep; digitalWrite(BUZZER, beep ? HIGH : LOW); }
    } else if ((int32_t)(g_buzz_until_ms - now) > 0) {
        beep = true;
        digitalWrite(BUZZER, HIGH);
    } else if (beep) {
        beep = false;
        digitalWrite(BUZZER, LOW);
    }
}

// ---------- hall RPM (1 pulse / rev nominal, two-tier 0-2400 regular / 2400-3000 extended RPM range, period timing + noise floor) ----------
static volatile uint32_t g_last_pulse_us = 0;
static volatile uint32_t g_period_us = 0;
static volatile uint32_t g_periods[5] = {0, 0, 0, 0, 0};
static volatile uint8_t  g_period_idx = 0;
static volatile uint8_t  g_period_count = 0;
static volatile bool g_have_period = false;
static volatile uint32_t g_hall_accepted = 0;                  // edges that passed the debounce (cumulative)
static volatile uint32_t g_hall_rej_recheck = 0;               // edges dropped after the 2.5-6 ms fast exit or by the 10 us level recheck (diagnostics only)
static volatile uint32_t g_hall_rejected = 0;                  // edges dropped by the debounce (cumulative): a burst of these per accepted pulse is the signature of noise
static torqva::HallQualifier g_hall_q;
static uint32_t g_drive_active_since_ms = 0;
static bool g_prev_drive_on = false;
static bool g_last_drive_on = false;
static bool g_ever_drove = false;
static bool g_coast_settled = true;
static uint32_t g_last_drive_off_ms = 0;
static float g_peak_driven_rpm = 0.0f;

// Hardware-timer asymmetric Schmitt integrator for Hall sensing (41 us tick, asynchronous to 50 us / 20 kHz PWM).
// Eliminates GPIO edge interrupt storms from 20 kHz PWM coupling while detecting A3144 magnet pulses (>= 246 us LOW)
// and rejecting <= 35 us switching spikes in deterministic IRAM time.
static hw_timer_t* g_hall_timer = nullptr;
void IRAM_ATTR hall_timer_isr() {
    static uint8_t s_cnt = 0;
    static uint8_t s_state = 1; // 1 = idle HIGH, 0 = latched LOW inside magnet pulse
    static bool s_saw_low = false;
    if (gpio_get_level((gpio_num_t)torqva_pins::HALL_INPUT) == 0) {
        if (s_cnt < 6u) s_cnt++;
        s_saw_low = true;
        // 3 * 41 us = 123 us continuous LOW rejects <= 50 us PWM switching spikes while catching narrow magnet passes at high RPM.
        if (s_state != 0u && s_cnt >= 3u) {
            s_state = 0u;
            s_saw_low = false;
            const uint32_t now = micros();
            const uint32_t dt0 = now - g_last_pulse_us;
            if (g_last_pulse_us != 0u && dt0 < 6000u) {
                if (dt0 < HALL_MIN_PERIOD_US) g_hall_rejected++; else g_hall_rej_recheck++;
            } else {
                g_hall_accepted++;
                if (g_last_pulse_us != 0u) {
                    g_period_us = dt0;
                    g_periods[g_period_idx] = dt0;
                    g_period_idx = (uint8_t)((g_period_idx + 1u) % 5u);
                    if (g_period_count < 5u) g_period_count++;
                    g_have_period = true;
                }
                g_last_pulse_us = now ? now : 1u;
            }
        }
    } else {
        s_cnt = (s_cnt > 2u) ? (uint8_t)(s_cnt - 2u) : 0u;
        if (s_state != 0u && s_saw_low && s_cnt == 0u) {
            s_saw_low = false;
            g_hall_rej_recheck++;
        }
        if (s_state == 0u && s_cnt == 0u) {
            s_state = 1u;
        }
    }
}

static uint32_t median_period_u32(const uint32_t* p, uint8_t n) {
    if (n == 0) return 0;
    uint32_t a[5];
    const uint8_t cnt = (n > 5u) ? 5u : n;
    for (uint8_t i = 0; i < cnt; i++) a[i] = p[i];
    for (uint8_t i = 1; i < cnt; i++) {
        const uint32_t k = a[i];
        int j = (int)i - 1;
        while (j >= 0 && a[j] > k) { a[j + 1] = a[j]; j--; }
        a[j + 1] = k;
    }
    return a[cnt / 2u];
}

static void read_rpm(HalIn& in) {
    uint32_t last, period; uint32_t pbuf[5] = {0}; uint8_t pcnt; bool have;
    uint32_t acc_total, rej_total;
    const uint32_t now_ms_early = millis();
    noInterrupts();
    last = g_last_pulse_us; period = g_period_us; have = g_have_period;
    pcnt = g_period_count;
    const uint8_t start = (pcnt >= 5u) ? g_period_idx : 0u;
    for (uint8_t i = 0; i < pcnt && i < 5u; i++) pbuf[i] = g_periods[(uint8_t)((start + i) % 5u)];
    acc_total = g_hall_accepted; rej_total = g_hall_rejected;
    const uint32_t rrc_total = g_hall_rej_recheck;
    interrupts();
#if !TORQVA_OTA_LED_BENCH
    static float s_rpm_filt = 0.0f;
    static uint32_t s_prev_acc = 0;
    static uint32_t s_prev_rej = 0;
    static uint32_t s_prev_rrc = 0;
    static uint32_t s_qual_rej = 0;
    static uint32_t s_win_ms = 0;
    static uint32_t s_win_acc = 0;
    static uint32_t s_win_rej = 0;
    static uint32_t s_win_rrc = 0;
    static uint32_t s_noise_hold_until_ms = 0;
    // When drive is OFF and either never started or coast-down finished, blank stationary Hall threshold chatter to 0 RPM.
    if (!g_last_drive_on && (!g_ever_drove || g_coast_settled || (uint32_t)(now_ms_early - g_last_drive_off_ms) >= 5000u)) {
        g_coast_settled = true;
        noInterrupts();
        g_last_pulse_us = 0;
        g_period_us = 0;
        g_period_count = 0;
        g_period_idx = 0;
        g_have_period = false;
        interrupts();
        s_rpm_filt = 0.0f;
        s_prev_acc = acc_total;
        s_prev_rej = rej_total;
        s_prev_rrc = rrc_total;
        s_win_ms = now_ms_early;
        s_win_acc = acc_total;
        s_win_rej = 0;
        s_win_rrc = 0;
        s_noise_hold_until_ms = 0;
        (void)g_hall_q.update(now_ms_early, acc_total, s_qual_rej, 0.0f);
        in.pulse_recent = false;
        in.rpm = 0.0f;
        in.rpm_valid = true;
        in.rpm_new_pulse = false;
        in.hall_unconfirmed = false;
        in.rpm_raw = 0.0f;
        in.rpm_win = 0.0f;
        return;
    }
#endif
    // micros() wraps every 71.58 minutes; sensors/pulse_age.h keeps a pulse from over an hour ago from looking recent again (host-tested across the wrap).
    static torqva::PulseAge s_pulse_age;
    const uint32_t now_us = micros();
    const uint32_t elapsed_us = (last != 0) ? (now_us - last) : 0;      // raw age in us, used only while the pulse is recent (the coast estimate below)
    const uint32_t since_ms = s_pulse_age.since_ms(last, now_us, HALL_TIMEOUT_MS);
    in.pulse_recent = (last != 0) && since_ms < HALL_TIMEOUT_MS;
    // ---- diagnostics (read-only copies; nothing below this block reads them) ----
    {
        const uint8_t rec_n = (pcnt > 3u) ? 3u : pcnt;
        const uint8_t rec_off = (pcnt > 3u) ? (uint8_t)(pcnt - 3u) : 0u;
        for (uint8_t i = 0; i < 3; i++) in.hall_per_us[i] = (i < rec_n) ? pbuf[rec_off + i] : 0;
        in.hall_acc = acc_total; in.hall_rej = rej_total; in.hall_rej_recheck = rrc_total;
        in.hall_age_ms = (last != 0) ? since_ms : 0;
        {   // A speed is only enforceable as OVERSPEED when it rests on three consistent consecutive periods (max/min <= 1.6).
            uint32_t mn = 0xFFFFFFFFu, mx = 0;
            for (uint8_t i = 0; i < rec_n; i++) {
                const uint32_t pv = pbuf[rec_off + i];
                if (pv < mn) mn = pv;
                if (pv > mx) mx = pv;
            }
            in.hall_unconfirmed = !(rec_n >= 3 && mn > 0 && mx <= (uint32_t)((uint64_t)mn * 16u / 10u));
        }
        if (have && pcnt > 0) { const uint32_t mp = median_period_u32(pbuf, pcnt); in.rpm_raw = mp ? 60.0e6f / ((float)mp * HALL_PULSES_PER_REV) : 0.0f; }
        // Counts-over-window RPM: N intervals between two accepted pulses, 60e6*N/(t_last - t_first). Unbiased under period jitter; ~200 ms window.
        static uint32_t w_last0 = 0, w_acc0 = 0, w_ms0 = 0; static float w_rpm = 0.0f;
        const uint32_t nowm = millis();
        if (w_ms0 == 0) { w_ms0 = nowm; w_last0 = last; w_acc0 = acc_total; }
        if ((uint32_t)(nowm - w_ms0) >= 200u) {
            const uint32_t dn = acc_total - w_acc0, dt = last - w_last0;
            w_rpm = (dn >= 1u && dt > 0u && w_last0 != 0) ? 60.0e6f * (float)dn / ((float)dt * HALL_PULSES_PER_REV) : 0.0f;
            if (dn >= 1u) { w_ms0 = nowm; w_last0 = last; w_acc0 = acc_total; }
            else if (since_ms > 1000u) { w_rpm = 0.0f; w_ms0 = nowm; w_last0 = last; w_acc0 = acc_total; }
        }
        in.rpm_win = w_rpm;
    }
#if TORQVA_OTA_LED_BENCH
    in.pulse_recent = false; in.rpm = 0.0f; in.rpm_valid = false;
    (void)have; (void)period; return;
#endif
    in.rpm_valid = true;
    const uint32_t d_rej = (uint32_t)(rej_total - s_prev_rej);
    const uint32_t d_rrc = (uint32_t)(rrc_total - s_prev_rrc);
    s_prev_rej = rej_total;
    s_prev_rrc = rrc_total;
    const uint32_t now_ms = millis();
    if (s_win_ms == 0) { s_win_ms = now_ms; s_win_acc = acc_total; }
    s_win_rej += d_rej;
    s_win_rrc += d_rrc;
    // Count raw debounce-rejected wide edges (no 10x multiplier, so 2-3 bounce edges during spin-up do not blank rpm_valid).
    s_qual_rej += d_rej;
    const uint32_t med_period = (pcnt > 0) ? median_period_u32(pbuf, pcnt) : period;
    if ((uint32_t)(now_ms - s_win_ms) >= torqva::kHallWindowMs) {
        const uint32_t w_acc = (uint32_t)(acc_total - s_win_acc);
        const float w_inst = (in.pulse_recent && have && med_period > 0) ? (60.0e6f / ((float)med_period * HALL_PULSES_PER_REV)) : 0.0f;
        const bool overspeed_noise = (w_inst > 6500.0f && (s_win_rej + s_win_rrc) >= 10u);
        if (overspeed_noise && w_acc < 3u) {
            s_noise_hold_until_ms = now_ms + torqva::kHallNoiseHoldMs;
            s_qual_rej += torqva::kHallBurstMinRejected;
        }
        s_win_ms = now_ms;
        s_win_acc = acc_total;
        s_win_rej = 0;
        s_win_rrc = 0;
    }
    if (s_noise_hold_until_ms != 0 && (int32_t)(now_ms - s_noise_hold_until_ms) < 0) {
        (void)g_hall_q.update(now_ms, acc_total, s_qual_rej, 0.0f);
        s_rpm_filt = 0.0f;
        s_prev_acc = acc_total;
        in.pulse_recent = false;
        in.rpm = 0.0f;
        in.rpm_new_pulse = false;
        in.rpm_valid = false;
        in.hall_unconfirmed = true;
        return;
    }
    s_noise_hold_until_ms = 0;
    if (in.pulse_recent && have && med_period > 0) {
        if (since_ms >= 350 && (elapsed_us > med_period * 2u)) {
            const float coast = 60.0e6f / ((float)elapsed_us * HALL_PULSES_PER_REV);
            s_rpm_filt = (coast < 60.0f) ? 0.0f : (s_rpm_filt * 0.7f + coast * 0.3f);
            in.rpm = s_rpm_filt;
            in.rpm_new_pulse = true;
        } else {
            const bool new_pulse = (acc_total != s_prev_acc);
            s_prev_acc = acc_total;
            const float inst = 60.0e6f / ((float)med_period * HALL_PULSES_PER_REV);
            if (isfinite(inst) && inst >= 0.0f && inst <= torqva::kHallSaturationRpm) {
                if (inst > 6500.0f) s_qual_rej += d_rrc;
                if (g_hall_q.update(millis(), acc_total, s_qual_rej, inst)) {
                    s_rpm_filt = 0.0f; in.rpm = 0.0f; in.rpm_new_pulse = false; in.rpm_valid = false; in.hall_unconfirmed = true;
                    return;
                }
                // Reject unconfirmed single/double chatter jumps (>2500 RPM or >3800 RPM) during startup,
                // but ALWAYS allow update once 3 consecutive consistent periods confirm shaft rotation (avoids 0-RPM deadlock).
                const float coast_cap = (g_peak_driven_rpm > 100.0f) ? (g_peak_driven_rpm * 1.15f + 250.0f) : 250.0f;
                const bool coast_outlier = (!g_last_drive_on && inst > coast_cap);
                const bool confirmed_3 = (pcnt >= 3u && !in.hall_unconfirmed);
                const bool startup_outlier = (g_last_drive_on && inst > 2500.0f && !confirmed_3);
                const bool overspeed_outlier = (g_last_drive_on && inst > 3800.0f && !confirmed_3);
                if (!g_last_drive_on && g_peak_driven_rpm < 100.0f && inst > coast_cap) {
                    g_coast_settled = true;
                    s_rpm_filt = 0.0f;
                } else if ((new_pulse || s_rpm_filt <= 0.0f) && !coast_outlier && !startup_outlier && !overspeed_outlier) {
                    s_rpm_filt = (s_rpm_filt <= 0.0f) ? inst : (s_rpm_filt * 0.55f + inst * 0.45f);
                }
                in.rpm = (s_rpm_filt < 1.0f) ? 0.0f : s_rpm_filt;
                in.rpm_new_pulse = (new_pulse && !coast_outlier && !startup_outlier && !overspeed_outlier);
                if (!g_last_drive_on && in.rpm < 60.0f && (uint32_t)(now_ms - g_last_drive_off_ms) >= 300u) {
                    g_coast_settled = true;
                }
            } else {
                // Reject saturated/implausible >19,200 RPM glitches without false-latching SENSOR_INVALID at standstill or during PWM ramp-up.
                s_qual_rej += d_rrc;
                if (g_hall_q.update(millis(), acc_total, s_qual_rej, isfinite(inst) ? inst : 0.0f)) {
                    s_rpm_filt = 0.0f;
                    in.rpm = 0.0f;
                    in.pulse_recent = false;
                    in.rpm_valid = false;
                } else {
                    in.rpm = s_rpm_filt;
                }
                in.rpm_new_pulse = false;
            }
        }
    } else {
        s_rpm_filt = 0.0f;
        s_prev_acc = acc_total;
        in.rpm = 0.0f;
        in.rpm_new_pulse = false;
        if (!g_last_drive_on) g_coast_settled = true;
        if (g_hall_q.update(millis(), acc_total, s_qual_rej, 0.0f)) { in.rpm_valid = false; in.hall_unconfirmed = true; }   // keeps prior hold only if a burst tripped above
    }
}

// ---------- slow sensors ----------
static OneWire g_ow(torqva_pins::TEMP_DATA);
static DallasTemperature g_ds(&g_ow);
static Adafruit_INA219 g_ina;
static bool g_ina_ok = false;
static uint32_t g_last_temp_ms = 0;
static volatile float g_housing = 0;
static volatile bool g_housing_ok = false;
static volatile uint32_t g_housing_ms = 0;     // time of the last successful reading
static DeviceAddress g_housing_addr = {};
static bool g_have_housing_addr = false;
static portMUX_TYPE g_temp_mux = portMUX_INITIALIZER_UNLOCKED;

// OneWire bit-banging calls noInterrupts() (~35-60 ms total); keep it on Core 0 so Core 1 hall_isr and control_task are never stalled.
static void read_temps_once(uint32_t now) {
    float prev_h = 0.0f;
    portENTER_CRITICAL(&g_temp_mux);
    prev_h = g_housing;
    portEXIT_CRITICAL(&g_temp_mux);

    float h = g_have_housing_addr ? g_ds.getTempC(g_housing_addr) : g_ds.getTempCByIndex(0);
    if (h == 85.0f && prev_h < 70.0f) {
        g_ds.requestTemperatures();
        return;
    }
    const bool h_ok = (h != DEVICE_DISCONNECTED_C && h > -40.0f && h < 150.0f);
    // One failed conversion (CRC error, bus noise) used to clear validity for a whole 1 s read period, which outlasts the 500 ms SENSOR_INVALID debounce: a single
    // glitch used to trip the motor. Validity now survives up to two consecutive failed reads (the last good value is kept and still ages out after TORQVA_TEMP_STALE_MS);
    // the third consecutive failure invalidates the probe: a recoverable WARN (the housing probe is not an essential feedback signal; it clears when the probe reads again).
    static torqva::ReadFailGuard s_h_guard(3);
    const bool h_valid = s_h_guard.update(h_ok);
    portENTER_CRITICAL(&g_temp_mux);
    g_housing_ok = h_valid;
    if (h_ok) { g_housing = h; g_housing_ms = now; }
    portEXIT_CRITICAL(&g_temp_mux);
    g_ds.requestTemperatures();
}

static void temp_task(void*) {
    for (;;) {
        read_temps_once(millis());
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

// The Adafruit INA219 driver leaves its output undefined when a register read fails (an uninitialised local), so the bus is probed every 100 ms AND every sample is accepted only
// when the driver reports that its own read succeeded (success(), checked in the sample code below): a missing device invalidates current and voltage.
// All Wire1 I2C transactions (probing, initialization, calibration, and sample reads) execute strictly on control_task's core to avoid dual-core Wire1 races.
static bool ina_alive(uint32_t now, bool* recovered_out = nullptr) {
    static uint32_t last = 0;
    static uint32_t last_ok = 0;
    static uint32_t last_reinit = 0;
    static bool alive = false;
    if (recovered_out) *recovered_out = false;
    if ((uint32_t)(now - last) >= 100 || last == 0) {
        last = now;
        Wire1.beginTransmission(TORQVA_INA219_ADDR);
        if (Wire1.endTransmission() == 0) {
            if (!alive || !g_ina_ok) {
                if (g_ina.begin(&Wire1)) {
                    g_ina.setCalibration_32V_2A();
                    g_ina_ok = true;
                    if (recovered_out) *recovered_out = true;
                }
            }
            last_ok = now;
            alive = g_ina_ok;
        } else {
            if (last_ok != 0 && (uint32_t)(now - last_ok) >= 2000) {
                alive = false;
                g_ina_ok = false;
            }
            if (!alive && (uint32_t)(now - last_reinit) >= 2000) {
                last_reinit = now;
                if (g_ina.begin(&Wire1)) {
                    g_ina.setCalibration_32V_2A();
                    g_ina_ok = true;
                    last_ok = now;
                    alive = true;
                    if (recovered_out) *recovered_out = true;
                }
            }
        }
    }
    return alive;
}

// ---------- ADXL345 (I2C bus 0 on GPIO 16/17): FIFO stream at 400 Hz in its own task (sensors/adxl345_vib.cpp). The main loop only copies the newest results. ----------
static void read_accel(HalIn& in) {
    AccelSample s; uint32_t s_ms = 0; VibrationFeatures w;
    torqva_hw::vib_get(&s, &s_ms, &w);
    const bool fresh = s.valid && s_ms != 0 && (uint32_t)(in.now_ms - s_ms) < TORQVA_ACCEL_STALE_MS;
    in.acc_valid = fresh;
    in.acc_x_g = fresh ? s.x_g : 0.0f; in.acc_y_g = fresh ? s.y_g : 0.0f; in.acc_z_g = fresh ? s.z_g : 0.0f; in.acc_mag_g = fresh ? s.mag_g : 0.0f;   // zeros only when acc_valid is false: never shown
    if (w.valid && (uint32_t)(in.now_ms - w.ts_ms) > 3000u) { w.valid = false; w.quality = VIB_NO_DATA; }                                           // an old window is not current
    in.vib = w;
}

#if TORQVA_OLED
// ---------- OLED (software I2C, GPIO 4/5). Runs in the communications task, never in the control task: a software-I2C frame takes tens of ms. ----------
static U8G2_SH1106_128X64_NONAME_F_SW_I2C g_oled(U8G2_R0, torqva_pins::OLED_SCL, torqva_pins::OLED_SDA, U8X8_PIN_NONE);
static void oled_draw(const Device::DisplayInfo& d) {
    char l[40];
    g_oled.clearBuffer();
    g_oled.setFont(u8g2_font_5x8_tf);
    snprintf(l, sizeof(l), "TORQVA %s %s", d.state == SafetyState::EMERGENCY_STOP ? "TRIP" : (d.state == SafetyState::WARN ? "WARN" : "OK"), d.drive);
    g_oled.drawStr(0, 8, l);
    if (d.rpm_valid) snprintf(l, sizeof(l), "RPM:%.0f PWM:%.0f%%", d.rpm, d.duty_pct);
    else snprintf(l, sizeof(l), "RPM:n/a PWM:%.0f%%", d.duty_pct);
    g_oled.drawStr(0, 17, l);
    snprintf(l, sizeof(l), "T:%s V:%s I:%s",
             d.housing_valid ? "OK" : "n/a",
             d.voltage_valid ? "OK" : "n/a",
             d.current_valid ? "OK" : "n/a");
    if (d.housing_valid && d.current_valid && d.voltage_valid) {
        snprintf(l, sizeof(l), "T:%.1fC %.1fV %.2fA", d.housing_c, d.voltage_v, d.current_a);
    } else if (d.housing_valid) {
        snprintf(l, sizeof(l), "T:%.1fC I/V:n/a", d.housing_c);
    } else if (d.current_valid && d.voltage_valid) {
        snprintf(l, sizeof(l), "T:n/a %.1fV %.2fA", d.voltage_v, d.current_a);
    }
    g_oled.drawStr(0, 26, l);
    if (d.audio_valid && d.acc_valid) snprintf(l, sizeof(l), "Mic:%.1fdB |a|:%.2fg", d.dbfs, d.acc_mag_g);
    else if (d.audio_valid) snprintf(l, sizeof(l), "Mic:%.1fdBFS |a|:n/a", d.dbfs);
    else if (d.acc_valid) snprintf(l, sizeof(l), "Mic:n/a |a|:%.2fg", d.acc_mag_g);
    else snprintf(l, sizeof(l), "Mic:n/a |a|:n/a");
    g_oled.drawStr(0, 35, l);
    auto ch = [](uint8_t s) -> char { return s == 1 ? '+' : (s == 2 ? '!' : '-'); };
    snprintf(l, sizeof(l), "S H%c T%c A%c C%c M%c",
             ch(d.sensor_states[0]), ch(d.sensor_states[1]), ch(d.sensor_states[2]), ch(d.sensor_states[3]), ch(d.sensor_states[4]));
    g_oled.drawStr(0, 44, l);
    snprintf(l, sizeof(l), "RFID:%s WiFi:%s",
             d.rfid_health == 1 ? "OK" : (d.rfid_health == 2 ? "ERR" : "--"),
             d.wifi_ok ? "UP" : "OFF");
    g_oled.drawStr(0, 53, l);
    snprintf(l, sizeof(l), "Reason:%s", trip_reason_name(d.reason));
    g_oled.drawStr(0, 62, l);
}
#endif

static volatile uint8_t g_rfid_health_atomic = 0;
static volatile bool g_wifi_up_atomic = false;
static bool g_temp_seen = false, g_acc_seen = false, g_ina_seen = false;
static uint32_t g_last_drive_on_ms = 0;

static portMUX_TYPE g_keys_mux = portMUX_INITIALIZER_UNLOCKED;
static HalIn::RfidKeysInfo g_keys_snap;                       // copy of the RFID controller's key list for the control task (written by loop() under g_keys_mux)

static void read_inputs(HalIn& in) {
    memset(&in, 0, sizeof(in));
    in.now_ms = millis();
    bool ina_rec = false;
    static torqva::InaSampler s_ina(3);                              // sensors/ina_sampler.h: fresh / held (at most 2 cycles = 20 ms) / invalid; host-tested
    if (ina_alive(in.now_ms, &ina_rec) && g_ina_ok) {
        if (ina_rec) s_ina.reset();                                  // after an outage nothing old is held: invalid until a read succeeds
        const float scale = 0.1f / TORQVA_SHUNT_OHM;
        const float cur_ma = g_ina.getCurrent_mA();
        const bool cur_read_ok = g_ina.success();                  // a failed I2C read returns whatever was on the stack: never treat it as a measurement
        const float bus_v = g_ina.getBusVoltage_V();
        const bool bus_read_ok = g_ina.success();
        // One or two failed reads keep the previous post-median values (never reported as fresh), the third consecutive failure makes the signal invalid, and the SafetyMonitor's
        // own SENSOR_INVALID debounce (500 ms, reset by any valid sample) decides whether that stops a running drive. Limits are unchanged.
        const torqva::InaSample ina = s_ina.update(cur_read_ok && bus_read_ok, cur_ma * 0.001f * scale, bus_v);
        in.current_a = ina.current_a; in.voltage_v = ina.voltage_v;
        in.current_valid = ina.current_valid; in.voltage_valid = ina.voltage_valid;
    } else {
        in.current_a = 0; in.voltage_v = 0; in.current_valid = false; in.voltage_valid = false;
    }
    portENTER_CRITICAL(&g_temp_mux);
    in.housing_c = g_housing;  in.housing_valid = g_housing_ok && (uint32_t)(in.now_ms - g_housing_ms) < TORQVA_TEMP_STALE_MS;
    portEXIT_CRITICAL(&g_temp_mux);
    read_rpm(in);
    if (g_last_drive_on && in.rpm_valid && in.rpm > g_peak_driven_rpm) g_peak_driven_rpm = in.rpm;
    portENTER_CRITICAL(&g_keys_mux);
    in.rfid_keys = g_keys_snap;
    portEXIT_CRITICAL(&g_keys_mux);
    torqva_hw::vib_set_rpm(in.rpm, in.rpm_valid && in.pulse_recent);
    // total acceleration magnitude (NOT vibration RMS)
    in.vib_rms_g = 0; in.vib_valid = false;
#if TORQVA_OTA_LED_BENCH
    in.acc_valid = false;
    memset(&in.vib, 0, sizeof(in.vib));
    in.audio.valid = false;
    in.audio.dbfs = -120.0f;
    uint8_t st_mic = 0;
#else
    read_accel(in);
    uint8_t st_mic = 0;
    torqva_hw::mic_get_snapshot(&in.audio, &st_mic, in.now_ms);
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
    torqva_hw::edge_glue_set_context(in.rpm, in.rpm_valid);       // plain numbers handed over; the Edge AI result is reported only, never read by any control path
    torqva_hw::edge_glue_snapshot(&in.edge);
#endif
#endif
    if (in.housing_valid) g_temp_seen = true;
    if (in.acc_valid) g_acc_seen = true;
    if (in.current_valid && in.voltage_valid) g_ina_seen = true;

    // 5 sensor-health states: 0 = untested/off, 1 = OK, 2 = FAULT
    in.sensor_states[0] = in.pulse_recent ? 1u : ((g_last_drive_on && (uint32_t)(in.now_ms - g_last_drive_on_ms) > HALL_FAULT_MS) ? 2u : 0u);
    in.sensor_states[1] = in.housing_valid ? 1u : ((g_temp_seen || in.now_ms > 4000u) ? 2u : 0u);
    in.sensor_states[2] = in.acc_valid ? 1u : ((g_acc_seen || in.now_ms > 2000u) ? 2u : 0u);
    in.sensor_states[3] = (in.current_valid && in.voltage_valid) ? 1u : ((g_ina_seen || in.now_ms > 2000u) ? 2u : 0u);
    in.sensor_states[4] = st_mic;

    in.rfid_health = g_rfid_health_atomic;
    in.wifi_ok = g_wifi_up_atomic;
    in.button_pressed = (torqva_pins::LOCAL_RESET_BUTTON != torqva_pins::UNCONFIGURED && digitalRead(torqva_pins::LOCAL_RESET_BUTTON) == LOW)
        || (digitalRead(0) == LOW);
}

// ---------- device + tasks ----------
static Device* g_dev = nullptr;
static bool g_wdt_init_ok = false;     // esp_task_wdt_init() returned ESP_OK with OUR timeout (anything else leaves the interlocks refusing motor commands)
static SemaphoreHandle_t g_mu;
static torqva_hw::Rc522Driver g_rfid;
static RfidController g_rfid_ctrl(2000u);
static volatile bool g_rfid_save_failed = false;
// ---------- registered RFID keys: their own NVS namespace ("rfidkeys", entries k1..k8 = 16-hex hashes). Wi-Fi credentials, the authentication key and OTA state live in other
// namespaces and are never touched; removing a key also deletes the legacy "rfid_tag" entry when it holds the same hash (that one key only). ----------
static void rfid_keys_load() {
    Preferences p;
    if (!p.begin("rfidkeys", true)) return;
    for (int i = 1; i <= 8; i++) {
        char key[4], v[17] = {0};
        snprintf(key, sizeof(key), "k%d", i);
        p.getString(key, v, sizeof(v));                      // Preferences returns the length INCLUDING the terminator (17), so the length is checked by authorize_tag_hash instead
        if (v[0]) g_rfid_ctrl.authorize_tag_hash(v);
    }
    p.end();
}
static bool rfid_keys_save() {
    Preferences p;
    if (!p.begin("rfidkeys", false)) return false;
    bool ok = true;
    for (int i = 1; i <= 8; i++) {
        char key[4];
        snprintf(key, sizeof(key), "k%d", i);
        const char* h = g_rfid_ctrl.key_at((size_t)i - 1);
        if (*h) ok = ok && p.putString(key, h) == 16;
        else p.remove(key);
    }
    p.end();
    return ok;
}
static void rfid_legacy_remove(const char* hash16) {
    Preferences a;
    if (!a.begin("torqva", false)) return;
    char rtag[17] = {0};
    if (a.getString("rfid_tag", rtag, sizeof(rtag)) > 0 && strcmp(rtag, hash16) == 0) a.remove("rfid_tag");
    a.end();
}
static void rfid_keys_publish(uint32_t now) {
    HalIn::RfidKeysInfo k;
    memset(&k, 0, sizeof(k));
    k.n = (uint8_t)g_rfid_ctrl.allowlist_count();
    for (uint8_t i = 0; i < k.n && i < 8; i++) memcpy(k.hash[i], g_rfid_ctrl.key_at(i), 17);
    k.enrolling = g_rfid_ctrl.enrolling(now);
    k.save_failed = g_rfid_save_failed;
    k.left_s = (uint16_t)((g_rfid_ctrl.enroll_left_ms(now) + 999u) / 1000u);
    portENTER_CRITICAL(&g_keys_mux);
    g_keys_snap = k;
    portEXIT_CRITICAL(&g_keys_mux);
}

static void control_task(void*) {
    // Register THIS task with the task watchdog. If registration fails the device is told so and its start interlocks keep refusing motor commands.
    const bool wdt_ok = g_wdt_init_ok && (esp_task_wdt_add(nullptr) == ESP_OK);
    if (xSemaphoreTake(g_mu, portMAX_DELAY) == pdTRUE) { g_dev->set_watchdog_active(wdt_ok); xSemaphoreGive(g_mu); }
    TickType_t wake = xTaskGetTickCount();
    uint32_t prev_start_us = 0, prev_exec_us = 0;
    for (;;) {
        const uint32_t start_us = micros();
        HalIn in;
        read_inputs(in);
        in.loop_exec_us = prev_exec_us;                                   // diagnostics: execution time of the previous cycle
        in.loop_period_us = prev_start_us ? (uint32_t)(start_us - prev_start_us) : 0;
        prev_start_us = start_us;
        HalOut out;
        // Bounded wait: if the communications task holds the lock too long the outputs go OFF (fail-safe) and the watchdog is NOT fed, so a stuck lock ends in a reset.
        if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) != pdTRUE) {
            outputs_off();
            vTaskDelayUntil(&wake, pdMS_TO_TICKS(10));
            continue;
        }
        out = g_dev->step(in);
        const bool latched = g_dev->safety().state() == SafetyState::EMERGENCY_STOP;
        xSemaphoreGive(g_mu);
        if (out.driver_enable && !g_last_drive_on) {
            g_last_drive_on_ms = in.now_ms;
            g_ever_drove = true;
            g_coast_settled = false;
            g_peak_driven_rpm = 0.0f;
        } else if (!out.driver_enable && g_last_drive_on) {
            g_last_drive_off_ms = in.now_ms;
        }
        g_last_drive_on = out.driver_enable;
        apply(out);
        indicators(in, out, latched);
        prev_exec_us = (uint32_t)(micros() - start_us);
        if (wdt_ok) esp_task_wdt_reset();              // fed ONLY after a complete read -> decide -> apply iteration
        vTaskDelayUntil(&wake, pdMS_TO_TICKS(10));     // 100 Hz
    }
}

#if TORQVA_OLED
static void oled_task(void*);
#endif

void setup() {
    outputs_off();                                     // FIRST: motor off before anything can fail
    { const char* volatile keep = TORQVA_FW_ID; (void)keep; }  // takes its address so the linker keeps the identity string in the image
    pinMode(0, INPUT_PULLUP);
    if (torqva_pins::LOCAL_RESET_BUTTON != torqva_pins::UNCONFIGURED) pinMode(torqva_pins::LOCAL_RESET_BUTTON, INPUT_PULLUP);
    // A stalled or absent USB host must never block anything: usb_out drops lines instead of waiting. (1.1.1 used Serial.setTxTimeoutMs(0) here, which
    // in arduino-esp32 2.0.17 makes HWCDC::write wait FOREVER while the cable is plugged in and no host reads - see usb_out.cpp.)
    Serial.setRxBufferSize(2048);
    usb_out_begin(115200);
    g_pwm_ok = pwm_begin();
    pwm_write(0);
#if TORQVA_OTA_LED_BENCH
    // Bench: no sensor bus, no Hall interrupt, no driver. Only the LED pin is configured (starts LOW). g_ina_ok stays false.
    pinMode(torqva_pins::OLED_SCL, OUTPUT); digitalWrite(torqva_pins::OLED_SCL, LOW);
#else
    {
        const int leds[5] = {LED_MOTOR, LED_TEMP, LED_ACCEL, LED_INA, LED_MIC};
        for (int i = 0; i < 5; i++) {
            if (leds[i] != UNCONFIGURED) { digitalWrite(leds[i], HIGH); delay(120); digitalWrite(leds[i], LOW); }
        }
    }
    Wire1.begin(torqva_pins::INA_SDA, torqva_pins::INA_SCL);          // INA219 bus
    Wire1.setClock(400000);
    Wire1.setTimeOut(10);
    Wire.begin(torqva_pins::ADXL_SDA, torqva_pins::ADXL_SCL);         // ADXL345 bus (separate from the INA219 bus)
    Wire.setTimeOut(20);
    torqva_hw::vib_start(torqva_pins::ADXL_SDA, torqva_pins::ADXL_SCL);       // configures 400 Hz + FIFO and starts the acquisition task
    g_ina_ok = g_ina.begin(&Wire1);
    if (!g_ina_ok) { delay(20); Wire1.begin(torqva_pins::INA_SDA, torqva_pins::INA_SCL); g_ina_ok = g_ina.begin(&Wire1); }
    if (g_ina_ok) g_ina.setCalibration_32V_2A();
    g_ds.begin();
    if (g_ds.getDeviceCount() == 0) { delay(20); g_ds.begin(); }
    g_have_housing_addr = g_ds.getAddress(g_housing_addr, 0);
    g_ds.setWaitForConversion(false);
    g_ds.requestTemperatures();
    pinMode(torqva_pins::HALL_INPUT, INPUT_PULLUP);
    g_hall_timer = timerBegin(0, 80, true); // 1 MHz tick
    if (g_hall_timer != nullptr) {
        timerAttachInterrupt(g_hall_timer, &hall_timer_isr, true);
        timerAlarmWrite(g_hall_timer, 41u, true); // 41 us integrator sampling
        timerAlarmEnable(g_hall_timer);
    }
    g_rfid.begin(torqva_pins::RFID_SCK, torqva_pins::RFID_MISO, torqva_pins::RFID_MOSI, torqva_pins::RFID_SS, torqva_pins::RFID_RST);
    g_rfid_ctrl.update_reader_probe(g_rfid.probe(), millis());
    g_rfid_health_atomic = (uint8_t)g_rfid_ctrl.health();
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
    torqva_hw::edge_glue_begin();
#endif
    torqva_hw::mic_start_task(torqva_pins::MIC_BCLK, torqva_pins::MIC_WS, torqva_pins::MIC_DIN, MIC_SAMPLE_RATE_HZ, MIC_WINDOW_SAMPLES);
#endif

    DeviceConfig cfg = {};
    cfg.fw_version = TORQVA_FW_VERSION;
    {   // build identity independent of the version string: the running image's own ELF SHA-256 (prefix) plus a source fingerprint stamped by tools/src_hash.py
        static char elf[17] = {0};
        esp_ota_get_app_elf_sha256(elf, sizeof(elf));
        cfg.build_elf_sha = elf;
        cfg.build_stamp = __DATE__ " " __TIME__;
#ifdef TORQVA_SRC_HASH
        cfg.src_hash = TORQVA_SRC_HASH;
#else
        cfg.src_hash = "unstamped";
#endif
    }
    cfg.wiring_id = TORQVA_WIRING_ID;
    cfg.mode = "HW";
    {
        Preferences auth;
        if (auth.begin("torqva", true)) {
            cfg.auth_enabled = auth.getBytesLength("authkey") == sizeof(cfg.auth_key)
                && auth.getBytes("authkey", cfg.auth_key, sizeof(cfg.auth_key)) == sizeof(cfg.auth_key);
            char rtag[17] = {0};
            if (auth.getString("rfid_tag", rtag, sizeof(rtag)) > 0) {
                g_rfid_ctrl.authorize_tag_hash(rtag);          // legacy single-tag entry (kept: nothing provisioned earlier is lost)
            }
            auth.end();
        }
        rfid_keys_load();
    }
#if defined(TORQVA_CONTROL_ENABLED) && TORQVA_CONTROL_ENABLED
    cfg.control_enabled = true;
#else
    cfg.control_enabled = false;
#endif
    // Closed-loop Feedforward + pulse-gated PI speed controller using Hall RPM feedback and INA219 voltage compensation.
    // FF operating points (nominal 12.0 V) anchored directly from today's physical RIG-1 sweep (ctl_20261201, 1182-1908 RPM)
    // with linear continuation to 2400/3000 RPM and 50% PI trim headroom so closed-loop tracks full 1200-3000 RPM cleanly.
    cfg.kp = 0.008f; cfg.ki = 0.024f;
    cfg.closed_loop.ff_enabled = !TORQVA_OTA_LED_BENCH;
    cfg.closed_loop.v_nom_v = 12.0f;
    cfg.closed_loop.v_comp_min_v = 6.0f;
    cfg.closed_loop.v_comp_scale_min = 0.45f;
    cfg.closed_loop.v_comp_scale_max = 1.6f;
    cfg.closed_loop.pulse_gated_pi = !TORQVA_OTA_LED_BENCH;
    cfg.closed_loop.max_pulse_dt_s = 0.35f;
    cfg.closed_loop.deadband_rpm = 25.0f;
    cfg.closed_loop.deadband_hyst_rpm = 15.0f;
    // Proportional deadband (0.4% clamped [3, 12] RPM) keeps steady-state error inside +-1..2% from 500 to 3000 RPM.
    cfg.closed_loop.deadband_pct = 0.004f;
    cfg.closed_loop.deadband_min_rpm = 3.0f;
    cfg.closed_loop.deadband_max_rpm = 12.0f;
    cfg.closed_loop.deadband_hyst_frac = 0.5f;
    cfg.closed_loop.gain_scale_by_voltage = true;
    cfg.closed_loop.max_pi_trim_pct = 50.0f;
    cfg.closed_loop.startup_no_pulse_s = 0.25f;
    cfg.closed_loop.ff_count = 6;
    cfg.closed_loop.ff_table[0] = {1182.0f, 34.13f};
    cfg.closed_loop.ff_table[1] = {1514.0f, 42.89f};
    cfg.closed_loop.ff_table[2] = {1802.0f, 55.27f};
    cfg.closed_loop.ff_table[3] = {1908.0f, 58.81f};
    cfg.closed_loop.ff_table[4] = {2400.0f, 75.50f};
    cfg.closed_loop.ff_table[5] = {3000.0f, 95.50f};
    // Separate PROVISIONAL 20 V FF profile (scaled 12/20 from validated 12 V points; NOT declared calibrated until physical 20 V sweeps verify).
    cfg.closed_loop.ff_20v_enabled = !TORQVA_OTA_LED_BENCH;
    cfg.closed_loop.v_profile_switch_v = 16.5f;
    cfg.closed_loop.v_nom_20v = 20.0f;
    cfg.closed_loop.ff_20v_count = 7;
    cfg.closed_loop.ff_20v_table[0] = {500.0f, 9.00f};
    cfg.closed_loop.ff_20v_table[1] = {1000.0f, 17.32f};
    cfg.closed_loop.ff_20v_table[2] = {1182.0f, 20.48f};
    cfg.closed_loop.ff_20v_table[3] = {1514.0f, 25.73f};
    cfg.closed_loop.ff_20v_table[4] = {1802.0f, 33.16f};
    cfg.closed_loop.ff_20v_table[5] = {2400.0f, 45.30f};
    cfg.closed_loop.ff_20v_table[6] = {3000.0f, 57.30f};
    cfg.device_id = TORQVA_DEVICE_ID;
    cfg.rand32 = []() -> uint32_t { return esp_random(); };
    cfg.persist_cfg = [](const RuntimeLimits& r) {
        Preferences p;
        if (p.begin("torqva", false)) { p.putBytes("cfg", &r, sizeof(r)); p.end(); }
    };
#if TORQVA_OTA_LED_BENCH
    cfg.accel_supported = false;
    cfg.vib_supported = false;
    cfg.audio_supported = false;
    cfg.ext_hw_supported = false;
    cfg.ota_led_bench = true;
#else
    cfg.accel_supported = true;
    cfg.vib_supported = true;
    cfg.audio_supported = true;
    cfg.ext_hw_supported = true;
    cfg.hw_caps_mask = 0x00FFu;
    cfg.nominal_max_rpm = OPERATING_RPM_MAX;
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
    cfg.edge_supported = true;
    cfg.audio_spec_supported = true;                              // "asp" acoustic spectrum frame (backend must parse it before this profile is deployed)
    cfg.capture_supported = true;                                 // bounded raw capture: armed only by an authenticated host request, never continuous
    cfg.cap_start = torqva_hw::edge_glue_capture_start;
    cfg.cap_stop = torqva_hw::edge_glue_capture_stop;
    cfg.cap_next_line = torqva_hw::edge_glue_capture_next_line;
#endif
#endif
    // Direct operator mode removes AI/diagnostic/workflow approval only. Motion still needs an authenticated session/MAC, confirmed limits, fresh essential feedback,
    // a present supply and heartbeat. Protective trips latch until an explicit authenticated clear after the measured condition is safe.
    apply_build_policy(cfg, TORQVA_OTA_LED_BENCH);
    cfg.on_sys_cmd = [](const char* cmd, void*) {
        if (!cmd) return;
        if (strcmp(cmd, "restart") == 0) {
            outputs_off();
            wifi_log("WARN", "Remote restart command accepted");
            delay(300);
            ESP.restart();
        } else if (strcmp(cmd, "ota_rollback") == 0) {
            outputs_off();
            if (ota_rollback_partition()) {
                wifi_log("WARN", "OTA rollback slot selected; restarting");
                delay(300);
                ESP.restart();
            } else {
                wifi_log("ERROR", "No valid inactive OTA slot for rollback");
            }
        }
    };
    cfg.on_wifi_cfg = [](const char* ssid, const char* pass, const char* base, void*) {
        if (ota_update_wifi_config(String(ssid ? ssid : ""), String(pass ? pass : ""), String(base ? base : ""))) {
            wifi_log("INFO", "Wi-Fi configuration updated in NVS; reconnecting");
            wifi_link_reconnect();
        } else {
            wifi_log("ERROR", "Failed to save Wi-Fi configuration");
        }
    };
#if defined(TORQVA_WIFI_LINK) && TORQVA_WIFI_LINK
    // Staged network changes (wifi_trial.h): the working network in NVS is not overwritten until the host commits over the NEW network. They change no motor behaviour.
    cfg.wifi_stage_supported = true;
    cfg.on_wifi_stage = [](const char* ssid, const char* pass, const char* base, uint32_t trial_s, void*) -> bool {
        if (!ota_wifi_stage(String(ssid ? ssid : ""), String(pass ? pass : ""), String(base ? base : ""), trial_s)) return false;
        wifi_log("WARN", "Wi-Fi trial started; the previous network returns unless the host commits");
        wifi_link_reconnect();
        return true;
    };
    cfg.on_wifi_commit = [](void*) -> bool {
        if (!ota_wifi_commit()) return false;
        wifi_log("INFO", "Wi-Fi configuration committed");
        return true;
    };
    cfg.on_wifi_scan = [](void*) -> bool { return wifi_scan_start(); };
#endif
    ota_platform_capability(cfg);                      // OTA partitions, compiled-in signing key and NVS provisioning decide whether this boot can update at all
    Limits lim = default_limits();
#if !TORQVA_OTA_LED_BENCH
    // Genuine independent protections for RS-775 + INA219 + DS18B20 without artificial workflow blockers:
    //  - Two-tier operating range: 0-2400 RPM regular, 2400-3000 RPM extended (Hall still measures up to 30k RPM for overspeed detection)
    //  - 0-70% smooth ramped duty (EFFECTIVE_PWM_LIMIT_PCT, enforced from boot; 80-100% remains a post-qualification candidate)
    //  - 25.5 V upper supply trip: 0.5 V below the INA219's 26 V absolute maximum (its own gain/offset error is about 0.5 %). The compiled lower bound is 0.0 V: the operator-approved
    //    minimum (always above 0 V) arrives with the runtime configuration or its stored copy. This is a SOFTWARE trip only; it does
    //    not protect the INA219 from transients faster than the control loop, which needs the independent hardware protection described in docs/reports/INA219_SUPPLY_PROTECTION.md
    lim.regular_max_rpm = REGULAR_RPM_MAX;
    lim.extended_max_rpm = EXTENDED_RPM_MAX;
    lim.max_rpm = OPERATING_RPM_MAX;
    lim.max_duty_pct = 100.0f;      // fully direct mode: 0-100% PWM allowed
    lim.ramp_pct_per_s = 300.0f;
    lim.volt_min_v = 0.0f;
    lim.volt_max_v = 25.5f;
    lim.current_stop_a = 4.0f;
    lim.current_stop_ms = 2000;
    lim.current_inst_a = 6.0f;
    lim.temp_warn_c = 50.0f;
    lim.temp_stop_c = 60.0f;
    lim.rpm_loss_duty_pct = 15.0f;
    lim.rpm_loss_ms = HALL_FAULT_MS;
    lim.heartbeat_timeout_ms = 2000;
#endif
    g_dev = new Device(lim, cfg);
    g_mu = xSemaphoreCreateMutex();
    {
        Preferences p;
        RuntimeLimits r;
        if (p.begin("torqva", true)) {
            if (p.getBytes("cfg", &r, sizeof(r)) == sizeof(r)) g_dev->restore_runtime_limits(r);
            p.end();
        }
    }
    // Task watchdog (Arduino-ESP32 2.x / IDF 4.4 API). Panic = reset on expiry. The control task registers itself in control_task().
    g_wdt_init_ok = (esp_task_wdt_init(TORQVA_WDT_TIMEOUT_S, true) == ESP_OK);
    if (!g_wdt_init_ok) usb_out_line("{\"t\":\"warn\",\"msg\":\"task watchdog init failed\"}");

    xTaskCreatePinnedToCore(control_task, "control", 6144, nullptr, configMAX_PRIORITIES - 2, nullptr, 1);
#if !TORQVA_OTA_LED_BENCH
    xTaskCreatePinnedToCore(temp_task, "temp", 3072, nullptr, 1, nullptr, 0);   // Core 0: isolates OneWire critical sections from Core 1 Hall ISR & control task
#endif
    // Over-the-air update: its own task (Wi-Fi + TLS on the other core, lower priority). It never touches a motor output; the Device refuses motion while it runs
    // and while a new image is unconfirmed, and the first-boot self-test decides whether the new image is kept.
#if TORQVA_OLED
    xTaskCreatePinnedToCore(oled_task, "oled", 4096, nullptr, 1, nullptr, 1);   // not on the core that runs Wi-Fi, TLS and the link task
#endif
    wifi_link_start(g_dev, g_mu);                      // no-op unless TORQVA_WIFI_LINK and the network is provisioned; the device connects out only
    ota_platform_start(g_dev, g_mu, g_ina_ok, TORQVA_OTA_LED_BENCH ? false : g_ds.getDeviceCount() > 0, cfg.auth_enabled && strcmp(TORQVA_DEVICE_ID, "UNPROVISIONED") != 0, outputs_off);
}

#if TORQVA_OLED
// The OLED is driven by bit-banged (software) I2C: one full redraw blocks its caller for ~600 ms. It used to run inside loop(), which stopped draining the
// telemetry queue for that long and dropped about half of the device's frames. It now has its own low-priority task; loop() never waits for the display.
static void oled_task(void*) {
    g_oled.begin();
    for (;;) {
        Device::DisplayInfo di;
        bool ok = false;
        if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { g_dev->display_info(&di, millis()); xSemaphoreGive(g_mu); ok = true; }
        if (ok) {
            oled_draw(di);
            for (uint8_t row = 0; row < 8; row++) {                     // 8 tile rows of ~75 ms each, yielding in between so no task is ever held for long
                g_oled.updateDisplayArea(0, row, 16, 1);
                vTaskDelay(pdMS_TO_TICKS(10));
            }
        }
        vTaskDelay(pdMS_TO_TICKS(500));
    }
}
#endif

void loop() {
    // Communications on the Arduino loop task (core 1 by default; control task has higher priority).
    static char line[512];
    static size_t n = 0;
    static bool discarding = false;                    // set after an oversized line: skip everything up to the next newline
    while (Serial.available()) {
        const char c = (char)Serial.read();
        if (c == '\n') {
            line[n] = 0;
            if (n > 0 && !discarding) {
                xSemaphoreTake(g_mu, portMAX_DELAY);
                g_dev->on_line(line, millis());
                xSemaphoreGive(g_mu);
            }
            n = 0; discarding = false;
        } else if (c != '\r') {
            if (n < sizeof(line) - 1) line[n++] = c; else { n = 0; discarding = true; }   // overlong line: drop it AND its remainder
        }
    }
    wifi_scan_poll();                                  // emits a finished scan's results (no-op without Wi-Fi or without a scan); never waits
    wifi_link_poll();                                  // network info + link measurements every 5 s (no-op without the Wi-Fi link); never waits
    ota_wifi_trial_tick(millis());                     // a staged network that was never committed is dropped here, and the previous one is used again
    g_wifi_up_atomic = wifi_link_up();
#if !TORQVA_OTA_LED_BENCH
    {
        static uint32_t last_bus_retry = 0;
        static uint32_t last_rfid_poll = 0;
        const uint32_t now_l = millis();
        if ((uint32_t)(now_l - last_bus_retry) >= 5000u) {
            last_bus_retry = now_l;
            bool detected = g_rfid.probe();
            if (!detected) {
                g_rfid.reinit();
                detected = g_rfid.probe();
            }
            if (g_rfid_ctrl.update_reader_probe(detected, now_l)) {
                g_rfid_health_atomic = (uint8_t)g_rfid_ctrl.health();
                if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) {
                    g_dev->report_rfid_health(g_rfid_health_atomic, now_l);
                    xSemaphoreGive(g_mu);
                }
            }
        }
        // One reader poll every 60 ms. Presence is tracked on EVERY poll (card seen or not) so one presentation gives exactly one action, and a card left on the
        // reader, or lying on it at boot or after the reader recovered, never acts. An action that finds the device lock busy is kept and retried: a STOP is
        // never lost because the control task happened to hold the lock at that moment.
        static bool rfid_pending = false;
        static uint8_t rfid_uid[10] = {0};
        static uint8_t rfid_uid_len = 0;
        static uint32_t rfid_pending_since = 0;
        if (g_rfid_ctrl.health() == RFID_OK && (uint32_t)(now_l - last_rfid_poll) >= 60u) {
            last_rfid_poll = now_l;
            uint8_t uid[10] = {0};
            uint8_t uid_len = 0;
            const bool present = g_rfid.pollCard(uid, &uid_len);
            if (g_rfid_ctrl.poll_presence(present, uid, uid_len, now_l)) {
                memcpy(rfid_uid, uid, sizeof(rfid_uid));
                rfid_uid_len = uid_len;
                rfid_pending = true;
                rfid_pending_since = now_l;
            }
        }
        if (rfid_pending) {
            if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(20)) == pdTRUE) {
                const bool running = (g_dev->drive().mode() != DriveMode::IDLE);
                const bool latched = (g_dev->safety().state() == SafetyState::EMERGENCY_STOP);
                const bool ota_on = g_dev->ota_active();
                const RfidEvent ev = g_rfid_ctrl.on_card_tap(rfid_uid, rfid_uid_len, running, latched, ota_on, now_l);
                g_dev->submit_rfid_tap(ev, RFID_DEFAULT_TARGET_RPM);
                xSemaphoreGive(g_mu);
                rfid_pending = false;
            } else if ((uint32_t)(now_l - rfid_pending_since) > 3000u) {
                rfid_pending = false;                       // stale presentation: the operator will present the key again
            }
        }
        {   // key management requested by authenticated commands (enrol / cancel / remove); none of it touches the motor
            uint8_t kind = 0; float arg = 0; bool got = false;
            if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { got = g_dev->take_rfid_request(&kind, &arg); xSemaphoreGive(g_mu); }
            if (got) {
                if (kind == 1) g_rfid_ctrl.begin_enrollment((uint32_t)(arg * 1000.0f), now_l);
                else if (kind == 2) g_rfid_ctrl.cancel_enrollment();
                else if (kind == 3) {
                    if (arg < 0.5f) {
                        for (size_t i = 0; i < g_rfid_ctrl.allowlist_count(); i++) rfid_legacy_remove(g_rfid_ctrl.key_at(i));
                        g_rfid_ctrl.remove_all();
                    } else {
                        char hh[17] = {0};
                        strncpy(hh, g_rfid_ctrl.key_at((size_t)arg - 1), 16);
                        if (g_rfid_ctrl.remove_slot((size_t)arg) && hh[0]) rfid_legacy_remove(hh);
                    }
                }
            }
            if (g_rfid_ctrl.take_keys_dirty()) g_rfid_save_failed = !rfid_keys_save();       // reported in the keys frame ("sv":0) so the operator sees that it did not persist
            rfid_keys_publish(now_l);
        }
    }
#endif
    {
        static uint32_t last_wifi_state = 0;
        if ((uint32_t)(millis() - last_wifi_state) >= 500) {
            last_wifi_state = millis();
            bool trial = false; uint32_t left = 0; String act;
            ota_wifi_state(&trial, &left, &act, millis());
            if (xSemaphoreTake(g_mu, pdMS_TO_TICKS(5)) == pdTRUE) { g_dev->set_wifi_state(trial, left, act.c_str()); xSemaphoreGive(g_mu); }
        }
    }
    char out[320];
    for (int i = 0; i < 8; i++) {
        bool got;
        xSemaphoreTake(g_mu, portMAX_DELAY);
        got = g_dev->pop_line(out, sizeof(out));
        xSemaphoreGive(g_mu);
        if (!got) break;
        wifi_link_send(out);                           // the Wi-Fi link first (no-op in builds without it; never waits: a full queue drops and counts)
        usb_out_line(out);                             // USB serial (diagnostics, recovery, and the link when no Wi-Fi link exists): never waits on the host
    }
    delay(2);
}
