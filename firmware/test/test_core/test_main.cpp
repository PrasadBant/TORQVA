#include <unity.h>
#include <math.h>
#include "safety/safety.h"
#include "control/control.h"
#include "control/commands.h"
#include "control/testexec.h"
#include "safety/interlock.h"
#include "drivers/pinmap.h"
#include "drivers/adxl345.h"
#include "shared/sha256.h"
#include "communication/auth.h"
#include "sensors/sample_guard.h"
#include <string.h>
#include <stdio.h>
#include <string.h>
#include <stdio.h>

using namespace torqva;

static SafetyInputs healthy(uint32_t now) {
    SafetyInputs in;
    in.now_ms = now;
    in.current_a = 1.0f;  in.current_valid = true;
    in.voltage_v = 24.0f; in.voltage_valid = true;
    in.housing_c = 30.0f; in.housing_valid = true;
    in.rpm = 1000.0f;     in.rpm_valid = true;
    in.rpm_pulse_seen_recently = true;
    in.vib_rms_g = 0.1f;  in.vib_valid = true;
    in.duty_pct = 40.0f;
    in.hardware_control_mode = false;
    in.drive_active = false;
    return in;
}

void setUp() {}
void tearDown() {}

// ---------------- Safety ----------------
void test_healthy_is_ok() {
    SafetyMonitor m(default_limits());
    SafetyOutput o = m.update(healthy(0));
    TEST_ASSERT_TRUE(o.drive_allowed);
    TEST_ASSERT_EQUAL(SafetyState::OK, o.state);
}

void test_instant_overcurrent_trips_immediately() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.current_a = 5.5f;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_INSTANT, o.reason);
}

void test_sustained_overcurrent_needs_2s() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.current_a = 4.2f;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.now_ms = 1999;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.now_ms = 2000;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_SUSTAINED, o.reason);
}

void test_overcurrent_timer_resets_on_dip() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.current_a = 4.2f;
    m.update(in);
    in.now_ms = 1500; in.current_a = 3.0f; m.update(in);
    in.now_ms = 2500; in.current_a = 4.2f; m.update(in);
    in.now_ms = 4000;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);   // only 1.5 s into new excursion
}

void test_temperature_warn_and_stop() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.housing_c = 55.0f;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_EQUAL(SafetyState::WARN, o.state);
    TEST_ASSERT_TRUE(o.drive_allowed);
    in.housing_c = 60.5f;
    o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::TEMP_STOP, o.reason);
}

// An absent motor supply (a valid ~0 V measurement) must not latch an emergency stop while the drive is idle; it must still refuse motion, and it must trip while driving.
void test_absent_supply_while_idle_is_not_a_latched_fault_but_blocks_motion_and_trips_while_driving() {
    SafetyMonitor idle(default_limits());
    SafetyInputs in = healthy(0); in.voltage_v = 0.0f; in.duty_pct = 0.0f;
    for (uint32_t t = 0; t < 3000; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(idle.update(in).drive_allowed); }      // far longer than sensor_invalid_ms
    TEST_ASSERT_EQUAL(SafetyState::OK, idle.state());
    SafetyMonitor low(default_limits());
    in = healthy(0); in.voltage_v = 6.0f; in.duty_pct = 0.0f;                                                        // a present-but-low supply at idle (ramping up / turned down) never latches
    for (uint32_t t = 0; t < 1000; t += 10) { in.now_ms = t; { SafetyOutput o = low.update(in); TEST_ASSERT_EQUAL(TripReason::NONE, o.reason); TEST_ASSERT_EQUAL(SafetyState::WARN, o.state); } }
    in.voltage_v = 24.0f; in.now_ms = 1010; TEST_ASSERT_EQUAL(SafetyState::OK, low.update(in).state);                   // and the warning clears by itself when the supply recovers
    SafetyMonitor drv(default_limits());
    in = healthy(0); in.voltage_v = 0.0f; in.duty_pct = 20.0f;                                                       // driving with no supply reading is a fault
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_LOW, drv.update(in).reason);
    SafetyMonitor dead(default_limits());
    in = healthy(0); in.duty_pct = 0.0f; dead.update(in);                                                            // the INA219 answered once ...
    in.voltage_valid = false;                                                                                        // ... then stops answering while IDLE: a recoverable WARN, never a latch
    for (uint32_t t = 10; t <= 3000; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(dead.update(in).drive_allowed); }
    TEST_ASSERT_EQUAL(SafetyState::WARN, dead.state());
    in.voltage_valid = true; in.now_ms = 3010; dead.update(in);                                                      // it answers again: the warning clears by itself
    TEST_ASSERT_EQUAL(SafetyState::OK, dead.state());
    SafetyMonitor run(default_limits());
    in = healthy(0); in.duty_pct = 20.0f; in.drive_active = true; in.voltage_valid = false;                           // while DRIVING the same loss stops and latches
    for (uint32_t t = 0; t <= 1000; t += 10) { in.now_ms = t; run.update(in); }
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, run.reason());
}

// The heartbeat dead-man applies while DRIVING; an idle device with no host yet (or a restarted host) is not a fault, otherwise every boot with control compiled in would latch.
void test_heartbeat_dead_man_applies_while_driving_not_while_idle() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.hardware_control_mode = true; in.duty_pct = 0.0f;
    for (uint32_t t = 0; t <= 10000; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }
    in.duty_pct = 20.0f; in.now_ms = 10010;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);                                  // the timer starts when driving starts
    in.now_ms = 10010 + 2100;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed); TEST_ASSERT_EQUAL(TripReason::HEARTBEAT_LOST, o.reason);
    SafetyMonitor f(default_limits());
    in = healthy(0); in.hardware_control_mode = true; f.heartbeat(0); f.forget_heartbeat();           // a session end forgets the heartbeat; it never clears a trip
    in.now_ms = 5000; TEST_ASSERT_TRUE(f.update(in).drive_allowed);
}

void test_voltage_window() {
    SafetyMonitor lo(default_limits());
    SafetyInputs in = healthy(0); in.voltage_v = 19.9f;
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_LOW, lo.update(in).reason);
    SafetyMonitor hi(default_limits());
    in.voltage_v = 25.6f;
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_HIGH, hi.update(in).reason);
}

void test_rpm_loss_when_driving_without_pulses() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.rpm_pulse_seen_recently = false; in.duty_pct = 40.0f;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.now_ms = 1000;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::RPM_LOSS, o.reason);
}

void test_no_rpm_loss_when_idle() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.rpm_pulse_seen_recently = false; in.duty_pct = 0.0f;
    in.now_ms = 5000;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
}

void test_critical_sensor_invalid_trips_after_500ms() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.current_valid = false;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.now_ms = 499;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.now_ms = 500;
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, m.update(in).reason);
}

// A NaN / infinite value flagged "valid" must be treated as invalid (it compares false against every limit, so it would otherwise read as healthy).
void test_non_finite_critical_signal_is_invalid_and_trips_after_500ms() {
    const float bad[] = {(float)NAN, (float)INFINITY, (float)-INFINITY};
    for (float v : bad) {
        for (int sig = 0; sig < 4; sig++) {
            if (sig == 2) {                                         // housing temperature is not essential feedback: NaN is a recoverable warning, never a latch
                SafetyMonitor h(default_limits()); SafetyInputs hi = healthy(0); hi.housing_c = v;
                for (uint32_t t = 0; t <= 5000; t += 10) { hi.now_ms = t; TEST_ASSERT_TRUE(h.update(hi).drive_allowed); }
                TEST_ASSERT_EQUAL(SafetyState::WARN, h.state());
                continue;
            }
            SafetyMonitor m(default_limits());
            SafetyInputs in = healthy(0);
            if (sig == 0) in.current_a = v; else if (sig == 1) in.voltage_v = v; else if (sig == 2) in.housing_c = v; else in.rpm = v;
            TEST_ASSERT_TRUE(m.update(in).drive_allowed);          // the 500 ms debounce applies, as for any invalid signal
            const uint32_t lim = sig == 3 ? kRpmInvalidMs : 500u;     // Hall-only invalidity has the longer debounce (one 1 s noise hold is not a trip)
            in.now_ms = lim - 1;
            TEST_ASSERT_TRUE(m.update(in).drive_allowed);
            in.now_ms = lim;
            SafetyOutput o = m.update(in);
            TEST_ASSERT_FALSE(o.drive_allowed);
            TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, o.reason);
        }
    }
}

void test_non_finite_non_critical_signal_does_not_trip_and_cannot_mask_a_real_limit() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.vib_rms_g = NAN;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);                  // vibration is not a critical signals
    in.now_ms = 10; in.housing_c = 65.0f;                          // a finite over-temperature is still caught
    TEST_ASSERT_EQUAL(TripReason::TEMP_STOP, m.update(in).reason);
    SafetyMonitor m2(default_limits());
    SafetyInputs in2 = healthy(0); in2.voltage_v = NAN; in2.current_a = 5.5f;   // NaN voltage must not hide an instantaneous over-current
    TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_INSTANT, m2.update(in2).reason);
}

// ---------------- Start interlock (pure logic) ----------------
static StartInterlockInputs all_ok() {
    StartInterlockInputs i = {};
    i.initialized = i.transport_secured = i.session_active = i.watchdog_active = true;
    i.safety_state = SafetyState::OK;
    i.rpm_valid = i.current_valid = i.voltage_valid = i.supply_present = i.telemetry_fresh = i.link_ok = true;
    return i;
}
void test_interlock_permits_only_when_everything_is_verified() {
    TEST_ASSERT_NULL(start_interlock_reason(all_ok()));
}
void test_interlock_blocks_each_unverified_condition_with_its_own_reason() {
    StartInterlockInputs i;
    i = all_ok(); i.initialized = false;            TEST_ASSERT_EQUAL_STRING("NOT_INITIALIZED", start_interlock_reason(i));
    i = all_ok(); i.transport_secured = false;     TEST_ASSERT_EQUAL_STRING("TRANSPORT_NOT_SECURED", start_interlock_reason(i));
    i = all_ok(); i.session_active = false;        TEST_ASSERT_EQUAL_STRING("NO_SECURE_SESSION", start_interlock_reason(i));
    i = all_ok(); i.watchdog_active = false;        TEST_ASSERT_EQUAL_STRING("WATCHDOG_NOT_ACTIVE", start_interlock_reason(i));
    i = all_ok(); i.safety_state = SafetyState::WARN;            TEST_ASSERT_NULL(start_interlock_reason(i));   // a recoverable warning never blocks a start
    i = all_ok(); i.safety_state = SafetyState::EMERGENCY_STOP;  TEST_ASSERT_EQUAL_STRING("PROTECTIVE_TRIP_LATCHED", start_interlock_reason(i));
    i = all_ok(); i.rpm_valid = false;              TEST_ASSERT_EQUAL_STRING("RPM_FEEDBACK_INVALID", start_interlock_reason(i));
    i = all_ok(); i.current_valid = false;          TEST_ASSERT_EQUAL_STRING("CURRENT_FEEDBACK_INVALID", start_interlock_reason(i));
    i = all_ok(); i.voltage_valid = false;          TEST_ASSERT_EQUAL_STRING("VOLTAGE_FEEDBACK_INVALID", start_interlock_reason(i));
    i = all_ok(); i.supply_present = false;         TEST_ASSERT_EQUAL_STRING("SUPPLY_NOT_PRESENT", start_interlock_reason(i));
    i = all_ok(); i.telemetry_fresh = false;        TEST_ASSERT_EQUAL_STRING("TELEMETRY_STALE", start_interlock_reason(i));
    i = all_ok(); i.link_ok = false;                TEST_ASSERT_EQUAL_STRING("NO_HEARTBEAT", start_interlock_reason(i));
    StartInterlockInputs z = {};                    // an all-zero (unverified) input must never permit a start
    TEST_ASSERT_NOT_NULL(start_interlock_reason(z));
}

// Housing temperature is not essential feedback: its loss is a recoverable WARN (idle or driving) and never latches; over-temperature still trips while it reads.
void test_housing_probe_loss_is_a_recoverable_warning_not_a_latch() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.housing_valid = false; in.duty_pct = 20.0f; in.drive_active = true;
    for (uint32_t t = 0; t <= 20000; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }
    TEST_ASSERT_EQUAL(SafetyState::WARN, m.state());
    in.housing_valid = true; in.now_ms = 20010; TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    TEST_ASSERT_EQUAL(SafetyState::OK, m.state());
    in.housing_c = 65.0f; in.now_ms = 20020; TEST_ASSERT_EQUAL(TripReason::TEMP_STOP, m.update(in).reason);
}

// Thermal backstop: the probe invalid CONTINUOUSLY for kHousingLostMs while driving latches TEMP_SENSOR_LOST; a recovered probe restarts the count; idle never latches.
void test_housing_probe_lost_for_30_s_while_driving_latches_temp_sensor_lost() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.housing_valid = false; in.duty_pct = 20.0f; in.drive_active = true;
    for (uint32_t t = 0; t < kHousingLostMs; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }
    in.housing_valid = true; in.now_ms = kHousingLostMs; TEST_ASSERT_TRUE(m.update(in).drive_allowed);              // recovered just in time: the count restarts
    in.housing_valid = false;
    for (uint32_t t = kHousingLostMs + 10; t < 2 * kHousingLostMs; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }
    in.now_ms = 2 * kHousingLostMs + 10;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed); TEST_ASSERT_EQUAL(TripReason::TEMP_SENSOR_LOST, o.reason);
    TEST_ASSERT_EQUAL_STRING("TEMP_SENSOR_LOST", trip_reason_name(TripReason::TEMP_SENSOR_LOST));
    SafetyMonitor idle(default_limits());
    in = healthy(0); in.housing_valid = false; in.duty_pct = 0.0f; in.drive_active = false;
    for (uint32_t t = 0; t < 3 * kHousingLostMs; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(idle.update(in).drive_allowed); }
    TEST_ASSERT_EQUAL(SafetyState::WARN, idle.state());
}

// Motor supply lost while driving: stop and latch after kPowerLossMs; it never clears by itself when the power returns. Idle with no supply is not a fault.
static Limits prod_limits() { Limits l = default_limits(); l.volt_min_v = 0.0f; return l; }   // production sets no low-voltage window (volt_min 0): power loss is its own trip
void test_motor_power_loss_while_driving_latches_and_stays_latched_when_power_returns() {
    SafetyMonitor m(prod_limits());
    SafetyInputs in = healthy(0); in.duty_pct = 30.0f; in.drive_active = true;
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.voltage_v = 0.2f; in.voltage_valid = true; in.current_a = 0.0f;           // the INA219 still answers: the bus is at 0.2 V
    in.now_ms = 10; TEST_ASSERT_TRUE(m.update(in).drive_allowed);                // debounce
    in.now_ms = 10 + kPowerLossMs;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed); TEST_ASSERT_EQUAL(TripReason::MOTOR_POWER_LOST, o.reason);
    TEST_ASSERT_TRUE(m.fault_mask() & trip_bit(TripReason::MOTOR_POWER_LOST));
    in = healthy(1000); in.duty_pct = 0.0f; in.drive_active = false;             // power returns
    for (uint32_t t = 1000; t < 4000; t += 10) { in.now_ms = t; TEST_ASSERT_FALSE(m.update(in).drive_allowed); }
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, m.state());                   // still latched
    TEST_ASSERT_TRUE(m.reset_trip(true, true));                                  // only the explicit reset clears it
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);

    SafetyMonitor idle(prod_limits());                                           // idle, supply off: nothing to trip; supply returns: nothing happens
    in = healthy(0); in.voltage_v = 0.0f; in.duty_pct = 0.0f; in.drive_active = false;
    for (uint32_t t = 0; t < 3000; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(idle.update(in).drive_allowed); }
    TEST_ASSERT_EQUAL(TripReason::NONE, idle.reason());
}

// A brief voltage dip shorter than the debounce (glitch) is not a power loss.
void test_a_one_sample_supply_glitch_is_not_a_power_loss() {
    SafetyMonitor m(prod_limits());
    SafetyInputs in = healthy(0); in.duty_pct = 30.0f; in.drive_active = true; m.update(in);
    in.voltage_v = 0.0f; in.now_ms = 10; m.update(in);
    in.voltage_v = 24.0f; in.now_ms = 20; TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.voltage_v = 0.0f; in.now_ms = 70; TEST_ASSERT_TRUE(m.update(in).drive_allowed);
}
// ---------------- ADXL345 decoding (raw acceleration; total magnitude includes gravity and is not vibration RMS) ----------------
void test_adxl345_decodes_raw_bytes_to_g_and_reports_gravity_in_the_magnitude() {
    const uint8_t at_rest[6] = {0x00, 0x00, 0x00, 0x00, 0x00, 0x01};      // z = 256 LSB = 0.998 g, x = y = 0
    AccelSample s = adxl345_decode(at_rest);
    TEST_ASSERT_TRUE(s.valid);
    TEST_ASSERT_FLOAT_WITHIN(0.001f, 0.0f, s.x_g); TEST_ASSERT_FLOAT_WITHIN(0.001f, 0.0f, s.y_g);
    TEST_ASSERT_FLOAT_WITHIN(0.002f, 0.9984f, s.z_g);
    TEST_ASSERT_FLOAT_WITHIN(0.002f, 0.9984f, s.mag_g);                     // about 1 g at rest: gravity, not vibration
    const uint8_t neg[6] = {0x00, 0xFF, 0x00, 0x00, 0x00, 0x00};            // x = -256 LSB
    TEST_ASSERT_FLOAT_WITHIN(0.002f, -0.9984f, adxl345_decode(neg).x_g);
}
void test_adxl345_implausible_data_is_invalid_and_zeros_are_not_presented_as_a_reading() {
    const uint8_t huge[6] = {0xFF, 0x7F, 0x00, 0x00, 0x00, 0x00};           // +32767 LSB = 127 g: beyond the configured +-16 g range
    AccelSample s = adxl345_decode(huge);
    TEST_ASSERT_FALSE(s.valid);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, s.mag_g);                                 // numbers of an invalid sample are zeroed and must never be shown (valid=false)
    TEST_ASSERT_TRUE(adxl345_devid_ok(0xE5)); TEST_ASSERT_FALSE(adxl345_devid_ok(0x00)); TEST_ASSERT_FALSE(adxl345_devid_ok(0xFF));   // a floating bus reads 0x00 / 0xFF
}

// ---------------- SHA-256 / HMAC-SHA-256 known-answer tests (FIPS 180-4, RFC 4231) ----------------
void test_sha256_and_hmac_match_the_published_vectors() {
    uint8_t d[32]; char h[65];
    sha256("abc", 3, d); to_hex(d, 32, h);
    TEST_ASSERT_EQUAL_STRING("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", h);
    sha256("", 0, d); to_hex(d, 32, h);
    TEST_ASSERT_EQUAL_STRING("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", h);
    const char* two = "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";                  // crosses a block boundary
    sha256(two, strlen(two), d); to_hex(d, 32, h);
    TEST_ASSERT_EQUAL_STRING("248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1", h);
    uint8_t key[20]; memset(key, 0x0b, sizeof(key));
    hmac_sha256(key, 20, "Hi There", 8, d); to_hex(d, 32, h);
    TEST_ASSERT_EQUAL_STRING("b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7", h);
    hmac_sha256((const uint8_t*)"Jefe", 4, "what do ya want for nothing?", 28, d); to_hex(d, 32, h);
    TEST_ASSERT_EQUAL_STRING("5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843", h);
    TEST_ASSERT_TRUE(ct_equal("abc", "abc")); TEST_ASSERT_FALSE(ct_equal("abc", "abd")); TEST_ASSERT_FALSE(ct_equal("abc", "ab"));
}

static uint32_t g_rng = 1;
static uint32_t test_rand() { g_rng = g_rng * 1664525u + 1013904223u; return g_rng; }
static void make_auth(SessionAuth& a, uint8_t key[32]) {
    AuthConfig c = {}; c.enabled = true; for (int i = 0; i < 32; i++) key[i] = c.key[i] = (uint8_t)(i * 7 + 3);
    c.device_id = "RIG-1"; c.rand32 = test_rand; c.max_ttl_ms = 600000; c.pending_ms = 5000;
    a = SessionAuth(c);
}
static void hex_proof(const uint8_t key[32], const char* msg, size_t bytes, char* out) { uint8_t d[32]; hmac_sha256(key, 32, msg, strlen(msg), d); to_hex(d, bytes, out); }
static const char* CN = "00112233445566778899aabbccddeeff";

// the host side of the handshake, written independently of SessionAuth
static bool handshake(SessionAuth& a, const uint8_t key[32], uint32_t now, uint32_t ttl, char sid[33], uint8_t sk[32]) {
    char out[256], line[160], dn[40], proof[65], msg[200];
    snprintf(line, sizeof(line), "{\"t\":\"hello\",\"cn\":\"%s\"}", CN);
    if (a.handle(line, now, out, sizeof(out), sid) != 1) return false;
    const char* p = strstr(out, "\"dn\":\""); if (!p) return false; memcpy(dn, p + 6, 32); dn[32] = 0;
    p = strstr(out, "\"proof\":\""); if (!p) return false; memcpy(proof, p + 9, 64); proof[64] = 0;
    snprintf(msg, sizeof(msg), "dev|%s|%s|RIG-1", CN, dn); char want[65]; hex_proof(key, msg, 32, want);
    if (strcmp(want, proof) != 0) return false;                                               // the host verifies the DEVICE proof
    snprintf(msg, sizeof(msg), "cli|%s|%s|RIG-1|%lu", dn, CN, (unsigned long)ttl); hex_proof(key, msg, 32, proof);
    snprintf(line, sizeof(line), "{\"t\":\"auth\",\"proof\":\"%s\",\"ttl\":%lu}", proof, (unsigned long)ttl);
    if (a.handle(line, now + 10, out, sizeof(out), sid) != 2) return false;
    snprintf(msg, sizeof(msg), "sk|%s|%s", CN, dn); hmac_sha256(key, 32, msg, strlen(msg), sk);
    return true;
}
static void mac_for(const uint8_t sk[32], uint32_t id, const char* type, float p, uint32_t seq, const char* sid, char* out) {
    char canon[160]; uint8_t d[32];
    snprintf(canon, sizeof(canon), "%lu|%s|%.3f|%.3f|%.3f|%lu|%lu|%lu|%s", (unsigned long)id, type, (double)p, 0.0, 0.0, 5000ul, (unsigned long)seq, 0ul, sid);
    hmac_sha256(sk, 32, canon, strlen(canon), d); to_hex(d, 16, out);
}

void test_standby_identity_proof_is_keyed_and_never_touches_the_session() {
    SessionAuth a; uint8_t key[32]; make_auth(a, key); char sid[33]; uint8_t sk[32];
    TEST_ASSERT_TRUE(handshake(a, key, 1000, 60000, sid, sk));
    char out[256], line[160], dn[40], proof[65], msg[200], want[65];
    snprintf(line, sizeof(line), "{\"t\":\"id_ch\",\"cn\":\"%s\"}", CN);
    TEST_ASSERT_EQUAL(1, a.handle(line, 2000, out, sizeof(out), sid));
    TEST_ASSERT_TRUE(a.active());                                                          // the live session is untouched (no SESSION_REPLACED)
    char mac[33]; mac_for(sk, 9, "STOP", 0.0f, 1, sid, mac);
    TEST_ASSERT_NULL(a.verify_command(9, "STOP", 0.0f, 0.0f, 0.0f, 5000, 1, 0, sid, mac, 2100));   // and still accepts its commands
    const char* p = strstr(out, "\"dn\":\""); TEST_ASSERT_NOT_NULL(p); memcpy(dn, p + 6, 32); dn[32] = 0;
    p = strstr(out, "\"proof\":\""); TEST_ASSERT_NOT_NULL(p); memcpy(proof, p + 9, 64); proof[64] = 0;
    snprintf(msg, sizeof(msg), "idp|%s|%s|RIG-1", CN, dn); hex_proof(key, msg, 32, want);
    TEST_ASSERT_EQUAL_STRING(want, proof);                                                 // the host can verify it with the device key
    snprintf(msg, sizeof(msg), "dev|%s|%s|RIG-1", CN, dn); hex_proof(key, msg, 32, want);
    TEST_ASSERT_TRUE(strcmp(want, proof) != 0);                                            // domain-separated from the session handshake proof
    snprintf(line, sizeof(line), "{\"t\":\"id_ch\",\"cn\":\"nothex\"}");
    TEST_ASSERT_EQUAL(1, a.handle(line, 2200, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "BAD_ID_CH"));
}

void test_session_handshake_succeeds_only_with_the_right_key_and_is_one_guess_per_challenge() {
    SessionAuth a; uint8_t key[32]; make_auth(a, key); char sid[33]; uint8_t sk[32];
    TEST_ASSERT_TRUE(handshake(a, key, 1000, 60000, sid, sk)); TEST_ASSERT_TRUE(a.active()); TEST_ASSERT_EQUAL(16, (int)strlen(sid));
    SessionAuth b; make_auth(b, key); char out[256], line[200];
    snprintf(line, sizeof(line), "{\"t\":\"hello\",\"cn\":\"%s\"}", CN); b.handle(line, 0, out, sizeof(out), sid);
    char badp[65]; memset(badp, 'a', 64); badp[64] = 0;
    snprintf(line, sizeof(line), "{\"t\":\"auth\",\"proof\":\"%s\",\"ttl\":60000}", badp);
    TEST_ASSERT_EQUAL(1, b.handle(line, 10, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "BAD_PROOF")); TEST_ASSERT_FALSE(b.active());
    TEST_ASSERT_EQUAL(1, b.handle(line, 20, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "NO_CHALLENGE"));          // the challenge was consumed by the failed guess
    SessionAuth none; AuthConfig nc = {}; none = SessionAuth(nc);
    snprintf(line, sizeof(line), "{\"t\":\"hello\",\"cn\":\"%s\"}", CN);
    TEST_ASSERT_EQUAL(1, none.handle(line, 0, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "NO_KEY"));            // no provisioned key: no session can ever exist
    TEST_ASSERT_EQUAL(0, a.handle("{\"id\":1,\"type\":\"STOP\"}", 0, out, sizeof(out), sid));                                 // not an auth line
}

void test_commands_need_a_valid_mac_a_fresh_counter_and_an_unexpired_session() {
    SessionAuth a; uint8_t key[32]; make_auth(a, key); char sid[33], m[33]; uint8_t sk[32];
    TEST_ASSERT_EQUAL_STRING("NO_SECURE_SESSION", a.verify_command(1, "STOP", 0, 0, 0, 5000, 1, 0, "x", "", 0));
    TEST_ASSERT_TRUE(handshake(a, key, 1000, 60000, sid, sk));
    mac_for(sk, 7, "SET_SPEED", 12.5f, 1, sid, m);
    TEST_ASSERT_NULL(a.verify_command(7, "SET_SPEED", 12.5f, 0, 0, 5000, 1, 0, sid, m, 2000));
    TEST_ASSERT_EQUAL_STRING("REPLAY", a.verify_command(7, "SET_SPEED", 12.5f, 0, 0, 5000, 1, 0, sid, m, 2001));              // the identical, authentic command again
    mac_for(sk, 8, "SET_SPEED", 12.5f, 2, sid, m);
    TEST_ASSERT_EQUAL_STRING("BAD_MAC", a.verify_command(8, "SET_SPEED", 99.0f, 0, 0, 5000, 2, 0, sid, m, 2002));             // a tampered parameter
    TEST_ASSERT_EQUAL_STRING("BAD_MAC", a.verify_command(8, "START", 12.5f, 0, 0, 5000, 2, 0, sid, m, 2002));                 // a tampered type
    TEST_ASSERT_EQUAL_STRING("BAD_MAC", a.verify_command(8, "SET_SPEED", 12.5f, 0, 0, 5000, 2, 7, sid, m, 2002));             // a tampered age
    TEST_ASSERT_EQUAL_STRING("BAD_MAC", a.verify_command(8, "SET_SPEED", 12.5f, 0, 0, 5000, 2, 0, sid, "00000000000000000000000000000000", 2002));
    TEST_ASSERT_EQUAL_STRING("WRONG_SESSION", a.verify_command(8, "SET_SPEED", 12.5f, 0, 0, 5000, 2, 0, "0123456789abcdef", m, 2002));
    TEST_ASSERT_NULL(a.verify_command(8, "SET_SPEED", 12.5f, 0, 0, 5000, 2, 0, sid, m, 2003));                                // failed attempts did not move the counter
    mac_for(sk, 9, "STOP", 0, 1, sid, m);
    TEST_ASSERT_EQUAL_STRING("REPLAY", a.verify_command(9, "STOP", 0, 0, 0, 5000, 1, 0, sid, m, 2004));                       // an older counter, even with a valid MAC
    mac_for(sk, 10, "STOP", 0, 3, sid, m);
    TEST_ASSERT_EQUAL_STRING("SESSION_EXPIRED", a.verify_command(10, "STOP", 0, 0, 0, 5000, 3, 0, sid, m, 1000 + 60000 + 10));
    TEST_ASSERT_TRUE(a.expired(1000 + 60000 + 10)); a.end(); TEST_ASSERT_FALSE(a.active());
}

void test_a_new_hello_ends_the_old_session_and_wrong_ttl_is_refused() {
    SessionAuth a; uint8_t key[32]; make_auth(a, key); char sid[33], out[256], line[200]; uint8_t sk[32];
    TEST_ASSERT_TRUE(handshake(a, key, 0, 60000, sid, sk)); TEST_ASSERT_TRUE(a.active());
    snprintf(line, sizeof(line), "{\"t\":\"hello\",\"cn\":\"%s\"}", CN); a.handle(line, 100, out, sizeof(out), sid);
    TEST_ASSERT_FALSE(a.active());
    const char* dn = strstr(out, "\"dn\":\"") + 6; char dnb[33]; memcpy(dnb, dn, 32); dnb[32] = 0; char msg[200], proof[65];
    snprintf(msg, sizeof(msg), "cli|%s|%s|RIG-1|%lu", dnb, CN, 999ul); hex_proof(key, msg, 32, proof);
    snprintf(line, sizeof(line), "{\"t\":\"auth\",\"proof\":\"%s\",\"ttl\":999}", proof);
    TEST_ASSERT_EQUAL(1, a.handle(line, 110, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "BAD_TTL"));
    snprintf(line, sizeof(line), "{\"t\":\"hello\",\"cn\":\"%s\"}", "zz112233445566778899aabbccddeeff");
    TEST_ASSERT_EQUAL(1, a.handle(line, 120, out, sizeof(out), sid)); TEST_ASSERT_NOT_NULL(strstr(out, "BAD_HELLO"));
}

// ---------------- Pin map: the table the production firmware compiles against (lib/torqva_core/drivers/pinmap.h) ----------------
static int gpio_of(const char* name) {
    for (int i = 0; i < torqva_pins::kPinCount; i++) if (strcmp(torqva_pins::kPins[i].name, name) == 0) return torqva_pins::kPins[i].gpio;
    return -999;
}
void test_pinmap_matches_the_documented_wiring_reference() {
    using namespace torqva_pins;
    TEST_ASSERT_EQUAL(5, OLED_SCL);  TEST_ASSERT_EQUAL(4, OLED_SDA);
    TEST_ASSERT_EQUAL(16, ADXL_SDA); TEST_ASSERT_EQUAL(17, ADXL_SCL);
    TEST_ASSERT_EQUAL(7, INA_SDA);   TEST_ASSERT_EQUAL(8, INA_SCL);
    TEST_ASSERT_EQUAL(6, TEMP_DATA); TEST_ASSERT_EQUAL(9, HALL_INPUT);
    TEST_ASSERT_EQUAL(10, LED_MOTOR); TEST_ASSERT_EQUAL(11, LED_TEMP); TEST_ASSERT_EQUAL(12, LED_ACCEL);
    TEST_ASSERT_EQUAL(13, LED_INA);   TEST_ASSERT_EQUAL(42, LED_MIC);  TEST_ASSERT_EQUAL(14, BUZZER);
    TEST_ASSERT_EQUAL(18, R_EN); TEST_ASSERT_EQUAL(21, L_EN); TEST_ASSERT_EQUAL(38, RPWM); TEST_ASSERT_EQUAL(39, LPWM);
    TEST_ASSERT_EQUAL(1, RFID_SS); TEST_ASSERT_EQUAL(2, RFID_SCK); TEST_ASSERT_EQUAL(3, RFID_MOSI);
    TEST_ASSERT_EQUAL(40, RFID_MISO); TEST_ASSERT_EQUAL(41, RFID_RST);
    TEST_ASSERT_EQUAL(47, MIC_BCLK); TEST_ASSERT_EQUAL(48, MIC_WS); TEST_ASSERT_EQUAL(46, MIC_DIN);
    TEST_ASSERT_EQUAL(15, UNUSED_GPIO_INTENTIONAL);
    TEST_ASSERT_EQUAL(gpio_of("RPWM"), RPWM);                      // the table and the constants are the same data
}
void test_pinmap_has_no_duplicate_gpio_ownership() {
    using namespace torqva_pins;
    for (int i = 0; i < kPinCount; i++)
        for (int j = i + 1; j < kPinCount; j++)
            if (kPins[i].gpio != UNCONFIGURED && kPins[i].gpio == kPins[j].gpio) { char m[96]; snprintf(m, sizeof(m), "GPIO %d used by %s and %s", kPins[i].gpio, kPins[i].name, kPins[j].name); TEST_FAIL_MESSAGE(m); }
}
void test_pinmap_every_required_peripheral_is_assigned_and_only_undocumented_interfaces_are_unconfigured() {
    using namespace torqva_pins;
    for (int i = 0; i < kPinCount; i++) {
        if (kPins[i].required) { char m[80]; snprintf(m, sizeof(m), "%s is required but unassigned", kPins[i].name); TEST_ASSERT_MESSAGE(kPins[i].gpio != UNCONFIGURED, m); }
    }
    TEST_ASSERT_EQUAL(UNCONFIGURED, MOTOR_RELAY);                  // no documented relay or reset button: none was invented
    TEST_ASSERT_EQUAL(UNCONFIGURED, LOCAL_RESET_BUTTON);
    TEST_ASSERT_EQUAL(UNCONFIGURED, ESTOP_INPUT);                  // GPIO 15 is intentionally unused in v12 hardware contract
    TEST_ASSERT_EQUAL(UNCONFIGURED, RGB_PIN);                      // disabled because GPIO 48 is INMP441 WS
    TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(15));
}

void test_pinmap_uses_no_unavailable_pin_on_the_esp32s3_n16r8() {
    using namespace torqva_pins;
    for (int i = 0; i < kPinCount; i++)
        if (kPins[i].gpio != UNCONFIGURED) { char m[96]; snprintf(m, sizeof(m), "%s (GPIO %d) is strapping/USB/flash/PSRAM/UART0 or out of range", kPins[i].name, kPins[i].gpio); TEST_ASSERT_MESSAGE(!gpio_unavailable_on_n16r8(kPins[i].gpio), m); }
    TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(0)); TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(45));
    TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(15)); TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(19));
    TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(35)); TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(43));
    TEST_ASSERT_TRUE(gpio_unavailable_on_n16r8(49)); TEST_ASSERT_FALSE(gpio_unavailable_on_n16r8(38));
    TEST_ASSERT_TRUE(gpio_is_strapping_pin(3)); TEST_ASSERT_TRUE(gpio_is_conditional_strap(3));
    TEST_ASSERT_TRUE(gpio_is_strapping_pin(46)); TEST_ASSERT_TRUE(gpio_is_conditional_strap(46));
    TEST_ASSERT_FALSE(gpio_is_conditional_strap(0)); TEST_ASSERT_FALSE(gpio_is_conditional_strap(45));
}
void test_pinmap_keeps_sensor_buses_and_the_motor_driver_apart() {
    using namespace torqva_pins;
    // no bus/sensor pin is a motor-driver pin, and the two I2C buses and the OLED share nothing
    for (int i = 0; i < kPinCount; i++) {
        if (strcmp(kPins[i].group, "bts7960") == 0)
            for (int j = 0; j < kPinCount; j++)
                if (strcmp(kPins[j].group, "bts7960") != 0 && kPins[j].gpio != UNCONFIGURED)
                    TEST_ASSERT_NOT_EQUAL_MESSAGE(kPins[i].gpio, kPins[j].gpio, kPins[i].name);
    }
    TEST_ASSERT_NOT_EQUAL(ADXL_SCL, R_EN); TEST_ASSERT_NOT_EQUAL(ADXL_SCL, RPWM); TEST_ASSERT_NOT_EQUAL(ADXL_SDA, LPWM);       // the former conflicts (17, 16, 38) are gone
    TEST_ASSERT_NOT_EQUAL(INA_SDA, ADXL_SDA); TEST_ASSERT_NOT_EQUAL(INA_SCL, ADXL_SCL); TEST_ASSERT_NOT_EQUAL(OLED_SDA, ADXL_SDA);
    TEST_ASSERT_NOT_EQUAL(RPWM, LPWM); TEST_ASSERT_NOT_EQUAL(R_EN, L_EN);
}

// ---------------- Abstract E-stop input (no pin, no polarity: electrical behaviour is NOT tested here) ----------------
// ---------------- Fault mask: every cause is preserved ----------------
void test_fault_mask_keeps_every_simultaneous_cause_while_reason_keeps_the_first() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0);
    in.current_a = 5.5f; in.housing_c = 65.0f; in.voltage_v = 18.0f;
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_INSTANT, m.reason());
    const uint32_t want = trip_bit(TripReason::OVER_CURRENT_INSTANT) | trip_bit(TripReason::TEMP_STOP) | trip_bit(TripReason::VOLTAGE_LOW);
    TEST_ASSERT_EQUAL_HEX32(want, m.fault_mask());
    in = healthy(10);                                               // everything normal again: the latch and the mask persist
    TEST_ASSERT_FALSE(m.update(in).drive_allowed);
    TEST_ASSERT_EQUAL_HEX32(want, m.fault_mask());
    TEST_ASSERT_TRUE(m.reset_trip(true, true));
    TEST_ASSERT_EQUAL_HEX32(0, m.fault_mask());
}

void test_heartbeat_enforced_only_in_hardware_mode() {
    SafetyMonitor sim(default_limits());
    SafetyInputs in = healthy(0);
    sim.update(in);
    in.now_ms = 10000;
    TEST_ASSERT_TRUE(sim.update(in).drive_allowed);

    SafetyMonitor hw(default_limits());
    in = healthy(0); in.hardware_control_mode = true;
    hw.update(in);
    in.now_ms = 1500; hw.heartbeat(1500);
    TEST_ASSERT_TRUE(hw.update(in).drive_allowed);
    in.now_ms = 3499;
    TEST_ASSERT_TRUE(hw.update(in).drive_allowed);
    in.now_ms = 3500;
    SafetyOutput o = hw.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);
    TEST_ASSERT_EQUAL(TripReason::HEARTBEAT_LOST, o.reason);
}

void test_heartbeat_timer_is_wraparound_safe() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0xFFFFFF00u); in.hardware_control_mode = true;
    m.update(in);
    m.heartbeat(0xFFFFFF00u);
    in.now_ms = 0x00000100u;   // 512 ms later, across the wrap
    TEST_ASSERT_TRUE(m.update(in).drive_allowed);
}

void test_trip_latches_and_keeps_first_cause() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.voltage_v = 19.0f;
    m.update(in);
    in = healthy(10);                       // everything fine again
    SafetyOutput o = m.update(in);
    TEST_ASSERT_FALSE(o.drive_allowed);     // still latched
    in.current_a = 9.0f; in.now_ms = 20;
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_LOW, m.update(in).reason);  // first cause kept
}

void test_reset_requires_authorization_and_local_button() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); in.voltage_v = 19.0f;
    m.update(in);
    TEST_ASSERT_FALSE(m.reset_trip(true, false));
    TEST_ASSERT_FALSE(m.reset_trip(false, true));
    TEST_ASSERT_FALSE(m.update(healthy(5)).drive_allowed);
    TEST_ASSERT_TRUE(m.reset_trip(true, true));
    TEST_ASSERT_TRUE(m.update(healthy(10)).drive_allowed);
}

void test_vibration_limit_disabled_until_commissioned() {
    SafetyInputs in = healthy(0); in.vib_rms_g = 9.0f;
    SafetyMonitor off(default_limits());
    TEST_ASSERT_TRUE(off.update(in).drive_allowed);
    Limits l = default_limits(); l.vib_rms_stop_g = 1.0f;
    SafetyMonitor on(l);
    TEST_ASSERT_EQUAL(TripReason::VIBRATION, on.update(in).reason);
}

// ---------------- Control ----------------
void test_ramp_limits_slew_rate() {
    RampLimiter r(30.0f);
    float v = 0;
    for (int i = 0; i < 100; i++) v = r.step(70.0f, 0.01f);   // 1 s
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 30.0f, v);
    for (int i = 0; i < 200; i++) v = r.step(70.0f, 0.01f);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 70.0f, v);
}

void test_drive_open_loop_soft_start_and_cap() {
    DriveController d(default_limits(), 0.05f, 0.05f);
    d.start_open_loop(95.0f);            // asks for more than the cap
    DriveOutput o = {0, false};
    for (int i = 0; i < 100; i++) o = d.update(0.01f, 0, true);
    TEST_ASSERT_TRUE(o.driver_enable);
    TEST_ASSERT_TRUE(o.duty_pct <= 30.01f);       // ramp: <= 30 %/s
    for (int i = 0; i < 1000; i++) o = d.update(0.01f, 0, true);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 70.0f, o.duty_pct);   // never above cap
}

void test_drive_safety_override_is_immediate() {
    DriveController d(default_limits(), 0.05f, 0.05f);
    d.start_open_loop(50.0f);
    for (int i = 0; i < 500; i++) d.update(0.01f, 0, true);
    DriveOutput o = d.update(0.01f, 0, false);
    TEST_ASSERT_FALSE(o.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, o.duty_pct);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, d.mode());
}

void test_set_speed_rejected_until_commissioned() {
    DriveController d(default_limits(), 0.05f, 0.05f);
    TEST_ASSERT_FALSE(d.set_speed(1000.0f));
    Limits l = default_limits(); l.max_rpm = 3000.0f;
    DriveController c(l, 0.05f, 0.05f);
    TEST_ASSERT_TRUE(c.set_speed(1000.0f));
    TEST_ASSERT_FALSE(c.set_speed(3500.0f));
}

void test_pi_converges_on_first_order_plant_without_exceeding_cap() {
    Limits l = default_limits(); l.max_rpm = 4000.0f;
    DriveController d(l, 0.02f, 0.05f);
    TEST_ASSERT_TRUE(d.set_speed(1500.0f));
    float rpm = 0.0f, maxduty = 0.0f;
    // plant: rpm' = (60*duty - rpm)/tau, steady 60 rpm per % duty, tau 0.5 s
    for (int i = 0; i < 3000; i++) {
        DriveOutput o = d.update(0.01f, rpm, true);
        if (o.duty_pct > maxduty) maxduty = o.duty_pct;
        rpm += (60.0f * o.duty_pct - rpm) / 0.5f * 0.01f;
    }
    TEST_ASSERT_FLOAT_WITHIN(30.0f, 1500.0f, rpm);
    TEST_ASSERT_TRUE(maxduty <= 70.0f + 1e-3f);
}

void test_pi_antiwindup_integrator_bounded_when_saturated() {
    PIController pi(0.02f, 0.5f, 0.0f, 70.0f);
    for (int i = 0; i < 10000; i++) pi.step(5000.0f, 0.0f, 0.01f);   // unreachable setpoint
    TEST_ASSERT_TRUE(pi.integrator() <= 70.0f + 1.0f);
    float out = 0;
    for (int i = 0; i < 20; i++) out = pi.step(0.0f, 5000.0f, 0.01f);  // overshoot case
    TEST_ASSERT_TRUE(out < 70.0f);                                      // recovers quickly, no long windup tail
}

void test_pi_missing_feedback_saturation_stop_priority_and_integral_reset() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 70.0f;
    l.ramp_pct_per_s = 120.0f;
    DriveController d(l, 0.01f, 0.03f);
    TEST_ASSERT_TRUE(d.set_speed(1500.0f));

    // 1. Missing/invalid RPM feedback: demand drops toward 0 rather than winding up PI or falling back to fixed 50% duty.
    DriveOutput o = {0, false};
    for (int i = 0; i < 50; i++) o = d.update(0.01f, 0.0f, true, false);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, o.duty_pct);

    // 2. Output saturation with large persistent error never exceeds max_duty_pct.
    for (int i = 0; i < 600; i++) o = d.update(0.01f, 0.0f, true, true);
    TEST_ASSERT_TRUE(o.driver_enable);
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 70.0f, o.duty_pct);

    // 3. STOP priority & integral reset: stop() immediately clears drive, duty, and PI integrator.
    d.stop();
    o = d.update(0.01f, 0.0f, true, true);
    TEST_ASSERT_FALSE(o.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, o.duty_pct);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, d.mode());

    // Restarting at 1500 RPM starts cleanly from 0 duty/integrator, not from the prior 70% saturated integrator.
    TEST_ASSERT_TRUE(d.set_speed(1500.0f));
    o = d.update(0.01f, 0.0f, true, true);
    TEST_ASSERT_TRUE(o.driver_enable);
    TEST_ASSERT_TRUE(o.duty_pct <= 2.0f);

    // 4. Safety override (!drive_allowed) cuts drive immediately in the same cycle.
    o = d.update(0.01f, 0.0f, false, true);
    TEST_ASSERT_FALSE(o.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, o.duty_pct);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, d.mode());
}

void test_ff_interpolation_and_voltage_compensation() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 100.0f;
    l.ramp_pct_per_s = 500.0f;
    DriveController d(l, 0.004f, 0.01f);
    ClosedLoopConfig cfg;
    cfg.ff_enabled = true;
    cfg.v_nom_v = 12.0f;
    cfg.v_comp_min_v = 6.0f;
    cfg.v_comp_scale_min = 0.5f;
    cfg.v_comp_scale_max = 1.6f;
    cfg.ff_count = 3;
    cfg.ff_table[0] = {1200.0f, 24.0f};
    cfg.ff_table[1] = {2400.0f, 30.0f};
    cfg.ff_table[2] = {3000.0f, 34.0f};
    d.set_closed_loop_config(cfg);

    // Midpoint linear interpolation at nominal 12 V
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 27.0f, d.feedforward_duty(1800.0f, 12.0f, true));
    // Sub-first-point scaling towards 0 RPM
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 12.0f, d.feedforward_duty(600.0f, 12.0f, true));
    // Supply voltage sag to 10 V boosts duty by 12/10 = 1.2x
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 32.4f, d.feedforward_duty(1800.0f, 10.0f, true));
    // Below v_comp_min_v falls back cleanly without division spike
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 27.0f, d.feedforward_duty(1800.0f, 3.0f, true));
}

void test_ff_pi_pulse_gated_integrator_ignores_stale_samples() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 100.0f;
    l.ramp_pct_per_s = 1000.0f;
    DriveController d(l, 0.005f, 0.05f);
    ClosedLoopConfig cfg;
    cfg.ff_enabled = true;
    cfg.pulse_gated_pi = true;
    cfg.max_pulse_dt_s = 0.25f;
    cfg.ff_count = 2;
    cfg.ff_table[0] = {1500.0f, 25.0f};
    cfg.ff_table[1] = {3000.0f, 34.0f};
    d.set_closed_loop_config(cfg);

    TEST_ASSERT_TRUE(d.set_speed(1500.0f));
    // Run 4 ticks at 10 ms without fresh Hall pulses while moving: integrator must NOT advance.
    for (int i = 0; i < 4; i++) {
        d.update(0.01f, 1300.0f, true, true, false, 12.0f, true);
    }
    TEST_ASSERT_FLOAT_WITHIN(1e-5f, 0.0f, d.integrator());

    // Now 1 fresh Hall pulse arrives after 40 ms + 10 ms = 0.05 s accumulated dt -> integral = 0.05 * 200 * 0.05 = 0.50%
    DriveOutput o = d.update(0.01f, 1300.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(0.02f, 0.50f, d.integrator());
    // Demand = 25.0 (FF) + 1.0 (P) + 0.5 (I) = 26.5%
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 26.5f, o.duty_pct);
}

void test_ff_pi_hysteresis_deadband_and_slew_antiwindup() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 100.0f;
    l.ramp_pct_per_s = 100.0f;   // 1%/10ms tick max slew
    DriveController d(l, 0.01f, 0.05f);
    ClosedLoopConfig cfg;
    cfg.ff_enabled = true;
    cfg.pulse_gated_pi = true;
    cfg.deadband_rpm = 30.0f;
    cfg.deadband_hyst_rpm = 15.0f;
    cfg.ff_count = 2;
    cfg.ff_table[0] = {1500.0f, 25.0f};
    cfg.ff_table[1] = {3000.0f, 35.0f};
    d.set_closed_loop_config(cfg);

    TEST_ASSERT_TRUE(d.set_speed(3000.0f));
    // During ramp-up from 0 -> 35% (350ms @ 100%/s), ramp slew limits output -> integrator freezes at 0!
    for (int i = 0; i < 10; i++) {
        d.update(0.01f, 500.0f, true, true, true, 12.0f, true);
    }
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 0.0f, d.integrator());

    // Reach target within 20 RPM (< 30 RPM enter threshold): deadband engages & holds integrator constant
    for (int i = 0; i < 50; i++) {
        d.update(0.01f, 3000.0f, true, true, true, 12.0f, true);
    }
    const float integ_before = d.integrator();
    d.update(0.01f, 2980.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    TEST_ASSERT_FLOAT_WITHIN(1e-5f, integ_before, d.integrator());
    // At 2965 RPM (err=35 < 30+15=45), hysteresis keeps deadband active
    d.update(0.01f, 2965.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    // At 2945 RPM (err=55 > 45), exits deadband cleanly
    d.update(0.01f, 2945.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FALSE(d.in_deadband());

    // After stop + restart at low RPM with zero initial pulses, PI waits during startup_no_pulse_s then assists if still 0 RPM
    d.stop();
    cfg.startup_no_pulse_s = 0.20f;
    cfg.max_pulse_dt_s = 0.35f;
    d.set_closed_loop_config(cfg);
    TEST_ASSERT_TRUE(d.set_speed(500.0f));
    for (int i = 0; i < 15; i++) d.update(0.01f, 0.0f, true, true, false, 12.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(1e-5f, 0.0f, d.integrator());
    for (int i = 0; i < 10; i++) d.update(0.01f, 0.0f, true, true, false, 12.0f, true);
    TEST_ASSERT_TRUE(d.integrator() > 0.1f);
}

void test_ff_pi_bumpless_open_to_closed_loop_handoff() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 100.0f;
    l.ramp_pct_per_s = 100.0f;
    DriveController d(l, 0.005f, 0.02f);
    ClosedLoopConfig cfg;
    cfg.ff_enabled = true;
    cfg.pulse_gated_pi = true;
    cfg.ff_count = 2;
    cfg.ff_table[0] = {1500.0f, 25.0f};
    cfg.ff_table[1] = {3000.0f, 35.0f};
    d.set_closed_loop_config(cfg);

    // Run open-loop to steady 28.0% duty at 1800 RPM
    d.start_open_loop(28.0f);
    DriveOutput o = {0, false};
    for (int i = 0; i < 40; i++) o = d.update(0.01f, 1800.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 28.0f, o.duty_pct);

    // Switch to CLOSED_LOOP 1800 RPM: demand must match 28.0% without sudden drop/bump
    TEST_ASSERT_TRUE(d.set_speed(1800.0f));
    o = d.update(0.01f, 1800.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(0.15f, 28.0f, o.duty_pct);
}

void test_ff_pi_invalid_feedback_drops_safely_without_windup() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;
    l.max_duty_pct = 100.0f;
    l.ramp_pct_per_s = 500.0f;
    DriveController d(l, 0.005f, 0.02f);
    ClosedLoopConfig cfg;
    cfg.ff_enabled = true;
    cfg.pulse_gated_pi = true;
    cfg.ff_count = 1;
    cfg.ff_table[0] = {1500.0f, 25.0f};
    d.set_closed_loop_config(cfg);
    TEST_ASSERT_TRUE(d.set_speed(1500.0f));
    for (int i = 0; i < 10; i++) d.update(0.01f, 1300.0f, true, true, true, 12.0f, true);
    const float integ_saved = d.integrator();
    DriveOutput o = {0, false};
    for (int i = 0; i < 20; i++) o = d.update(0.01f, 0.0f, true, false, false, 12.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 0.0f, o.duty_pct);
    TEST_ASSERT_FLOAT_WITHIN(1e-5f, integ_saved, d.integrator());
}

// ---------------- Commands ----------------
static Command cmd(uint32_t id, CmdType t, uint32_t seq, float p = 0) {
    Command c = {};
    c.id = id; c.type = t; c.param = p; c.ttl_ms = 5000; c.age_ms = 0; c.seq = seq; c.authorized = true;
    return c;
}
static CommandContext ctx_hw() { CommandContext c = {SafetyState::OK, true, false}; return c; }

void test_cmd_accept_and_reject_basic() {
    Limits l = default_limits(); l.max_rpm = 3000.0f;
    CommandValidator v(l);
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(cmd(1, CmdType::SET_SPEED, 1, 1500), ctx_hw()).status);
    Ack a = v.validate(cmd(2, CmdType::SET_SPEED, 2, 9000), ctx_hw());
    TEST_ASSERT_EQUAL(AckStatus::REJECTED, a.status);
    TEST_ASSERT_EQUAL_STRING("RPM_OUT_OF_RANGE", a.reason);
}

void test_cmd_not_commissioned_and_sim_mode() {
    CommandValidator v(default_limits());
    TEST_ASSERT_EQUAL_STRING("NOT_COMMISSIONED", v.validate(cmd(1, CmdType::SET_SPEED, 1, 100), ctx_hw()).reason);
    CommandContext sim = {SafetyState::OK, false, false};
    TEST_ASSERT_EQUAL_STRING("NOT_IN_HARDWARE_CONTROL", v.validate(cmd(2, CmdType::START, 2, 20), sim).reason);
}

void test_cmd_start_duty_range() {
    CommandValidator v(default_limits());
    TEST_ASSERT_EQUAL_STRING("DUTY_OUT_OF_RANGE", v.validate(cmd(1, CmdType::START, 1, 80), ctx_hw()).reason);
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(cmd(2, CmdType::START, 2, 20), ctx_hw()).status);
}

void test_cmd_expired_and_bad_ttl() {
    CommandValidator v(default_limits());
    Command c = cmd(1, CmdType::HEARTBEAT, 1); c.age_ms = 5000;
    TEST_ASSERT_EQUAL_STRING("EXPIRED", v.validate(c, ctx_hw()).reason);
    c = cmd(2, CmdType::HEARTBEAT, 2); c.ttl_ms = 0;
    TEST_ASSERT_EQUAL_STRING("BAD_TTL", v.validate(c, ctx_hw()).reason);
}

void test_cmd_sequence_and_duplicate_idempotent() {
    CommandValidator v(default_limits());
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(cmd(1, CmdType::HEARTBEAT, 10), ctx_hw()).status);
    TEST_ASSERT_EQUAL_STRING("OUT_OF_SEQUENCE", v.validate(cmd(2, CmdType::HEARTBEAT, 10), ctx_hw()).reason);
    // duplicate id with a (wrong) different seq still returns the ORIGINAL ack
    Ack dup = v.validate(cmd(1, CmdType::HEARTBEAT, 99), ctx_hw());
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, dup.status);
    TEST_ASSERT_EQUAL_UINT32(1, dup.id);
}

void test_cmd_duplicate_flagged_so_it_is_not_reexecuted() {
    CommandValidator v(default_limits());
    v.validate(cmd(1, CmdType::START, 1, 20), ctx_hw());
    TEST_ASSERT_FALSE(v.last_was_duplicate());
    v.validate(cmd(1, CmdType::START, 2, 60), ctx_hw());
    TEST_ASSERT_TRUE(v.last_was_duplicate());
}

void test_cmd_unauthorized_rejected_but_stop_always_accepted() {
    CommandValidator v(default_limits());
    Command c = cmd(1, CmdType::START, 1, 20); c.authorized = false;
    TEST_ASSERT_EQUAL_STRING("UNAUTHORIZED", v.validate(c, ctx_hw()).reason);
    Command s = cmd(2, CmdType::STOP, 0); s.authorized = false; s.age_ms = 999999; s.ttl_ms = 0;
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(s, ctx_hw()).status);   // stale, unauthenticated STOP still stops
}

void test_cmd_estop_latched_only_allows_heartbeat_reset() {
    CommandValidator v(default_limits());
    CommandContext latched = {SafetyState::EMERGENCY_STOP, true, false};
    TEST_ASSERT_EQUAL_STRING("PROTECTIVE_TRIP_LATCHED", v.validate(cmd(1, CmdType::START, 1, 20), latched).reason);
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(cmd(2, CmdType::RESET_ESTOP, 2), latched).status);
    TEST_ASSERT_EQUAL_STRING("NOT_LATCHED", v.validate(cmd(3, CmdType::RESET_ESTOP, 3), ctx_hw()).reason);
}

void test_cmd_rejected_command_does_not_advance_sequence() {
    CommandValidator v(default_limits());
    v.validate(cmd(1, CmdType::START, 5, 99), ctx_hw());     // rejected (duty)
    TEST_ASSERT_EQUAL(AckStatus::ACCEPTED, v.validate(cmd(2, CmdType::HEARTBEAT, 5), ctx_hw()).status);
}

// ---------------- Test executor ----------------
static Limits tlim() { Limits l = default_limits(); l.vib_rms_stop_g = 2.0f; l.max_rpm = 3000.0f; return l; }
static TestTickInput tin(uint32_t now, float rpm = 1000.0f, bool ok = true, bool link = true) {
    TestTickInput t = {now, ok, link, rpm}; return t;
}

void test_exec_rejects_when_vib_limit_unset_or_not_running() {
    TestExecutor e(default_limits());
    TestParams p = {0.7f, 30000, 0};
    TEST_ASSERT_EQUAL_STRING("VIB_LIMIT_NOT_SET", e.start(TestId::T1_SPEED_STEP_DOWN, p, 1500, true, 0));
    TestExecutor f(tlim());
    TEST_ASSERT_EQUAL_STRING("NOT_RUNNING", f.start(TestId::T1_SPEED_STEP_DOWN, p, 0, false, 0));
}

void test_exec_rejects_upward_and_out_of_envelope() {
    TestExecutor e(tlim());
    TestParams up = {1.2f, 30000, 0};
    TEST_ASSERT_EQUAL_STRING("FRACTION_OUT_OF_RANGE", e.start(TestId::T1_SPEED_STEP_DOWN, up, 1500, true, 0));
    TestParams low = {0.1f, 30000, 0};
    TEST_ASSERT_EQUAL_STRING("FRACTION_OUT_OF_RANGE", e.start(TestId::T1_SPEED_STEP_DOWN, low, 1500, true, 0));
    TestParams longhold = {0.7f, 120000, 0};
    TEST_ASSERT_EQUAL_STRING("HOLD_OUT_OF_RANGE", e.start(TestId::T1_SPEED_STEP_DOWN, longhold, 1500, true, 0));
    TestParams t3 = {0, 0, 700000};
    TEST_ASSERT_EQUAL_STRING("DURATION_OUT_OF_RANGE", e.start(TestId::T3_HOLD_AND_OBSERVE, t3, 1500, true, 0));
}

void test_exec_t1_steps_down_then_completes_and_holds() {
    TestExecutor e(tlim());
    TestParams p = {0.7f, 30000, 0};
    TEST_ASSERT_NULL(e.start(TestId::T1_SPEED_STEP_DOWN, p, 1500, true, 1000));
    TestTickOutput o = e.tick(tin(2000));
    TEST_ASSERT_TRUE(o.active);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 1050.0f, o.setpoint_rpm);
    o = e.tick(tin(31000));
    TEST_ASSERT_EQUAL(TestEvent::COMPLETED, o.event);
    TEST_ASSERT_FALSE(o.active);
    TEST_ASSERT_TRUE(o.driver_enable);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 1050.0f, o.setpoint_rpm);   // holds the lower speed
}

void test_exec_second_test_rejected_while_active() {
    TestExecutor e(tlim());
    TestParams p = {0.7f, 30000, 0};
    e.start(TestId::T1_SPEED_STEP_DOWN, p, 1500, true, 0);
    TEST_ASSERT_EQUAL_STRING("TEST_ACTIVE", e.start(TestId::T3_HOLD_AND_OBSERVE, p, 1500, true, 0));
}

void test_exec_link_loss_mid_test_aborts_and_cuts_drive() {
    TestExecutor e(tlim());
    TestParams p = {0.7f, 30000, 0};
    e.start(TestId::T1_SPEED_STEP_DOWN, p, 1500, true, 0);
    e.tick(tin(1000));
    TestTickOutput o = e.tick(tin(2000, 1000, true, false));
    TEST_ASSERT_EQUAL(TestEvent::ABORTED, o.event);
    TEST_ASSERT_EQUAL_STRING("LINK_LOST", o.abort_reason);
    TEST_ASSERT_FALSE(o.driver_enable);
    TEST_ASSERT_FALSE(e.active());
}

void test_exec_safety_trip_aborts() {
    TestExecutor e(tlim());
    TestParams p = {0, 0, 10000};
    e.start(TestId::T3_HOLD_AND_OBSERVE, p, 1500, true, 0);
    TestTickOutput o = e.tick(tin(500, 1500, false, true));
    TEST_ASSERT_EQUAL(TestEvent::ABORTED, o.event);
    TEST_ASSERT_EQUAL_STRING("SAFETY_TRIP", o.abort_reason);
    TEST_ASSERT_FALSE(o.driver_enable);
}

void test_exec_command_abort_holds_current_speed_not_original() {
    TestExecutor e(tlim());
    TestParams p = {0.5f, 30000, 0};
    e.start(TestId::T1_SPEED_STEP_DOWN, p, 2000, true, 0);
    e.tick(tin(1000));
    e.abort("OPERATOR");
    TestTickOutput o = e.tick(tin(1100));
    TEST_ASSERT_EQUAL(TestEvent::ABORTED, o.event);
    TEST_ASSERT_TRUE(o.driver_enable);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 1000.0f, o.setpoint_rpm);   // 50 % of 2000, not back to 2000
}

void test_exec_t4_coasts_without_driver_and_completes_on_low_rpm() {
    TestExecutor e(tlim());
    TestParams p = {0, 0, 0};
    TEST_ASSERT_NULL(e.start(TestId::T4_COAST_DOWN, p, 1500, true, 0));
    TestTickOutput o = e.tick(tin(1000, 900));
    TEST_ASSERT_FALSE(o.driver_enable);
    TEST_ASSERT_TRUE(o.active);
    o = e.tick(tin(8000, 60));        // below 5 % of 1500 = 75
    TEST_ASSERT_EQUAL(TestEvent::COMPLETED, o.event);
    TEST_ASSERT_FALSE(o.driver_enable);
}

void test_exec_t4_times_out() {
    TestExecutor e(tlim());
    TestParams p = {0, 0, 0};
    e.start(TestId::T4_COAST_DOWN, p, 1500, true, 0);
    TestTickOutput o = e.tick(tin(60000, 500));
    TEST_ASSERT_EQUAL(TestEvent::COMPLETED, o.event);
}

// ---------------- Invariants ----------------

// Regression for the recorded 3000 RPM run: the logged speed alternated between ~3450 and ~2720 (mean well above target) while the duty never fell. With the real
// controller configuration the integral term must accumulate on that feedback and the diagnostics must say so. (Feedback here is open-loop replayed, so only the
// DIRECTION and the counters are asserted, not a settled speed.)
void test_ff_pi_integral_acts_on_the_bimodal_feedback_from_the_recording_and_diagnostics_report_it() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f; l.max_duty_pct = 100.0f; l.ramp_pct_per_s = 300.0f;
    DriveController d(l, 0.0045f, 0.018f);
    ClosedLoopConfig c;
    c.ff_enabled = true; c.v_nom_v = 12.0f; c.v_comp_min_v = 6.0f; c.v_comp_scale_min = 0.6f; c.v_comp_scale_max = 1.6f;
    c.pulse_gated_pi = true; c.max_pulse_dt_s = 0.35f; c.deadband_rpm = 25.0f; c.deadband_hyst_rpm = 15.0f; c.max_pi_trim_pct = 25.0f; c.startup_no_pulse_s = 0.25f;
    c.ff_count = 6;
    c.ff_table[0] = {1200.0f, 24.18f}; c.ff_table[1] = {1550.0f, 24.80f}; c.ff_table[2] = {2400.0f, 30.06f};
    c.ff_table[3] = {3035.0f, 34.10f}; c.ff_table[4] = {4086.0f, 53.97f}; c.ff_table[5] = {5290.0f, 76.22f};
    d.set_closed_loop_config(c);
    TEST_ASSERT_TRUE(d.set_speed(3000.0f));
    float acc = 0.0f; uint32_t flagged_integrated = 0;
    for (int cycle = 0; cycle < 1000; cycle++) {                       // 10 s at 100 Hz
        const int phase = (cycle / 10) % 5;                            // 10 Hz samples: 3 high, 2 low (~0.5 s pattern seen in the recording)
        const float rpm = (phase < 3) ? 3450.0f : 2720.0f;
        acc += rpm / 60.0f * 0.01f; bool np = false; if (acc >= 1.0f) { acc -= 1.0f; np = true; }
        d.update(0.01f, rpm, true, true, np, 11.9f, true);
        if (d.diag().flags & CD_INTEGRATED) flagged_integrated++;
    }
    const ControlDiag& g = d.diag();
    TEST_ASSERT_TRUE(d.integrator() < -5.0f);                          // mean error is negative (speed above target): the integral must pull the duty DOWN
    TEST_ASSERT_TRUE(g.applied_pct < g.ff_pct);                        // and the duty ends below the feedforward value, not above it as in the recording
    TEST_ASSERT_TRUE(g.pi_steps > 200u);
    TEST_ASSERT_TRUE(g.pulse_flags_seen > 200u);
    TEST_ASSERT_TRUE(flagged_integrated > 100u);
    TEST_ASSERT_FLOAT_WITHIN(0.001f, d.integrator(), g.i_pct);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, g.pi_out_pct, g.p_pct + g.i_pct);
}

void test_adaptive_deadband_scales_proportionally_across_500_to_3000_rpm() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f; l.max_duty_pct = 70.0f; l.ramp_pct_per_s = 300.0f;
    DriveController d(l, 0.008f, 0.024f);
    ClosedLoopConfig c;
    c.ff_enabled = true; c.v_nom_v = 12.0f;
    c.deadband_pct = 0.004f; c.deadband_min_rpm = 3.0f; c.deadband_max_rpm = 12.0f; c.deadband_hyst_frac = 0.5f;
    c.ff_count = 2; c.ff_table[0] = {1182.0f, 34.13f}; c.ff_table[1] = {3000.0f, 95.50f};
    d.set_closed_loop_config(c);

    TEST_ASSERT_TRUE(d.set_speed(500.0f));
    d.update(0.02f, 497.5f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    d.update(0.02f, 496.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    d.update(0.02f, 494.5f, true, true, true, 12.0f, true);
    TEST_ASSERT_FALSE(d.in_deadband());

    TEST_ASSERT_TRUE(d.set_speed(1000.0f));
    d.update(0.02f, 996.5f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    d.update(0.02f, 993.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FALSE(d.in_deadband());

    TEST_ASSERT_TRUE(d.set_speed(3000.0f));
    d.update(0.02f, 2989.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE(d.in_deadband());
    d.update(0.02f, 2980.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_FALSE(d.in_deadband());
}

void test_12v_calibration_preserved_and_20v_profile_switches_with_gain_scaling() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f; l.max_duty_pct = 70.0f; l.ramp_pct_per_s = 300.0f;
    DriveController d(l, 0.008f, 0.024f);
    ClosedLoopConfig c;
    c.ff_enabled = true; c.v_nom_v = 12.0f; c.v_comp_min_v = 6.0f; c.v_comp_scale_min = 0.45f; c.v_comp_scale_max = 1.6f;
    c.gain_scale_by_voltage = true; c.ff_20v_enabled = true; c.v_profile_switch_v = 16.5f; c.v_nom_20v = 20.0f;
    c.ff_count = 3;
    c.ff_table[0] = {1182.0f, 34.13f}; c.ff_table[1] = {2400.0f, 75.50f}; c.ff_table[2] = {3000.0f, 95.50f};
    c.ff_20v_count = 3;
    c.ff_20v_table[0] = {1182.0f, 20.48f}; c.ff_20v_table[1] = {2400.0f, 45.30f}; c.ff_20v_table[2] = {3000.0f, 57.30f};
    d.set_closed_loop_config(c);

    TEST_ASSERT_FLOAT_WITHIN(0.05f, 34.13f, d.feedforward_duty(1182.0f, 12.0f, true));
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 20.48f, d.feedforward_duty(1182.0f, 20.0f, true));
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 57.30f, d.feedforward_duty(3000.0f, 20.0f, true));

    // At 20 V, loop gain scales by 12/20 = 0.6x so P step on 100 RPM error = 100 * 0.008 * 0.6 = 0.48%
    TEST_ASSERT_TRUE(d.set_speed(1182.0f));
    d.update(0.1f, 1082.0f, true, true, true, 20.0f, true);
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 20.48f, d.diag().ff_pct);
    TEST_ASSERT_FLOAT_WITHIN(0.02f, 1.0f, d.diag().vcomp_scale);
    TEST_ASSERT_FLOAT_WITHIN(0.02f, 0.48f, d.diag().p_pct);

    // At 12 V and 3000 RPM with 70% cap, demand clips cleanly and sets CD_DEMAND_CLIPPED
    TEST_ASSERT_TRUE(d.set_speed(3000.0f));
    d.update(0.1f, 2150.0f, true, true, true, 12.0f, true);
    TEST_ASSERT_TRUE((d.diag().flags & CD_DEMAND_CLIPPED) != 0u);
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 70.0f, d.diag().demand_pct);
}

void test_profile_switching_hysteresis_and_psu_off_behavior() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f; l.max_duty_pct = 70.0f; l.ramp_pct_per_s = 300.0f;
    DriveController d(l, 0.008f, 0.024f);
    ClosedLoopConfig c;
    c.ff_enabled = true; c.v_nom_v = 12.0f; c.v_comp_min_v = 6.0f; c.v_comp_scale_min = 0.45f; c.v_comp_scale_max = 1.6f;
    c.gain_scale_by_voltage = true; c.ff_20v_enabled = true;
    c.v_profile_switch_v = 16.5f; c.v_profile_hyst_v = 0.4f; c.v_nom_20v = 20.0f;
    c.ff_count = 3;
    c.ff_table[0] = {1182.0f, 34.13f}; c.ff_table[1] = {2400.0f, 75.50f}; c.ff_table[2] = {3000.0f, 95.50f};
    c.ff_20v_count = 3;
    c.ff_20v_table[0] = {1182.0f, 20.48f}; c.ff_20v_table[1] = {2400.0f, 45.30f}; c.ff_20v_table[2] = {3000.0f, 57.30f};
    d.set_closed_loop_config(c);

    // 1. PSU off (0.04 V < v_comp_min_v): uses 12 V profile and neutral 1.0x vcomp_scale
    TEST_ASSERT_TRUE(d.set_speed(1182.0f));
    d.update(0.02f, 0.0f, true, true, false, 0.04f, true);
    TEST_ASSERT_FALSE(d.using_20v_profile());
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 1.0f, d.diag().vcomp_scale);

    // 2. Cold 16.4 V (< 16.5 + 0.4 = 16.9 V): remains on 12 V profile
    d.update(0.02f, 1182.0f, true, true, true, 16.4f, true);
    TEST_ASSERT_FALSE(d.using_20v_profile());
    TEST_ASSERT_FLOAT_WITHIN(0.08f, 34.13f * (12.0f / 16.4f), d.diag().ff_pct);

    // 3. Crossing above 16.5 + 0.4 enters 20 V profile with voltage scaling relative to 20 V
    d.update(0.02f, 1182.0f, true, true, true, 17.0f, true);
    TEST_ASSERT_TRUE(d.using_20v_profile());
    TEST_ASSERT_FLOAT_WITHIN(0.08f, 20.48f * (20.0f / 17.0f), d.diag().ff_pct);

    // 4. Sagging back to 16.4 V stays on 20 V inside hysteresis band (>= 16.5 - 0.4 = 16.1 V)
    d.update(0.02f, 1182.0f, true, true, true, 16.4f, true);
    TEST_ASSERT_TRUE(d.using_20v_profile());
    TEST_ASSERT_FLOAT_WITHIN(0.08f, 20.48f * (20.0f / 16.4f), d.diag().ff_pct);

    // 5. Dropping to 16.0 V (< 16.1 V) exits cleanly back to 12 V profile
    d.update(0.02f, 1182.0f, true, true, true, 16.0f, true);
    TEST_ASSERT_FALSE(d.using_20v_profile());
    TEST_ASSERT_FLOAT_WITHIN(0.08f, 34.13f * (12.0f / 16.0f), d.diag().ff_pct);
}

void test_default_limits_match_master_prompt() {
    Limits l = default_limits();
    TEST_ASSERT_EQUAL_FLOAT(30.0f, l.ramp_pct_per_s);
    TEST_ASSERT_EQUAL_FLOAT(70.0f, l.max_duty_pct);
    TEST_ASSERT_EQUAL_FLOAT(4.0f, l.current_stop_a);
    TEST_ASSERT_EQUAL_UINT32(2000, l.current_stop_ms);
    TEST_ASSERT_EQUAL_FLOAT(50.0f, l.temp_warn_c);
    TEST_ASSERT_EQUAL_FLOAT(60.0f, l.temp_stop_c);
    TEST_ASSERT_EQUAL_FLOAT(20.0f, l.volt_min_v);
    TEST_ASSERT_EQUAL_FLOAT(25.5f, l.volt_max_v);
    TEST_ASSERT_EQUAL_UINT32(2000, l.heartbeat_timeout_ms);
    TEST_ASSERT_EQUAL_UINT32(1000, l.rpm_loss_ms);
}

// ---------------- Protective-sensor glitch guards (sensors/sample_guard.h) ----------------
void test_read_fail_guard_tolerates_isolated_failed_reads_and_invalidates_on_sustained_failure() {
    ReadFailGuard g(3);
    TEST_ASSERT_FALSE(g.valid());                                   // never read successfully: never valid
    TEST_ASSERT_FALSE(g.update(false));
    TEST_ASSERT_TRUE(g.update(true));
    TEST_ASSERT_TRUE(g.update(false));                              // one failed DS18B20 conversion: still valid (last good value kept)
    TEST_ASSERT_TRUE(g.update(true));                               // and the counter restarts
    TEST_ASSERT_TRUE(g.update(false)); TEST_ASSERT_TRUE(g.update(false));
    TEST_ASSERT_FALSE(g.update(false));                             // third consecutive failure: sustained -> invalid
    TEST_ASSERT_FALSE(g.update(false));
    TEST_ASSERT_TRUE(g.update(true));                               // recovery is immediate
}

void test_median3_rejects_a_single_outlier_but_passes_a_real_step() {
    Median3 m;
    TEST_ASSERT_EQUAL_FLOAT(12.0f, m.update(12.0f));                // pass-through until three samples exist
    TEST_ASSERT_EQUAL_FLOAT(12.1f, m.update(12.1f));
    TEST_ASSERT_EQUAL_FLOAT(12.0f, m.update(11.9f));
    TEST_ASSERT_EQUAL_FLOAT(11.9f, m.update(0.0f));                 // a single corrupt 0 V sample never reaches a comparison
    TEST_ASSERT_EQUAL_FLOAT(11.9f, m.update(11.9f));
    TEST_ASSERT_EQUAL_FLOAT(11.9f, m.update(30.0f));                // nor a single spike
    TEST_ASSERT_EQUAL_FLOAT(12.0f, m.update(12.0f));
    TEST_ASSERT_EQUAL_FLOAT(12.0f, m.update(7.0f));
    TEST_ASSERT_EQUAL_FLOAT(7.0f, m.update(7.0f));                  // a real sag passes one sample later
    // A sag that persists still trips the safety monitor: the guard never hides it.
    SafetyMonitor s(default_limits());
    SafetyInputs in = healthy(0);
    Median3 v;
    for (uint32_t t = 0; t < 50; t += 10) { in.now_ms = t; in.voltage_v = v.update(t < 20 ? 24.0f : 15.0f); s.update(in); }
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_LOW, s.reason());
}

void test_critical_signal_dropout_shorter_than_sensor_invalid_ms_never_trips() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); m.update(in);
    in.housing_valid = false; in.now_ms = 10; TEST_ASSERT_TRUE(m.update(in).drive_allowed);          // one invalid cycle
    in.housing_valid = true;  in.now_ms = 20; TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.rpm_valid = false;
    for (uint32_t t = 30; t < 30 + 490; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }   // 490 ms
    in.rpm_valid = true; in.now_ms = 530; TEST_ASSERT_TRUE(m.update(in).drive_allowed);
    in.current_valid = false;
    for (uint32_t t = 540; t <= 540 + 500; t += 10) { in.now_ms = t; m.update(in); }             // >= 500 ms: sustained
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, m.reason());
}

void test_hall_only_invalidity_has_the_longer_debounce_but_electrical_loss_keeps_500_ms() {
    SafetyMonitor m(default_limits());
    SafetyInputs in = healthy(0); m.update(in);
    in.rpm_valid = false;
    for (uint32_t t = 10; t <= 1010; t += 10) { in.now_ms = t; TEST_ASSERT_TRUE(m.update(in).drive_allowed); }   // one 1 s Hall noise hold
    for (uint32_t t = 1020; t <= 1600; t += 10) { in.now_ms = t; m.update(in); }
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, m.reason());                                                     // persistent: trips
    SafetyMonitor e(default_limits());
    in = healthy(0); e.update(in); in.rpm_valid = false; in.voltage_valid = false;
    for (uint32_t t = 10; t <= 520; t += 10) { in.now_ms = t; e.update(in); }
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, e.reason());                                                     // electrical loss: still 500 ms
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_hall_only_invalidity_has_the_longer_debounce_but_electrical_loss_keeps_500_ms);
    RUN_TEST(test_read_fail_guard_tolerates_isolated_failed_reads_and_invalidates_on_sustained_failure);
    RUN_TEST(test_median3_rejects_a_single_outlier_but_passes_a_real_step);
    RUN_TEST(test_critical_signal_dropout_shorter_than_sensor_invalid_ms_never_trips);
    RUN_TEST(test_healthy_is_ok);
    RUN_TEST(test_instant_overcurrent_trips_immediately);
    RUN_TEST(test_sustained_overcurrent_needs_2s);
    RUN_TEST(test_overcurrent_timer_resets_on_dip);
    RUN_TEST(test_temperature_warn_and_stop);
    RUN_TEST(test_absent_supply_while_idle_is_not_a_latched_fault_but_blocks_motion_and_trips_while_driving);
    RUN_TEST(test_heartbeat_dead_man_applies_while_driving_not_while_idle);
    RUN_TEST(test_voltage_window);
    RUN_TEST(test_rpm_loss_when_driving_without_pulses);
    RUN_TEST(test_no_rpm_loss_when_idle);
    RUN_TEST(test_critical_sensor_invalid_trips_after_500ms);
    RUN_TEST(test_interlock_permits_only_when_everything_is_verified);
    RUN_TEST(test_housing_probe_loss_is_a_recoverable_warning_not_a_latch);
    RUN_TEST(test_housing_probe_lost_for_30_s_while_driving_latches_temp_sensor_lost);
    RUN_TEST(test_motor_power_loss_while_driving_latches_and_stays_latched_when_power_returns);
    RUN_TEST(test_a_one_sample_supply_glitch_is_not_a_power_loss);
    RUN_TEST(test_fault_mask_keeps_every_simultaneous_cause_while_reason_keeps_the_first);
    RUN_TEST(test_adxl345_decodes_raw_bytes_to_g_and_reports_gravity_in_the_magnitude);
    RUN_TEST(test_adxl345_implausible_data_is_invalid_and_zeros_are_not_presented_as_a_reading);
    RUN_TEST(test_sha256_and_hmac_match_the_published_vectors);
    RUN_TEST(test_standby_identity_proof_is_keyed_and_never_touches_the_session);
    RUN_TEST(test_session_handshake_succeeds_only_with_the_right_key_and_is_one_guess_per_challenge);
    RUN_TEST(test_commands_need_a_valid_mac_a_fresh_counter_and_an_unexpired_session);
    RUN_TEST(test_a_new_hello_ends_the_old_session_and_wrong_ttl_is_refused);
    RUN_TEST(test_pinmap_matches_the_documented_wiring_reference);
    RUN_TEST(test_pinmap_has_no_duplicate_gpio_ownership);
    RUN_TEST(test_pinmap_every_required_peripheral_is_assigned_and_only_undocumented_interfaces_are_unconfigured);
    RUN_TEST(test_pinmap_uses_no_unavailable_pin_on_the_esp32s3_n16r8);
    RUN_TEST(test_pinmap_keeps_sensor_buses_and_the_motor_driver_apart);
    RUN_TEST(test_non_finite_critical_signal_is_invalid_and_trips_after_500ms);
    RUN_TEST(test_non_finite_non_critical_signal_does_not_trip_and_cannot_mask_a_real_limit);
    RUN_TEST(test_heartbeat_enforced_only_in_hardware_mode);
    RUN_TEST(test_heartbeat_timer_is_wraparound_safe);
    RUN_TEST(test_trip_latches_and_keeps_first_cause);
    RUN_TEST(test_reset_requires_authorization_and_local_button);
    RUN_TEST(test_vibration_limit_disabled_until_commissioned);
    RUN_TEST(test_ramp_limits_slew_rate);
    RUN_TEST(test_drive_open_loop_soft_start_and_cap);
    RUN_TEST(test_drive_safety_override_is_immediate);
    RUN_TEST(test_set_speed_rejected_until_commissioned);
    RUN_TEST(test_pi_converges_on_first_order_plant_without_exceeding_cap);
    RUN_TEST(test_pi_antiwindup_integrator_bounded_when_saturated);
    RUN_TEST(test_pi_missing_feedback_saturation_stop_priority_and_integral_reset);
    RUN_TEST(test_ff_interpolation_and_voltage_compensation);
    RUN_TEST(test_ff_pi_pulse_gated_integrator_ignores_stale_samples);
    RUN_TEST(test_ff_pi_hysteresis_deadband_and_slew_antiwindup);
    RUN_TEST(test_ff_pi_bumpless_open_to_closed_loop_handoff);
    RUN_TEST(test_ff_pi_invalid_feedback_drops_safely_without_windup);
    RUN_TEST(test_cmd_accept_and_reject_basic);
    RUN_TEST(test_cmd_not_commissioned_and_sim_mode);
    RUN_TEST(test_cmd_start_duty_range);
    RUN_TEST(test_cmd_expired_and_bad_ttl);
    RUN_TEST(test_cmd_sequence_and_duplicate_idempotent);
    RUN_TEST(test_cmd_duplicate_flagged_so_it_is_not_reexecuted);
    RUN_TEST(test_cmd_unauthorized_rejected_but_stop_always_accepted);
    RUN_TEST(test_cmd_estop_latched_only_allows_heartbeat_reset);
    RUN_TEST(test_cmd_rejected_command_does_not_advance_sequence);
    RUN_TEST(test_exec_rejects_when_vib_limit_unset_or_not_running);
    RUN_TEST(test_exec_rejects_upward_and_out_of_envelope);
    RUN_TEST(test_exec_t1_steps_down_then_completes_and_holds);
    RUN_TEST(test_exec_second_test_rejected_while_active);
    RUN_TEST(test_exec_link_loss_mid_test_aborts_and_cuts_drive);
    RUN_TEST(test_exec_safety_trip_aborts);
    RUN_TEST(test_exec_command_abort_holds_current_speed_not_original);
    RUN_TEST(test_exec_t4_coasts_without_driver_and_completes_on_low_rpm);
    RUN_TEST(test_exec_t4_times_out);
    RUN_TEST(test_default_limits_match_master_prompt);
    RUN_TEST(test_ff_pi_integral_acts_on_the_bimodal_feedback_from_the_recording_and_diagnostics_report_it);
    RUN_TEST(test_adaptive_deadband_scales_proportionally_across_500_to_3000_rpm);
    RUN_TEST(test_12v_calibration_preserved_and_20v_profile_switches_with_gain_scaling);
    RUN_TEST(test_profile_switching_hysteresis_and_psu_off_behavior);
    return UNITY_END();
}
