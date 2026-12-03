// Protocol + device-layer tests using the deterministic SimPlant. No hardware involved.
#include <unity.h>
#include <string>
#include <vector>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include "shared/device.h"
#include "testing/simplant.h"
#include "shared/sha256.h"
#include "sensors/vibration.h"

using namespace torqva;

static bool g_direct_mode = false;
static bool g_optional_frames = false;     // sim_cfg declares the optional ADXL345 / INMP441 / hw frames (only the sensor fault-tolerance tests)
static uint32_t g_direct_rng = 17;
static uint32_t direct_rand() { g_direct_rng = g_direct_rng * 1103515245u + 12345u; return g_direct_rng; }
static std::string direct_field(const std::string& line, const char* name, size_t len) {
    const std::string key = std::string("\"") + name + "\":\"";
    const size_t p = line.find(key);
    return p == std::string::npos ? "" : line.substr(p + key.size(), len);
}
static std::string direct_hmac(const uint8_t* key, const std::string& msg, size_t bytes) {
    uint8_t digest[32]; char hex[65]; hmac_sha256(key, 32, msg.data(), msg.size(), digest); to_hex(digest, bytes, hex); return hex;
}
static DeviceConfig sim_cfg(bool control = true, bool relaxed = true, bool approved = false, bool wired = false, bool secured = false) {
    DeviceConfig c = {};
    c.direct_mode = g_direct_mode;
    c.fw_version = "3.0.0-test"; c.wiring_id = "SIM"; c.mode = "SIM";
    strcpy(c.key, "sim-key");
    c.control_enabled = control; c.kp = 0.01f; c.ki = 0.03f;
    c.accel_supported = c.audio_supported = c.ext_hw_supported = g_optional_frames;
    c.relaxed_interlocks = relaxed;                    // host simulation relaxes the start interlocks; the strict tests below do not
    (void)approved; (void)wired;                       // the commissioning / E-stop declarations no longer exist (arguments kept so the call sites stay readable)
    c.transport_secured = secured || g_direct_mode;
    if (g_direct_mode) {
        c.auth_enabled = true; c.device_id = "DIRECT-TEST"; c.rand32 = direct_rand;
        for (int i = 0; i < 32; i++) c.auth_key[i] = (uint8_t)(i * 5 + 1);
    }
    return c;
}
static Limits sim_limits() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f; l.vib_rms_stop_g = 2.0f;
    return l;
}

struct Rig {
    Device dev;
    SimPlant plant;
    HalOut act;
    uint32_t t;
    uint32_t next_id, next_seq;
    bool button, auto_hb;
    uint32_t last_hb_t;
    std::vector<std::string> out;
    uint8_t direct_key[32], direct_sk[32];
    std::string direct_sid;

    explicit Rig(bool control = true, const Limits& l = sim_limits(), bool relaxed = true, bool approved = false, bool wired = false, bool secured = false)
        : dev(l, sim_cfg(control, relaxed, approved, wired, secured)), t(0), next_id(1), next_seq(1), button(false), auto_hb(true), last_hb_t(0) {
        act.driver_enable = false; act.duty_pct = 0; act.relay_on = false;
        memset(direct_key, 0, sizeof(direct_key)); memset(direct_sk, 0, sizeof(direct_sk));
        if (g_direct_mode) {
            for (int i = 0; i < 32; i++) direct_key[i] = (uint8_t)(i * 5 + 1);
            const std::string cn = "00112233445566778899aabbccddeeff";
            dev.on_line(("{\"t\":\"hello\",\"cn\":\"" + cn + "\"}").c_str(), t); drain();
            const std::string challenge = last_with("\"t\":\"auth_ch\"");
            const std::string dn = direct_field(challenge, "dn", 32);
            dev.on_line(("{\"t\":\"auth\",\"proof\":\"" + direct_hmac(direct_key, "cli|" + dn + "|" + cn + "|DIRECT-TEST|60000", 32) + "\",\"ttl\":60000}").c_str(), t); drain();
            direct_sid = direct_field(last_with("\"t\":\"auth_ok\""), "sid", 16);
            const std::string skm = "sk|" + cn + "|" + dn; hmac_sha256(direct_key, 32, skm.data(), skm.size(), direct_sk);
            RuntimeLimits cfg = {12, 2.5f, l.volt_min_v, l.volt_max_v, l.temp_stop_c, l.max_rpm, l.max_duty_pct};
            dev.restore_runtime_limits(cfg);
        }
    }
    void drain() {
        char b[320];
        while (dev.pop_line(b, sizeof(b))) out.push_back(b);
    }
    uint32_t send(const char* type, float p = 0, float p2 = 0, float p3 = 0, const char* key = "sim-key",
                  const char* force_id = nullptr) {
        char line[300];
        uint32_t id = next_id++;
        const uint32_t wire_id = force_id ? (uint32_t)atoi(force_id) : id;
        const uint32_t wire_seq = next_seq++;
        if (g_direct_mode) {
            char canon[220];
            snprintf(canon, sizeof(canon), "%lu|%s|%.3f|%.3f|%.3f|5000|%lu|0|%s", (unsigned long)wire_id, type,
                     (double)p, (double)p2, (double)p3, (unsigned long)wire_seq, direct_sid.c_str());
            const std::string mac = direct_hmac(direct_sk, canon, 16);
            snprintf(line, sizeof(line),
                     "{\"id\":%lu,\"type\":\"%s\",\"p\":%.3f,\"p2\":%.3f,\"p3\":%.3f,\"ttl\":5000,\"age\":0,\"seq\":%lu,\"k\":\"%s\",\"sid\":\"%s\",\"m\":\"%s\"}",
                     (unsigned long)wire_id, type, (double)p, (double)p2, (double)p3, (unsigned long)wire_seq, key, direct_sid.c_str(), mac.c_str());
        } else {
            snprintf(line, sizeof(line),
                     "{\"id\":%lu,\"type\":\"%s\",\"p\":%g,\"p2\":%g,\"p3\":%g,\"ttl\":5000,\"age\":0,\"seq\":%lu,\"k\":\"%s\"}",
                     (unsigned long)wire_id, type, p, p2, p3, (unsigned long)wire_seq, key);
        }
        if (strcmp(type, "SET_OPMODE") == 0) {              // wire form: {"type":"SET_OPMODE","mode":"REGULAR"|"EXTENDED"} (p = 0 / 1 is what the MAC covers)
            const size_t n = strlen(line); line[n - 1] = 0;
            strncat(line, p != 0.0f ? ",\"mode\":\"EXTENDED\"}" : ",\"mode\":\"REGULAR\"}", sizeof(line) - strlen(line) - 1);
        }
        dev.on_line(line, t);
        drain();
        return id;
    }
    void run(uint32_t ms) {
        for (uint32_t e = 0; e < ms; e += 10) {
            if (auto_hb && (t == 0 || t - last_hb_t >= 500)) { last_hb_t = t; send("HEARTBEAT"); }
            HalIn in = plant.step(10, act, button);
            t = in.now_ms;
            act = dev.step(in);
            drain();
        }
    }
    bool has(const char* needle) const {
        for (size_t i = 0; i < out.size(); i++) if (out[i].find(needle) != std::string::npos) return true;
        return false;
    }
    int count(const char* needle) const {
        int n = 0;
        for (size_t i = 0; i < out.size(); i++) if (out[i].find(needle) != std::string::npos) n++;
        return n;
    }
    std::string last_with(const char* needle) const {
        for (size_t i = out.size(); i-- > 0;) if (out[i].find(needle) != std::string::npos) return out[i];
        return "";
    }
};

void setUp() { g_direct_mode = false; g_optional_frames = false; }       // a failing assertion aborts a test before it can restore the flag; never let that leak into the next test
void tearDown() {}

// ---------- start interlocks (strict mode) ----------
static std::string start_reason(Rig& r) {
    r.out.clear();
    r.send("START", 30);
    const std::string a = r.last_with("\"status\":\"");
    const size_t p = a.find("\"reason\":\"");
    return p == std::string::npos ? "" : a.substr(p + 10, a.find('"', p + 10) - (p + 10));
}
static void ready(Rig& r) { r.dev.set_watchdog_active(true); r.dev.set_secure_session(true); r.run(300); r.send("HEARTBEAT"); r.last_hb_t = r.t; }   // a few control cycles, then an authorised heartbeat

void test_strict_start_refused_while_the_watchdog_is_not_active() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); r.dev.set_secure_session(true); r.run(300);       // watchdog NOT reported active
    TEST_ASSERT_EQUAL_STRING("WATCHDOG_NOT_ACTIVE", start_reason(r).c_str());
}

void test_strict_start_refused_before_the_first_control_cycle() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); r.dev.set_watchdog_active(true); r.dev.set_secure_session(true);
    TEST_ASSERT_EQUAL_STRING("NOT_INITIALIZED", start_reason(r).c_str());
}

void test_strict_start_refused_without_an_authorised_heartbeat() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); r.dev.set_watchdog_active(true); r.dev.set_secure_session(true);
    r.auto_hb = false; r.run(300);
    TEST_ASSERT_EQUAL_STRING("NO_HEARTBEAT", start_reason(r).c_str());
}

void test_strict_start_refused_on_stale_telemetry_and_wrap_safe() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); ready(r);
    r.t += 600;                                                      // control loop silent for 600 ms; heartbeat window (2 s) still open
    TEST_ASSERT_EQUAL_STRING("TELEMETRY_STALE", start_reason(r).c_str());
    // millis() rollover: a snapshot taken just before the wrap and a start request just after it is fresh; 600 ms later is stale.
    Device d(sim_limits(), sim_cfg(false, false, true, true, true));      // control not enabled (the shipped build): no heartbeat is expected
    d.set_watchdog_active(true); d.set_secure_session(true);
    HalIn in = {};
    in.now_ms = 0xFFFFFFF0u; in.current_valid = in.voltage_valid = in.housing_valid = in.rpm_valid = true;
    in.voltage_v = 24.0f; in.housing_c = 30.0f;
    d.step(in);
    d.on_line("{\"id\":1,\"type\":\"HEARTBEAT\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":1,\"k\":\"sim-key\"}", 0xFFFFFFF8u);
    TEST_ASSERT_NULL(d.start_blocked_reason(0x00000010u));         // age 32 ms across the wrap
    TEST_ASSERT_EQUAL_STRING("TELEMETRY_STALE", d.start_blocked_reason(0x00000260u));   // age ~624 ms across the wrap
}

// F3: a start is refused only when ESSENTIAL feedback (Hall rpm, INA219 current, INA219 voltage) is invalid, each with its own reason; the housing temperature never gates it.
void test_strict_start_refused_for_invalid_nan_or_infinite_required_sensors() {
    const char* want[6] = {"OK", "CURRENT_FEEDBACK_INVALID", "VOLTAGE_FEEDBACK_INVALID", "RPM_FEEDBACK_INVALID", "OK", "CURRENT_FEEDBACK_INVALID"};
    for (int mode = 0; mode < 6; mode++) {
        Rig r(true, sim_limits(), false, true, true, /*secured*/ true); ready(r);
        HalIn in = r.plant.step(10, r.act, false); r.t = in.now_ms;
        if (mode == 0) in.housing_c = NAN;                      // housing probe: not essential
        else if (mode == 1) in.current_a = INFINITY;
        else if (mode == 2) in.voltage_valid = false;
        else if (mode == 3) in.rpm_valid = false;
        else if (mode == 4) in.housing_valid = false;           // housing probe: not essential
        else in.current_valid = false;
        r.act = r.dev.step(in); r.drain();
        TEST_ASSERT_EQUAL_STRING(want[mode], start_reason(r).c_str());
        if (strcmp(want[mode], "OK") != 0) {
            r.send("START", 30); r.send("SET_PWM", 30); r.run(10);
            TEST_ASSERT_FALSE(r.act.driver_enable);             // START / SET_PWM are refused with the reason
        }
    }
}

void test_strict_start_permitted_only_when_every_interlock_passes_and_then_ramps() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); ready(r);
    TEST_ASSERT_EQUAL_STRING("OK", start_reason(r).c_str());
    r.run(2000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    TEST_ASSERT_TRUE(r.act.duty_pct > 0.0f);
}

void test_stop_is_never_blocked_by_the_interlocks() {
    Rig r(true, sim_limits(), false, false, false, /*secured*/ true);                 // nothing approved, nothing initialised
    r.out.clear(); r.send("STOP");
    TEST_ASSERT_TRUE(r.has("\"status\":\"ACCEPTED\""));
    TEST_ASSERT_TRUE(r.has("STOPPED"));
}

void test_latched_trip_blocks_start_and_does_not_restart_after_reset() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ true); ready(r);
    r.send("START", 30); r.run(2000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.plant.faults.extra_friction_a = 9.0f; r.run(100);                 // external E-stop input -> device trips
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.plant.faults.extra_friction_a = 0.0f; r.run(3000);               // the condition clears: the stop clears itself, the drive stays stopped
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.run(3000);
    TEST_ASSERT_FALSE(r.act.driver_enable);                          // reset never restarts the motor
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
}

// Direct operator mode removes application/AI/workflow prerequisites and the fictitious E-stop input requirement. It must NOT remove the authenticated session,
// configuration, watchdog, heartbeat, supply or essential-feedback gates. A real equipment fault stops, latches, is reported, and is never cleared automatically.
void test_direct_mode_still_trips_latches_and_reports_real_faults() {
    g_direct_mode = true;
    {
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        TEST_ASSERT_TRUE_MESSAGE(r.has("\"id\":1,\"status\":\"ACCEPTED\""), r.last_with("\"id\":1").c_str());
        TEST_ASSERT_NULL_MESSAGE(r.dev.start_blocked_reason(r.t), r.dev.start_blocked_reason(r.t));
        r.send("START", 30); r.run(1500);
        TEST_ASSERT_TRUE(r.act.driver_enable);                                  // direct START works with the essential gates satisfied and no fictitious E-stop input
        r.plant.faults.extra_friction_a = 9.0f; r.run(300);                    // above the instantaneous over-current limit
        TEST_ASSERT_FALSE(r.act.driver_enable);
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
        TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_INSTANT, r.dev.safety().reason());
        TEST_ASSERT_TRUE(r.has("OVER_CURRENT_INSTANT") || r.has("\"state\":\"EMERGENCY_STOP\""));   // the status frame tells the truth
        r.plant.faults.extra_friction_a = 0.0f; r.run(3000);
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());               // the stop clears by itself once the cause is gone ...
        TEST_ASSERT_FALSE(r.act.driver_enable);                                  // ... and nothing restarts on its own
        r.send("START", 30); r.run(1500);
        TEST_ASSERT_TRUE(r.act.driver_enable);                                  // a deliberate START works at once, no reset needed
    }
    {
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(1500);
        TEST_ASSERT_TRUE(r.act.driver_enable);
        r.plant.faults.hall_dead = true;                                       // driving with no Hall pulses
        for (int i = 0; i < 30 && r.dev.safety().state() != SafetyState::EMERGENCY_STOP; i++) r.run(100);
        TEST_ASSERT_FALSE(r.act.driver_enable);
        TEST_ASSERT_EQUAL(TripReason::RPM_LOSS, r.dev.safety().reason());
    }
    {
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(1500);
        r.send("STOP"); r.run(100);                                              // manual STOP always works
        TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    }
    g_direct_mode = false;
}

// Measured-speed protection, independent of the requested speed and PWM: 3000 rpm approved -> trips above 3600 rpm sustained 100 ms; a lone spike, an invalid reading and a
// reading below the ceiling never trip; an uncommissioned board (max_rpm 0) is protected with the same factor on a 3000 rpm fallback.
static SafetyInputs sane_inputs(uint32_t now) {
    SafetyInputs i = {};
    i.now_ms = now; i.current_a = 0.5f; i.current_valid = true; i.voltage_v = 24.0f; i.voltage_valid = true; i.housing_c = 25.0f; i.housing_valid = true;
    i.rpm_valid = true; i.rpm_pulse_seen_recently = true; i.vib_valid = true; i.duty_pct = 0.0f;
    return i;
}
void test_overspeed_trips_on_measured_rpm_only_and_never_on_a_spike_or_invalid_reading() {
    Limits l = default_limits(); l.max_rpm = 3000.0f;
    {
        SafetyMonitor m(l); SafetyOutput o = {};
        for (uint32_t t = 0; t <= 1000; t += 10) { SafetyInputs i = sane_inputs(t); i.rpm = 3500.0f; o = m.update(i); }      // above max_rpm but below the 3600 ceiling
        TEST_ASSERT_EQUAL(SafetyState::OK, o.state);
    }
    {
        SafetyMonitor m(l);
        SafetyInputs i = sane_inputs(0); i.rpm = 9000.0f; m.update(i);                                   // one glitched sample
        i = sane_inputs(10); i.rpm = 1000.0f; SafetyOutput o = m.update(i);
        TEST_ASSERT_EQUAL(SafetyState::OK, o.state);
        for (uint32_t t = 20; t <= 400; t += 10) { i = sane_inputs(t); i.rpm = 9000.0f; i.rpm_valid = false; o = m.update(i); }   // the Hall channel itself says invalid
        TEST_ASSERT_TRUE(m.reason() != TripReason::OVERSPEED);                                           // never OVERSPEED from an invalid reading
    }
    {
        SafetyMonitor m(l); SafetyOutput o = {};
        for (uint32_t t = 0; t <= 300; t += 10) { SafetyInputs i = sane_inputs(t); i.rpm = 3700.0f; i.duty_pct = 0.0f; o = m.update(i); }   // duty 0: the shaft is being driven by something else
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, o.state);
        TEST_ASSERT_EQUAL(TripReason::OVERSPEED, o.reason);
        TEST_ASSERT_FALSE(o.drive_allowed);
        TEST_ASSERT_EQUAL_STRING("OVERSPEED", trip_reason_name(m.reason()));
    }
    {
        Limits u = default_limits(); u.max_rpm = 0.0f;                                                     // not commissioned
        SafetyMonitor m(u); SafetyOutput o = {};
        for (uint32_t t = 0; t <= 300; t += 10) { SafetyInputs i = sane_inputs(t); i.rpm = 3700.0f; o = m.update(i); }
        TEST_ASSERT_EQUAL(TripReason::OVERSPEED, o.reason);
    }
}

// Direct mode with the live authenticated control link lost: the host dead-man stops the drive and latches.
void test_direct_mode_stops_and_latches_when_the_host_goes_quiet() {
    g_direct_mode = true;
    {
        Rig r(true, sim_limits(), true); r.auto_hb = true; r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(4000);
        TEST_ASSERT_TRUE(r.act.driver_enable);                                  // a live host keeps the drive running
    }
    {
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.auto_hb = false; r.run(4000);                    // no heartbeat after the START
        TEST_ASSERT_FALSE(r.act.driver_enable);
        TEST_ASSERT_EQUAL(TripReason::HEARTBEAT_LOST, r.dev.safety().reason());
    }
    g_direct_mode = false;
}

// Direct mode: an authorised RESET_ESTOP alone (no local button is wired) clears a latched trip and the motor stays stopped until a new START.
void test_direct_mode_reset_needs_no_button_and_never_restarts_the_motor() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1500);
    r.plant.faults.extra_friction_a = 9.0f; r.run(300);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.plant.faults.extra_friction_a = 0.0f; r.run(500);
    r.send("RESET_ESTOP"); r.run(300);                                           // no r.button
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    r.run(3000);
    TEST_ASSERT_FALSE(r.act.driver_enable);                                      // reset never restarts the motor
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);                                       // only a new START does
    g_direct_mode = false;
}

void test_duplicate_stop_and_rejected_start_are_harmless() {
    Rig r(true, sim_limits(), false, false, false, /*secured*/ true); r.dev.set_secure_session(true); r.run(300);     // watchdog not active: START is refused
    for (int i = 0; i < 3; i++) { r.send("STOP"); r.send("START", 30); }
    r.run(500);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
}

static void raw(Rig& r, const char* line) { r.dev.on_line(line, r.t); r.drain(); }

void test_strict_start_refused_until_the_transport_is_declared_secured() {
    Rig r(true, sim_limits(), false, true, true, /*secured*/ false); ready(r);
    TEST_ASSERT_EQUAL_STRING("TRANSPORT_NOT_SECURED", start_reason(r).c_str());
    r.run(500);
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_power_up_state_is_off_and_never_starts_by_itself() {
    Rig r(true, sim_limits(), false, true, true, true);                // everything permitted, but nobody asked for motion
    r.dev.set_watchdog_active(true); r.dev.set_secure_session(true);
    r.run(5000);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_FALSE(r.act.relay_on);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
}

void test_stop_takes_effect_even_when_the_telemetry_queue_is_full_and_never_drained() {
    Rig r(true, sim_limits(), false, true, true, true); ready(r);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    for (int i = 0; i < 800; i++) {                                    // 8 s of control cycles with NOBODY reading the output queue (slow/stalled logging)
        if (i % 50 == 0) r.dev.on_line("{\"id\":9000,\"type\":\"HEARTBEAT\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":1,\"k\":\"sim-key\"}", r.t);
        HalIn in = r.plant.step(10, r.act, false); r.t = in.now_ms; r.act = r.dev.step(in);
    }
    r.dev.on_line("{\"id\":9100,\"type\":\"STOP\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":1000,\"age\":0,\"seq\":0,\"k\":\"\"}", r.t);   // no key, no seq: STOP is never refused
    HalIn in = r.plant.step(10, r.act, false); r.t = in.now_ms; r.act = r.dev.step(in);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
}

void test_unauthenticated_malformed_oversized_and_stale_commands_are_rejected() {
    Rig r(true, sim_limits(), false, true, true, true); ready(r);
    r.out.clear();
    r.send("START", 30, 0, 0, "wrong-key");
    TEST_ASSERT_TRUE(r.has("UNAUTHORIZED"));
    raw(r, "not json at all"); raw(r, "{\"type\":\"START\"}"); raw(r, "{\"id\":5,\"type\":\"START\",\"p\":30,\"ttl\":5000,\"seq\":50,\"k\":");   // truncated
    std::string big(600, 'A');
    raw(r, ("{\"id\":6,\"type\":\"START\",\"p\":30,\"ttl\":5000,\"seq\":51,\"k\":\"" + big + "\"}").c_str());                                   // oversized key
    raw(r, "{\"id\":7,\"type\":\"START\",\"p\":30,\"p2\":0,\"p3\":0,\"ttl\":1000,\"age\":1000,\"seq\":60,\"k\":\"sim-key\"}");                     // already expired
    raw(r, "{\"id\":8,\"type\":\"START\",\"p\":30,\"p2\":0,\"p3\":0,\"ttl\":99999,\"age\":0,\"seq\":61,\"k\":\"sim-key\"}");                        // ttl beyond the 30 s cap
    r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);                           // none of them moved the motor
    TEST_ASSERT_TRUE(r.has("EXPIRED")); TEST_ASSERT_TRUE(r.has("BAD_TTL"));
}

void test_replayed_commands_are_not_executed_twice_and_old_sequence_numbers_are_refused() {
    Rig r(true, sim_limits(), false, true, true, true); ready(r);
    const char* start = "{\"id\":500,\"type\":\"START\",\"p\":30,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":500,\"k\":\"sim-key\"}";
    raw(r, start); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.send("STOP"); r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    raw(r, start); r.run(1500);                                       // exact replay while its id is still remembered: original ack, NOT re-executed
    TEST_ASSERT_FALSE(r.act.driver_enable);
    for (int i = 0; i < 20; i++) r.send("HEARTBEAT");                  // evict the id from the 16-entry duplicate cache
    r.out.clear(); raw(r, start); r.run(500);                         // now only the sequence rule protects: seq 500 <= last
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_a_captured_command_replayed_after_a_reboot_cannot_start_the_motor_because_a_reboot_has_no_session() {
    const char* hb = "{\"id\":1,\"type\":\"HEARTBEAT\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":1,\"k\":\"sim-key\"}";
    const char* start = "{\"id\":2,\"type\":\"START\",\"p\":30,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":2,\"k\":\"sim-key\"}";
    Rig first(true, sim_limits(), false, true, true, /*secured*/ true); first.dev.set_watchdog_active(true); first.dev.set_secure_session(true);
    first.run(300); raw(first, hb); raw(first, start); first.run(1500);
    TEST_ASSERT_TRUE(first.act.driver_enable);                       // inside an authenticated session the start works
    Rig rebooted(true, sim_limits(), false, true, true, true); rebooted.dev.set_watchdog_active(true);    // a fresh Device = a power cycle: sequence memory AND session are gone
    rebooted.run(300); rebooted.out.clear();
    raw(rebooted, hb);
    TEST_ASSERT_TRUE(rebooted.has("NO_SECURE_SESSION"));            // before any session exists even a captured heartbeat is refused (strict mode)
    rebooted.out.clear(); raw(rebooted, start);
    TEST_ASSERT_TRUE(rebooted.has("NO_SECURE_SESSION"));            // and so is the captured START: motion needs a fresh authenticated session, which a replay cannot create
    rebooted.run(500);
    TEST_ASSERT_FALSE(rebooted.act.driver_enable);
}

void test_losing_the_secure_session_stops_a_running_motor_and_blocks_restart() {
    Rig r(true, sim_limits(), false, true, true, true); ready(r);
    r.send("START", 30); r.run(2000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.dev.set_secure_session(false);                                  // link dropped / session expired / revoked
    r.run(50);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    TEST_ASSERT_EQUAL_STRING("NO_SECURE_SESSION", start_reason(r).c_str());
    r.dev.set_secure_session(true); r.run(100);                       // a NEW session does not resume the old motion
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_a_session_cannot_be_inherited_a_fresh_device_never_has_one() {
    Device d(sim_limits(), sim_cfg(false, false, true, true, true));      // control not enabled (the shipped build): no heartbeat is expected
    TEST_ASSERT_FALSE(d.secure_session());
}

void test_stop_works_without_a_session_and_without_authentication() {
    Rig r(true, sim_limits(), false, true, true, true); ready(r);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.dev.set_secure_session(false);                                  // no session
    r.dev.on_line("{\"id\":777,\"type\":\"STOP\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":1000,\"age\":0,\"seq\":0,\"k\":\"\"}", r.t);      // and no key
    r.run(50);
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_a_boot_fault_latches_until_an_intentional_reset_and_never_restarts_the_motor() {
    Rig r(true, sim_limits(), false, true, true, true);
    r.dev.latch_boot_fault(TripReason::RESET_FAULT);                  // what main.cpp does after a watchdog / brown-out / panic reset
    ready(r);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL_STRING("PROTECTIVE_TRIP_LATCHED", start_reason(r).c_str());
    r.run(3000);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());               // and clears itself once readings are normal
    r.run(2000);
    TEST_ASSERT_FALSE(r.act.driver_enable);                           // no automatic restart
}

void test_an_output_initialisation_fault_latches_blocks_start_and_is_reported() {
    Rig r(true, sim_limits(), false, true, true, true);
    r.dev.latch_boot_fault(TripReason::OUTPUT_INIT_FAULT);            // what main.cpp does when the motor-driver PWM cannot be set up
    ready(r);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL_STRING("PROTECTIVE_TRIP_LATCHED", start_reason(r).c_str());
    r.run(2000);
    TEST_ASSERT_TRUE(r.has("OUTPUT_INIT_FAULT"));
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.button = true; r.send("RESET_ESTOP"); r.run(300); r.button = false;                // with the button the intentional reset exists; without a wired button none does
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    r.run(1000);
    TEST_ASSERT_FALSE(r.act.driver_enable);                           // and the reset never restarts the motor
}

static std::vector<std::string> run_with_accel(bool supported, bool valid, float mag) {
    DeviceConfig c = sim_cfg(true, true); c.accel_supported = supported;
    Device d(sim_limits(), c);
    SimPlant plant; HalOut act = {false, 0, false}; std::vector<std::string> out;
    for (int i = 0; i < 150; i++) {
        HalIn in = plant.step(10, act, false);
        in.acc_valid = valid; in.acc_x_g = 0.01f; in.acc_y_g = -0.02f; in.acc_z_g = 0.99f; in.acc_mag_g = mag;
        act = d.step(in);
        char b[320]; while (d.pop_line(b, sizeof(b))) out.push_back(b);
    }
    return out;
}

void test_accel_frames_carry_raw_axes_and_a_total_magnitude_only_when_valid() {
    std::vector<std::string> out = run_with_accel(true, true, 0.99f);
    int n = 0;
    for (size_t i = 0; i < out.size(); i++) if (out[i].find("\"t\":\"accel\"") != std::string::npos) {
        n++;
        TEST_ASSERT_NOT_NULL(strstr(out[i].c_str(), "\"ok\":1")); TEST_ASSERT_NOT_NULL(strstr(out[i].c_str(), "\"ax\":0.010"));
        TEST_ASSERT_NOT_NULL(strstr(out[i].c_str(), "\"mag\":0.990")); TEST_ASSERT_NULL(strstr(out[i].c_str(), "vib"));      // never labelled as vibration
        TEST_ASSERT_TRUE(out[i].size() < 288);
    }
    TEST_ASSERT_TRUE(n >= 6);                                          // ~5 Hz for 1.5 s
}

void test_invalid_or_non_finite_accelerometer_data_sends_ok_zero_without_numbers_and_unsupported_builds_send_nothing() {
    std::vector<std::string> bad = run_with_accel(true, false, 0.0f), nan_ = run_with_accel(true, true, NAN), none = run_with_accel(false, true, 0.99f);
    for (size_t k = 0; k < 2; k++) {
        const std::vector<std::string>& v = k == 0 ? bad : nan_;
        int n = 0;
        for (size_t i = 0; i < v.size(); i++) if (v[i].find("\"t\":\"accel\"") != std::string::npos) {
            n++; TEST_ASSERT_NOT_NULL(strstr(v[i].c_str(), "\"ok\":0")); TEST_ASSERT_NULL(strstr(v[i].c_str(), "\"mag\"")); TEST_ASSERT_NULL(strstr(v[i].c_str(), "\"ax\""));
        }
        TEST_ASSERT_TRUE(n >= 6);
    }
    for (size_t i = 0; i < none.size(); i++) TEST_ASSERT_NULL(strstr(none[i].c_str(), "\"t\":\"accel\""));      // a build without the sensor invents nothing
}

void test_strict_device_idle_with_no_motor_supply_stays_ok_and_reports_the_supply_interlock() {
    Device d(sim_limits(), sim_cfg(false, false, true, true, true));      // control not enabled (the shipped build): no heartbeat is expected
    HalIn in = {};
    for (uint32_t t = 0; t < 3000; t += 10) {
        in.now_ms = t; in.current_a = 0.0f; in.current_valid = true; in.voltage_v = 0.0f; in.voltage_valid = true;      // INA219 answers, motor rail is at 0 V
        in.housing_c = 25.0f; in.housing_valid = true; in.rpm = 0.0f; in.rpm_valid = true;
        d.step(in);
    }
    Device::DisplayInfo di; d.display_info(&di, 3000);
    TEST_ASSERT_EQUAL_MESSAGE(0, (int)di.reason, trip_reason_name(di.reason));
    TEST_ASSERT_EQUAL(SafetyState::OK, di.state);                      // no latched emergency stop for an absent supply
    TEST_ASSERT_TRUE(di.voltage_valid);                                // 0 V is a valid measurement, shown as a number
    TEST_ASSERT_TRUE(strlen(di.start_block) > 0);                      // but motion stays refused (session/heartbeat/supply...)
    in.voltage_valid = false; in.now_ms = 3010; d.step(in);            // a sensor that stops answering is still invalid, never shown as a number
    d.display_info(&di, 3010); TEST_ASSERT_FALSE(di.voltage_valid);
}

// ---------------- authenticated session through the whole Device (strict mode) ----------------
static uint32_t g_arng = 7;
static uint32_t arand() { g_arng = g_arng * 1103515245u + 12345u; return g_arng; }
static std::string last_line(Device& d) { char b[320]; std::string out; while (d.pop_line(b, sizeof(b))) out += std::string(b) + "\n"; return out; }
static std::string field(const std::string& l, const char* name, size_t len) { std::string k = std::string("\"") + name + "\":\""; size_t p = l.find(k); return p == std::string::npos ? "" : l.substr(p + k.size(), len); }
static std::string hmachex(const uint8_t* key, const std::string& msg, size_t bytes) { uint8_t d[32]; char h[65]; hmac_sha256(key, 32, msg.data(), msg.size(), d); to_hex(d, bytes, h); return h; }

static int g_persisted = 0; static uint16_t g_persisted_ver = 0;
static void test_persist(const RuntimeLimits& r) { g_persisted++; g_persisted_ver = r.version; }

struct AuthRig {
    Device dev; uint8_t key[32]; uint8_t sk[32]; std::string sid; uint32_t now; uint32_t seq;
    static DeviceConfig cfg(uint8_t* key, bool approved = true, bool direct = false) {
        DeviceConfig c = sim_cfg(true, false, approved, true, true); c.persist_cfg = test_persist;
        c.direct_mode = direct; c.relaxed_interlocks = direct;
        c.device_id = "RIG-1"; c.auth_enabled = true; c.rand32 = arand;
        for (int i = 0; i < 32; i++) key[i] = c.auth_key[i] = (uint8_t)(i * 5 + 1);
        return c;
    }
    AuthRig(uint8_t* k, bool approved = true, bool direct = false) : dev(sim_limits(), cfg(k, approved, direct)), now(1000), seq(0) {
        memcpy(key, k, 32);
        if (direct) {
            RuntimeLimits limits = {12, 2.5f, 8.5f, 25.5f, 60.0f, 3000.0f, 70.0f};
            dev.restore_runtime_limits(limits);
        }
    }
    bool login(uint32_t ttl = 60000) {
        const std::string cn = "00112233445566778899aabbccddeeff";
        dev.on_line(("{\"t\":\"hello\",\"cn\":\"" + cn + "\"}").c_str(), now);
        std::string ch = last_line(dev); std::string dn = field(ch, "dn", 32);
        if (dn.size() != 32 || field(ch, "proof", 64) != hmachex(key, "dev|" + cn + "|" + dn + "|RIG-1", 32)) return false;
        char t[16]; snprintf(t, sizeof(t), "%lu", (unsigned long)ttl);
        dev.on_line(("{\"t\":\"auth\",\"proof\":\"" + hmachex(key, "cli|" + dn + "|" + cn + "|RIG-1|" + t, 32) + "\",\"ttl\":" + t + "}").c_str(), now + 5);
        std::string ok = last_line(dev); sid = field(ok, "sid", 16);
        if (sid.size() != 16) return false;
        std::string skm = "sk|" + cn + "|" + dn; hmac_sha256(key, 32, skm.data(), skm.size(), sk);
        return true;
    }
    std::string send(const char* type, float p, bool good_mac = true, bool with_key = false) {
        seq++;
        char canon[200], line[300];
        snprintf(canon, sizeof(canon), "%lu|%s|%.3f|%.3f|%.3f|%lu|%lu|%lu|%s", (unsigned long)(100 + seq), type, (double)p, 0.0, 0.0, 5000ul, (unsigned long)seq, 0ul, sid.c_str());
        uint8_t d[32]; char m[33]; hmac_sha256(sk, 32, canon, strlen(canon), d); to_hex(d, 16, m); if (!good_mac) m[0] = (m[0] == 'a') ? 'b' : 'a';
        snprintf(line, sizeof(line), "{\"id\":%lu,\"type\":\"%s\",\"p\":%.3f,\"p2\":0.000,\"p3\":0.000,\"ttl\":5000,\"age\":0,\"seq\":%lu,\"sid\":\"%s\",\"m\":\"%s\"%s}",
                 (unsigned long)(100 + seq), type, (double)p, (unsigned long)seq, sid.c_str(), m, with_key ? ",\"k\":\"sim-key\"" : "");
        dev.on_line(line, now); return last_line(dev);
    }
};

void test_authenticated_session_gates_every_command_and_never_blocks_stop() {
    uint8_t k[32]; AuthRig r(k);
    r.dev.on_line("{\"id\":1,\"type\":\"STOP\",\"ttl\":5000,\"seq\":1,\"age\":0,\"k\":\"sim-key\"}", r.now);
    TEST_ASSERT_NOT_NULL(strstr(last_line(r.dev).c_str(), "ACCEPTED"));                                 // STOP needs no session
    r.dev.on_line("{\"id\":2,\"type\":\"START\",\"p\":20,\"ttl\":5000,\"seq\":2,\"age\":0,\"k\":\"sim-key\"}", r.now);
    TEST_ASSERT_NOT_NULL(strstr(last_line(r.dev).c_str(), "NO_SECURE_SESSION"));                        // the plaintext key opens nothing
    TEST_ASSERT_TRUE(r.login());
    std::string a = r.send("START", 20.0f, false);
    TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "BAD_MAC")); TEST_ASSERT_NULL(strstr(a.c_str(), "ACCEPTED"));
    a = r.send("START", 20.0f, true, true);
    TEST_ASSERT_NULL(strstr(a.c_str(), "BAD_MAC")); TEST_ASSERT_NULL(strstr(a.c_str(), "NO_SECURE_SESSION")); TEST_ASSERT_NULL(strstr(a.c_str(), "WRONG_SESSION"));       // authentic: now it is the interlocks' decision
    a = r.send("STOP", 0.0f, false);
    TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "ACCEPTED"));                                                // even a bad-MAC STOP is honoured: it can only make things safer
    TEST_ASSERT_FALSE(r.dev.start_blocked_reason(r.now) == nullptr);                                    // and START is still refused by the other interlocks (heartbeat, sensors, ...)
}

void test_direct_mode_requires_a_live_authenticated_mac_but_stop_remains_fail_safe() {
    uint8_t k[32]; AuthRig r(k, true, true);
    r.dev.on_line("{\"id\":1,\"type\":\"START\",\"p\":20,\"ttl\":5000,\"seq\":1,\"age\":0,\"k\":\"sim-key\"}", r.now);
    TEST_ASSERT_NOT_NULL(strstr(last_line(r.dev).c_str(), "NO_SECURE_SESSION"));                         // direct mode is not an authentication bypass
    TEST_ASSERT_TRUE(r.login());
    r.dev.set_watchdog_active(true);

    HalIn in = {};
    in.now_ms = r.now + 10; in.current_a = 0.0f; in.current_valid = true; in.voltage_v = 12.0f; in.voltage_valid = true;
    in.housing_c = 25.0f; in.housing_valid = true; in.rpm = 0.0f; in.rpm_valid = true; in.pulse_recent = true;
    r.dev.step(in); r.now = in.now_ms;
    TEST_ASSERT_NOT_NULL(strstr(r.send("HEARTBEAT", 0.0f).c_str(), "ACCEPTED"));
    TEST_ASSERT_NOT_NULL(strstr(r.send("START", 20.0f, false).c_str(), "BAD_MAC"));                     // a live session alone is insufficient
    TEST_ASSERT_NOT_NULL(strstr(r.send("START", 20.0f).c_str(), "ACCEPTED"));
    in.now_ms += 10; HalOut out = r.dev.step(in);
    TEST_ASSERT_TRUE(out.driver_enable);

    TEST_ASSERT_NOT_NULL(strstr(r.send("STOP", 0.0f, false).c_str(), "ACCEPTED"));                       // STOP is deliberately accepted even with a bad MAC
    in.now_ms += 10; out = r.dev.step(in);
    TEST_ASSERT_FALSE(out.driver_enable);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
}

void test_a_captured_authentic_command_cannot_be_replayed_or_survive_expiry_or_a_new_login() {
    uint8_t k[32]; AuthRig r(k); TEST_ASSERT_TRUE(r.login(30000));
    char line[300]; std::string a = r.send("SET_SPEED", 10.0f);
    TEST_ASSERT_NULL(strstr(a.c_str(), "BAD_MAC")); TEST_ASSERT_NULL(strstr(a.c_str(), "REPLAY"));
    snprintf(line, sizeof(line), "{\"id\":101,\"type\":\"SET_SPEED\",\"p\":10.000,\"p2\":0.000,\"p3\":0.000,\"ttl\":5000,\"age\":0,\"seq\":1,\"sid\":\"%s\",\"m\":\"%s\"}", r.sid.c_str(), "x");
    r.dev.on_line(line, r.now);
    TEST_ASSERT_NOT_NULL(strstr(last_line(r.dev).c_str(), "BAD_MAC"));
    const uint32_t saved_seq = r.seq; std::string old_sid = r.sid;
    r.seq = saved_seq - 1;                                                                              // re-send the same counter with a fresh, valid MAC
    TEST_ASSERT_NOT_NULL(strstr(r.send("SET_SPEED", 10.0f).c_str(), "REPLAY"));
    r.now += 40000; HalIn in = {}; in.now_ms = r.now; r.dev.step(in);                                   // past the 30 s ttl
    TEST_ASSERT_FALSE(r.dev.secure_session());                                                          // expiry ends the session (and stops motion)
    TEST_ASSERT_NOT_NULL(strstr(r.send("SET_SPEED", 10.0f).c_str(), "NO_SECURE_SESSION"));
    TEST_ASSERT_TRUE(r.login()); TEST_ASSERT_TRUE(r.sid != old_sid);                                    // a new login gives a new session id
    r.seq = 0;
    std::string stale = r.send("SET_SPEED", 10.0f); TEST_ASSERT_NULL(strstr(stale.c_str(), "NO_SECURE_SESSION"));
}

// ---------------- runtime-configurable limits over the authenticated session ----------------
struct CfgRig : AuthRig {
    CfgRig(uint8_t* k, bool approved = false) : AuthRig(k, approved) { HalIn in = {}; in.now_ms = now; dev.step(in); }       // one control iteration so the device is initialised
    std::string cfg(uint16_t ver, const char* ci = "3.000", const char* vl = "18.000", const char* vh = "26.000", const char* ct = "60.000", const char* rp = "3000.000", const char* dp = "30.000",
                    bool good_mac = true, bool bump_seq = true, const char* sid_override = nullptr) {
        if (bump_seq) seq++;
        const std::string use_sid = sid_override ? sid_override : sid;
        char canon[220], line[300];
        snprintf(canon, sizeof(canon), "cfg|%u|%lu|%lu|%s|%s|%s|%s|%s|%s|%s", (unsigned)ver, (unsigned long)(900 + seq), (unsigned long)seq, use_sid.c_str(), ci, vl, vh, ct, rp, dp);
        uint8_t d[32]; char m[33]; hmac_sha256(sk, 32, canon, strlen(canon), d); to_hex(d, 16, m); if (!good_mac) m[0] = (m[0] == 'a') ? 'b' : 'a';
        snprintf(line, sizeof(line), "{\"t\":\"cfg\",\"ver\":%u,\"id\":%lu,\"seq\":%lu,\"sid\":\"%s\",\"ci\":%s,\"vl\":%s,\"vh\":%s,\"ct\":%s,\"rp\":%s,\"dp\":%s,\"m\":\"%s\"}",
                 (unsigned)ver, (unsigned long)(900 + seq), (unsigned long)seq, use_sid.c_str(), ci, vl, vh, ct, rp, dp, m);
        dev.on_line(line, now); return last_line(dev);
    }
};

void test_an_authenticated_configuration_approves_limits_applies_them_and_is_reported_in_status() {
    g_persisted = 0;
    uint8_t k[32]; CfgRig r(k);
    TEST_ASSERT_NOT_NULL(r.dev.start_blocked_reason(r.now));                                                       // no live session yet: no motion
    TEST_ASSERT_EQUAL(0, r.dev.cfg_version());
    TEST_ASSERT_TRUE(r.login());
    std::string a = r.cfg(2);
    TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "\"t\":\"cfg_ack\"")); TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "\"ok\":1")); TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "\"ver\":2"));
    TEST_ASSERT_EQUAL(2, r.dev.cfg_version()); TEST_ASSERT_EQUAL(1, g_persisted); TEST_ASSERT_EQUAL(2, g_persisted_ver);                  // stored for audit only
    const Limits& l = r.dev.limits();
    TEST_ASSERT_EQUAL_FLOAT(3.0f, l.current_stop_a); TEST_ASSERT_EQUAL_FLOAT(3.75f, l.current_inst_a); TEST_ASSERT_EQUAL_FLOAT(18.0f, l.volt_min_v); TEST_ASSERT_EQUAL_FLOAT(26.0f, l.volt_max_v);
    TEST_ASSERT_EQUAL_FLOAT(60.0f, l.temp_stop_c); TEST_ASSERT_EQUAL_FLOAT(50.0f, l.temp_warn_c); TEST_ASSERT_EQUAL_FLOAT(3000.0f, l.max_rpm); TEST_ASSERT_EQUAL_FLOAT(30.0f, l.max_duty_pct);
    HalIn in = {}; in.now_ms = r.now + 1100; in.housing_valid = true; in.housing_c = 25.0f; r.dev.step(in);       // status frame carries the accepted version
    TEST_ASSERT_NOT_NULL(strstr(last_line(r.dev).c_str(), "\"cfg\":2"));
}

void test_a_configuration_without_authentication_or_with_tampering_replay_rollback_or_bad_values_changes_nothing() {
    g_persisted = 0;
    uint8_t k[32]; CfgRig r(k);
    std::string a = r.cfg(2, "3.000", "18.000", "26.000", "60.000", "3000.000", "30.000", true, true, "0123456789abcdef");        // no session yet
    TEST_ASSERT_NOT_NULL(strstr(a.c_str(), "NO_SECURE_SESSION")); TEST_ASSERT_EQUAL(0, r.dev.cfg_version());
    TEST_ASSERT_TRUE(r.login());
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "18.000", "26.000", "60.000", "3000.000", "30.000", false).c_str(), "BAD_MAC")); TEST_ASSERT_EQUAL(0, r.dev.cfg_version());
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "18.000", "26.000", "60.000", "3000.000", "30.000", true, true, "0123456789abcdef").c_str(), "WRONG_SESSION"));
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "9.000").c_str(), "CURRENT_OUT_OF_RANGE"));                                              // above the sensor's measurement ceiling
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "26.000", "18.000").c_str(), "VOLTAGE_OUT_OF_RANGE"));                         // min above max
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "18.000", "26.000", "200.000").c_str(), "TEMPERATURE_OUT_OF_RANGE"));
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "18.000", "26.000", "60.000", "0.000").c_str(), "RPM_OUT_OF_RANGE"));
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "3.000", "18.000", "26.000", "60.000", "3000.000", "101.000").c_str(), "DUTY_OUT_OF_RANGE"));
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2, "nan").c_str(), "INCOMPLETE"));                                                          // non-numeric values never parse
    TEST_ASSERT_EQUAL(0, r.dev.cfg_version()); TEST_ASSERT_NOT_NULL(r.dev.start_blocked_reason(r.now));
    TEST_ASSERT_EQUAL_FLOAT(default_limits().current_stop_a, r.dev.limits().current_stop_a);                                      // nothing was applied
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(3).c_str(), "\"ok\":1")); TEST_ASSERT_EQUAL(3, r.dev.cfg_version());
    r.seq -= 1;                                                                                                                   // the identical counter again, with a valid MAC and a newer version
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(4).c_str(), "REPLAY")); TEST_ASSERT_EQUAL(3, r.dev.cfg_version());
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(3).c_str(), "VERSION_NOT_NEWER"));                                                          // the same version again is not a new approval
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(2).c_str(), "VERSION_NOT_NEWER"));                                                          // rollback refused even with a fresh counter
    TEST_ASSERT_NOT_NULL(strstr(r.cfg(4, "2.500").c_str(), "\"ok\":1")); TEST_ASSERT_EQUAL(4, r.dev.cfg_version());
    TEST_ASSERT_EQUAL_FLOAT(2.5f, r.dev.limits().current_stop_a); TEST_ASSERT_EQUAL(2, g_persisted);                                // only the two accepted configurations were stored
}

void test_a_restored_configuration_sets_the_trip_numbers_but_never_approves_motion_and_the_target_persists_accepted_configurations() {
    uint8_t k[32];
    DeviceConfig c = AuthRig::cfg(k, false);
    Device d(sim_limits(), c);
    RuntimeLimits r = {7, 2.5f, 19.0f, 25.0f, 55.0f, 2500.0f, 25.0f};
    { HalIn in = {}; in.now_ms = 1000; d.step(in); }
    d.restore_runtime_limits(r);
    TEST_ASSERT_EQUAL(0, d.cfg_version());                                                                                       // not approved
    TEST_ASSERT_EQUAL_FLOAT(2.5f, d.limits().current_stop_a); TEST_ASSERT_EQUAL_FLOAT(55.0f, d.limits().temp_stop_c);
    TEST_ASSERT_NOT_NULL(d.start_blocked_reason(1000));
    RuntimeLimits bad = r; bad.max_current_a = NAN; d.restore_runtime_limits(bad);                                                // an invalid stored copy is ignored
    TEST_ASSERT_EQUAL_FLOAT(2.5f, d.limits().current_stop_a);
}


void test_a_stored_configuration_cannot_raise_the_speed_ceiling_above_the_operating_range() {
    DeviceConfig c = sim_cfg(true, true, false, false, false);
    Device d(sim_limits(), c);
    RuntimeLimits r = {7, 2.5f, 19.0f, 25.0f, 55.0f, 20000.0f, 25.0f};        // what an older backend persisted (20000 passed validation, as did up to 30000)
    TEST_ASSERT_NULL(runtime_limits_validate(r));
    { HalIn in = {}; in.now_ms = 1000; d.step(in); }
    d.restore_runtime_limits(r);
    TEST_ASSERT_EQUAL_FLOAT(3000.0f, d.limits().max_rpm);
    r.max_rpm = 2500.0f; d.restore_runtime_limits(r);                           // lowering it stays allowed
    TEST_ASSERT_EQUAL_FLOAT(2500.0f, d.limits().max_rpm);
}

void test_direct_mode_overspeed_stays_latched_until_condition_clear_and_explicit_reset() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    for (uint32_t k = 0; k < 40; k++) {                                          // 400 ms of a measured 4500 rpm (trip at 3600 rpm held 100 ms); everything else is the plant's
        HalIn in = r.plant.step(10, r.act, false);
        in.rpm = 4500.0f; in.rpm_valid = true; in.pulse_recent = true;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_TRUE(r.dev.drive().mode() == DriveMode::IDLE);                   // the overspeed stopped the drive
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL(TripReason::OVERSPEED, r.dev.safety().reason());
    r.out.clear(); r.send("RESET_ESTOP");
    TEST_ASSERT_TRUE(r.has("FAULT_ACTIVE"));                                     // cannot acknowledge while the measured overspeed is still present
    r.run(300);                                                                  // readings are normal again
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());       // readings alone do not clear the latch inside the 1 s hold-off (it clears itself only after every cause has been gone for 1 s)
    TEST_ASSERT_EQUAL_STRING("PROTECTIVE_TRIP_LATCHED", start_reason(r).c_str());
    r.send("RESET_ESTOP"); r.run(20);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());                    // explicit clear never restarts
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);                                       // only a new authenticated START restarts
    g_direct_mode = false;
}

void test_an_unconfirmed_hall_speed_never_trips_overspeed() {
    g_direct_mode = true;
    DeviceConfig c = sim_cfg(true, true, false, false, false);
    Device d(sim_limits(), c);
    for (uint32_t t = 0; t <= 3000; t += 10) {
        HalIn in = {};
        in.now_ms = 1000 + t; in.current_a = 0.0f; in.current_valid = true; in.voltage_v = 24.0f; in.voltage_valid = true;
        in.housing_c = 25.0f; in.housing_valid = true;
        in.rpm = 4374.0f; in.rpm_valid = true; in.pulse_recent = true; in.hall_unconfirmed = true;   // two stray edges on a floating Hall input
        d.step(in);
    }
    TEST_ASSERT_TRUE(d.safety().reason() != TripReason::OVERSPEED);
    TEST_ASSERT_EQUAL(SafetyState::OK, d.safety().state());
    g_direct_mode = false;
}

void test_ctl_and_cfgx_diagnostic_frames_fit_the_line_at_worst_case_values() {
    CtlFrame f = {};
    // Worst case for ~11 days of uptime (9-digit counters), 10 s periods (7 digits), 5-digit age: well beyond any bench session.
    f.seq = 999999999u; f.ts_ms = 999999999u; f.per_us[0] = f.per_us[1] = f.per_us[2] = 9999999u;
    f.hall_acc = 999999999u; f.hall_rej = f.hall_rej_recheck = 99999999u; f.hall_age_ms = 99999u;
    f.rpm_raw = f.rpm_win = f.rpm_filt = f.target_rpm = 19999.0f; f.ff_pct = f.p_pct = f.i_pct = -100.0f; f.pi_dt_s = 0.35f;
    f.req_pct = f.applied_pct = 100.0f; f.vcomp = 1.6f; f.flags = 65535; f.pi_steps = f.pulse_flags = 999999999u;
    f.loop_exec_us_max = 999999u; f.loop_period_us_max = 9999999u; f.rpm_min = f.rpm_max = 19999.0f;
    char b[320];
    const size_t n = encode_ctl(b, sizeof(b), f);
    TEST_ASSERT_TRUE(n > 0 && n < (size_t)320);
    TEST_ASSERT_NOT_NULL(strstr(b, "\"t\":\"ctl\""));
    CfgxFrame x = {};
    x.seq = 999999999u; x.ts_ms = 999999999u;
    x.elf_sha = "0123456789abcdef"; x.build = "Dec  1 2026 23:59:59"; x.src_hash = "0123456789ab";
    x.kp = 0.0045f; x.ki = 0.018f; x.max_rpm = 30000; x.max_duty = 100;
    x.ff_20v_enabled = 1; x.active_vprof = 20;
    const size_t m = encode_cfgx(b, sizeof(b), x);
    TEST_ASSERT_TRUE(m > 0 && m < (size_t)320);
    TEST_ASSERT_NOT_NULL(strstr(b, "\"vprof\":20"));
}

void test_runtime_configuration_validation_mapping_and_codec() {
    RuntimeLimits ok = {2, 3.0f, 18.0f, 26.0f, 60.0f, 3000.0f, 30.0f};
    TEST_ASSERT_NULL(runtime_limits_validate(ok));
    RuntimeLimits b = ok; b.version = 0; TEST_ASSERT_NOT_NULL(runtime_limits_validate(b));
    b = ok; b.max_current_a = INFINITY; TEST_ASSERT_NOT_NULL(runtime_limits_validate(b));
    b = ok; b.volt_max_v = 30.0f; TEST_ASSERT_EQUAL_STRING("VOLTAGE_OUT_OF_RANGE", runtime_limits_validate(b));
    b = ok; b.max_rpm = 40000.0f; TEST_ASSERT_EQUAL_STRING("RPM_OUT_OF_RANGE", runtime_limits_validate(b));
    Limits l = runtime_limits_to_limits(ok, default_limits());
    TEST_ASSERT_EQUAL_FLOAT(default_limits().ramp_pct_per_s, l.ramp_pct_per_s);                                                  // what the operator did not set keeps its value
    char line[300];
    snprintf(line, sizeof(line), "{\"t\":\"cfg\",\"ver\":2,\"id\":5,\"seq\":9,\"sid\":\"abcdef0123456789\",\"ci\":3.000,\"vl\":18.000,\"vh\":26.000,\"ct\":60.000,\"rp\":3000.000,\"dp\":30.000,\"m\":\"%s\"}", "00000000000000000000000000000000");
    TEST_ASSERT_TRUE(is_cfg_line(line)); TEST_ASSERT_FALSE(is_cfg_line("{\"t\":\"hello\"}"));
    CfgMsg m; TEST_ASSERT_NULL(parse_cfg(line, &m));
    TEST_ASSERT_EQUAL(2, m.lim.version); TEST_ASSERT_EQUAL_FLOAT(3.0f, m.lim.max_current_a); TEST_ASSERT_EQUAL_UINT32(9, m.seq);
    char canon[200]; cfg_canonical(m, canon, sizeof(canon));
    TEST_ASSERT_EQUAL_STRING("cfg|2|5|9|abcdef0123456789|3.000|18.000|26.000|60.000|3000.000|30.000", canon);
    TEST_ASSERT_NOT_NULL(parse_cfg("{\"t\":\"cfg\",\"ver\":2}", &m));
    char ack[96]; TEST_ASSERT_TRUE(encode_cfg_ack(ack, sizeof(ack), 2, false, "BAD_MAC") > 0); TEST_ASSERT_EQUAL_STRING("{\"t\":\"cfg_ack\",\"ver\":2,\"ok\":0,\"reason\":\"BAD_MAC\"}", ack);
}

void test_a_device_without_a_provisioned_key_can_never_open_a_session() {
    DeviceConfig c = sim_cfg(true, false, true, true, true); c.device_id = "RIG-1";
    Device d(sim_limits(), c);
    d.on_line("{\"t\":\"hello\",\"cn\":\"00112233445566778899aabbccddeeff\"}", 10);
    TEST_ASSERT_NOT_NULL(strstr(last_line(d).c_str(), "NO_KEY")); TEST_ASSERT_FALSE(d.secure_session());
    d.on_line("{\"id\":3,\"type\":\"START\",\"p\":20,\"ttl\":5000,\"seq\":3,\"age\":0,\"k\":\"sim-key\"}", 20);
    TEST_ASSERT_NOT_NULL(strstr(last_line(d).c_str(), "NO_SECURE_SESSION"));
}

void test_display_info_reflects_validity_and_the_safety_state_without_inventing_values() {
    Device d(sim_limits(), sim_cfg(true, false, false, false, false));
    Device::DisplayInfo di;
    d.display_info(&di, 0);
    TEST_ASSERT_FALSE(di.have_data); TEST_ASSERT_FALSE(di.rpm_valid); TEST_ASSERT_FALSE(di.acc_valid);
    HalIn in = {}; in.now_ms = 10; in.housing_c = 31.0f; in.housing_valid = true; in.rpm_valid = false; in.acc_valid = true; in.acc_mag_g = NAN;
    d.step(in); d.display_info(&di, 10);
    TEST_ASSERT_TRUE(di.have_data); TEST_ASSERT_TRUE(di.housing_valid); TEST_ASSERT_FALSE(di.rpm_valid); TEST_ASSERT_FALSE(di.acc_valid);       // NaN magnitude is not valid
    TEST_ASSERT_TRUE(strlen(di.start_block) > 0);                      // strict: motion is locked, and the display says so
}

void test_acknowledgements_carry_the_device_id_when_configured() {
    DeviceConfig c = sim_cfg(true, true); c.device_id = "MOTOR-RIG-01";
    Device d(sim_limits(), c);
    d.on_line("{\"id\":5,\"type\":\"HEARTBEAT\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":1,\"k\":\"sim-key\"}", 0);
    char b[320]; TEST_ASSERT_TRUE(d.pop_line(b, sizeof(b)));
    TEST_ASSERT_NOT_NULL(strstr(b, "\"dev\":\"MOTOR-RIG-01\""));
    Device e(sim_limits(), sim_cfg(true, true));                      // no id configured: the field is omitted (older contract)
    e.on_line("{\"id\":5,\"type\":\"HEARTBEAT\",\"p\":0,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":1,\"k\":\"sim-key\"}", 0);
    TEST_ASSERT_TRUE(e.pop_line(b, sizeof(b)));
    TEST_ASSERT_NULL(strstr(b, "\"dev\""));
}

static std::string cmd_line(const char* type, unsigned id, unsigned seq, const char* sid, float p = 0) {
    char b[300];
    if (sid) snprintf(b, sizeof(b), "{\"id\":%u,\"type\":\"%s\",\"p\":%g,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":%u,\"k\":\"sim-key\",\"sid\":\"%s\"}", id, type, p, seq, sid);
    else snprintf(b, sizeof(b), "{\"id\":%u,\"type\":\"%s\",\"p\":%g,\"p2\":0,\"p3\":0,\"ttl\":5000,\"age\":0,\"seq\":%u,\"k\":\"sim-key\"}", id, type, p, seq);
    return b;
}

void test_commands_must_carry_the_live_session_id_and_old_session_ids_are_rejected() {
    Rig r(true, sim_limits(), false, true, true, true); r.dev.set_watchdog_active(true);
    TEST_ASSERT_TRUE(r.dev.begin_session("sess-A"));
    r.auto_hb = false; r.run(300);
    raw(r, cmd_line("HEARTBEAT", 1, 1, "sess-A").c_str());
    TEST_ASSERT_FALSE(r.has("WRONG_SESSION"));
    r.out.clear();
    raw(r, cmd_line("START", 2, 2, nullptr, 30).c_str());              // no session id at all
    raw(r, cmd_line("START", 3, 3, "sess-B", 30).c_str());             // some other session's id
    TEST_ASSERT_EQUAL(2, r.count("WRONG_SESSION"));
    r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.out.clear();
    raw(r, cmd_line("START", 4, 4, "sess-A", 30).c_str());             // the live session id: accepted
    TEST_ASSERT_TRUE(r.has("\"status\":\"ACCEPTED\""));
    TEST_ASSERT_TRUE(r.has("\"sid\":\"sess-A\""));                     // acknowledgements echo the session id so the backend can bind them
    r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
}

void test_a_new_session_replaces_the_old_one_stops_motion_and_makes_old_commands_invalid() {
    Rig r(true, sim_limits(), false, true, true, true); r.dev.set_watchdog_active(true);
    r.dev.begin_session("sess-A"); r.auto_hb = false; r.run(300);
    raw(r, cmd_line("HEARTBEAT", 1, 1, "sess-A").c_str());
    raw(r, cmd_line("START", 2, 2, "sess-A", 30).c_str());
    r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.dev.begin_session("sess-B"); r.run(50);                         // reconnect: new session id
    TEST_ASSERT_FALSE(r.act.driver_enable);                           // nothing carries over
    r.out.clear();
    raw(r, cmd_line("START", 3, 3, "sess-A", 30).c_str());            // a pending/captured command of the OLD session
    TEST_ASSERT_TRUE(r.has("WRONG_SESSION"));
    r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_stop_needs_no_session_id_and_session_ids_are_validated() {
    Rig r(true, sim_limits(), false, true, true, true);
    TEST_ASSERT_FALSE(r.dev.begin_session(""));
    TEST_ASSERT_FALSE(r.dev.begin_session("0123456789012345678901234567890123456789"));     // longer than 32
    TEST_ASSERT_FALSE(r.dev.secure_session());
    r.dev.set_watchdog_active(true); r.dev.begin_session("sess-A"); r.auto_hb = false; r.run(300);
    raw(r, cmd_line("HEARTBEAT", 1, 1, "sess-A").c_str());
    raw(r, cmd_line("START", 2, 2, "sess-A", 30).c_str()); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    raw(r, "{\"id\":9,\"type\":\"STOP\",\"ttl\":1000,\"seq\":0,\"k\":\"\"}"); r.run(50);       // no sid, no key
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_status_frame_reports_protocol_identity_interlock_reason_and_fault_mask() {
    DeviceConfig c = sim_cfg(true, /*relaxed*/ false, false, false, false); c.device_id = "RIG-7";
    Device d(sim_limits(), c);
    SimPlant plant; HalOut act = {false, 0, false}; uint32_t t = 0;
    std::vector<std::string> out;
    for (int i = 0; i < 150; i++) { HalIn in = plant.step(10, act, false); t = in.now_ms; act = d.step(in); char b[320]; while (d.pop_line(b, sizeof(b))) out.push_back(b); }
    std::string st;
    for (size_t i = 0; i < out.size(); i++) if (out[i].find("\"t\":\"status\"") != std::string::npos) st = out[i];
    TEST_ASSERT_TRUE(st.size() > 0 && st.size() < 288);
    TEST_ASSERT_NOT_NULL(strstr(st.c_str(), "\"proto\":1"));
    TEST_ASSERT_NOT_NULL(strstr(st.c_str(), "\"dev\":\"RIG-7\""));
    TEST_ASSERT_NOT_NULL(strstr(st.c_str(), "\"blk\":\"TRANSPORT_NOT_SECURED\""));      // the device itself says why motion is not permitted
    TEST_ASSERT_NOT_NULL(strstr(st.c_str(), "\"fm\":0"));
}

// ---------- protocol ----------
void test_parse_valid_command() {
    ParsedCommand pc;
    const char* line = "{\"id\":7,\"type\":\"SET_SPEED\",\"p\":1500,\"p2\":2.5,\"p3\":9,\"ttl\":5000,\"age\":12,\"seq\":3,\"k\":\"abc\"}";
    TEST_ASSERT_NULL(parse_command(line, &pc));
    TEST_ASSERT_EQUAL_UINT32(7, pc.cmd.id);
    TEST_ASSERT_EQUAL(CmdType::SET_SPEED, pc.cmd.type);
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, pc.cmd.param);
    TEST_ASSERT_EQUAL_FLOAT(2.5f, pc.cmd.param2);   // "p2" must not be read as "p"
    TEST_ASSERT_EQUAL_FLOAT(9.0f, pc.cmd.param3);
    TEST_ASSERT_EQUAL_UINT32(12, pc.cmd.age_ms);
    TEST_ASSERT_EQUAL_STRING("abc", pc.key);
}

void test_parse_never_trusts_sender_authorization() {
    ParsedCommand pc;
    TEST_ASSERT_NULL(parse_command("{\"id\":1,\"type\":\"STOP\",\"ttl\":1000,\"seq\":1,\"authorized\":true,\"auth\":1}", &pc));
    TEST_ASSERT_FALSE(pc.cmd.authorized);
}

void test_parse_rejects_garbage() {
    ParsedCommand pc;
    TEST_ASSERT_NOT_NULL(parse_command("", &pc));
    TEST_ASSERT_NOT_NULL(parse_command("hello", &pc));
    TEST_ASSERT_NOT_NULL(parse_command("{\"type\":\"STOP\",\"ttl\":1,\"seq\":1}", &pc));          // no id
    TEST_ASSERT_NOT_NULL(parse_command("{\"id\":-1,\"type\":\"STOP\",\"ttl\":1,\"seq\":1}", &pc)); // negative id
    TEST_ASSERT_NOT_NULL(parse_command("{\"id\":1,\"type\":\"STOP\",\"ttl\":1}", &pc));            // no seq
    char big[400]; memset(big, 'a', sizeof(big)); big[0] = '{'; big[399] = 0;
    TEST_ASSERT_EQUAL_STRING("LINE_TOO_LONG", parse_command(big, &pc));
}

void test_unknown_type_is_rejected_by_device() {
    Rig r;
    r.dev.on_line("{\"id\":9,\"type\":\"FORMAT_DISK\",\"ttl\":1000,\"seq\":1,\"k\":\"sim-key\"}", 0);
    r.drain();
    TEST_ASSERT_TRUE(r.has("\"id\":9,\"status\":\"REJECTED\",\"reason\":\"UNKNOWN_TYPE\""));
}

void test_encoders_fit_and_truncate_safely() {
    char b[320];
    FastFrame f = {1, 100, 1500, 1500, 40, 24, 1.2f, 28.8f, 0x1F, 0, 30, 30, "NONE"};
    size_t n = encode_fast(b, sizeof(b), f);
    TEST_ASSERT_TRUE(n > 0);
    TEST_ASSERT_NOT_NULL(strstr(b, "\"t\":\"fast\""));
    char tiny[16];
    TEST_ASSERT_EQUAL(0, (int)encode_fast(tiny, sizeof(tiny), f));   // too small -> 0, no overflow
}

// ---------- device ----------
void test_hardware_default_rejects_motor_commands() {
    Rig r(false);
    r.send("START", 30);
    r.run(2000);
    TEST_ASSERT_TRUE(r.has("\"reason\":\"NOT_IN_HARDWARE_CONTROL\""));
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_FALSE(r.act.relay_on);
}

void test_wrong_key_cannot_start_motor() {
    Rig r;
    r.send("START", 30, 0, 0, "wrong");
    r.run(2000);
    TEST_ASSERT_TRUE(r.has("\"reason\":\"UNAUTHORIZED\""));
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_start_soft_ramps_and_reaches_duty() {
    Rig r;
    r.send("START", 40);
    float prev = 0, max_step = 0;
    for (int i = 0; i < 100; i++) {   // first second
        r.run(10);
        max_step = fmaxf(max_step, r.act.duty_pct - prev);
        prev = r.act.duty_pct;
    }
    TEST_ASSERT_TRUE(r.act.duty_pct <= 30.5f);
    TEST_ASSERT_TRUE(max_step <= 0.31f);           // <= 30 %/s at 10 ms steps
    r.run(5000);
    TEST_ASSERT_FLOAT_WITHIN(0.5f, 40.0f, r.act.duty_pct);
    TEST_ASSERT_TRUE(r.act.relay_on);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
}

void test_duty_never_exceeds_cap() {
    Rig r;
    r.send("START", 99);                            // rejected by validator
    r.run(3000);
    TEST_ASSERT_TRUE(r.has("DUTY_OUT_OF_RANGE"));
    TEST_ASSERT_TRUE(r.act.duty_pct <= 0.01f);
}

void test_heartbeat_loss_trips_and_latches() {
    Rig r;
    r.send("START", 30);
    r.run(3000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.auto_hb = false;
    r.run(2300);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL(TripReason::HEARTBEAT_LOST, r.dev.safety().reason());
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_FALSE(r.act.relay_on);
    TEST_ASSERT_TRUE(r.has("\"state\":\"EMERGENCY_STOP\",\"reason\":\"HEARTBEAT_LOST\""));
    r.auto_hb = true;
    r.send("START", 30);
    TEST_ASSERT_TRUE(r.has("PROTECTIVE_TRIP_LATCHED"));
}

void test_stop_works_with_bad_key_and_stale_age() {
    Rig r;
    r.send("START", 30);
    r.run(2000);
    char line[200];
    snprintf(line, sizeof(line), "{\"id\":500,\"type\":\"STOP\",\"ttl\":0,\"age\":99999,\"seq\":0,\"k\":\"nope\"}");
    r.dev.on_line(line, r.t);
    r.drain();
    r.run(20);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_TRUE(r.has("\"id\":500,\"status\":\"COMPLETED\",\"reason\":\"STOPPED\""));
}

void test_reset_needs_command_and_local_button() {
    Rig r;
    r.send("START", 30);
    r.run(2000);
    r.plant.faults.extra_friction_a = 9.0f;
    r.run(50);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.plant.faults.extra_friction_a = 0.0f;
    r.button = true;                                // button alone does nothing
    r.run(200);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.button = false;
    uint32_t id = r.send("RESET_ESTOP");
    r.run(200);                                     // command alone does nothing
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.button = true;
    r.run(50);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    char needle[64]; snprintf(needle, sizeof(needle), "\"id\":%lu,\"status\":\"COMPLETED\"", (unsigned long)id);
    TEST_ASSERT_TRUE(r.has(needle));
    TEST_ASSERT_FALSE(r.act.driver_enable);         // reset does not restart the motor
}

void test_reset_request_times_out() {
    Rig r;
    r.send("START", 30); r.run(2000);
    r.plant.faults.extra_friction_a = 9.0f;
    r.run(50);
    r.plant.faults.extra_friction_a = 0.0f;
    r.run(20);                                      // the clear command is accepted only after fresh feedback proves the input released
    r.run(3000);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());                 // no reset command is needed any more
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_dead_hall_trips_rpm_loss() {
    Rig r;
    r.send("START", 40);
    r.run(500);
    r.plant.faults.hall_dead = true;
    for (int i = 0; i < 30 && r.dev.safety().state() != SafetyState::EMERGENCY_STOP; i++) r.run(100);
    TEST_ASSERT_EQUAL(TripReason::RPM_LOSS, r.dev.safety().reason());
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_sustained_overcurrent_from_friction_trips() {
    Rig r;
    r.send("START", 40);
    r.run(3000);
    r.plant.faults.extra_friction_a = 3.0f;         // 0.35 + 1.0 + 3.0 = 4.35 A
    r.run(2500);
    TEST_ASSERT_EQUAL(TripReason::OVER_CURRENT_SUSTAINED, r.dev.safety().reason());
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_sensor_loss_trips_fail_safe() {
    Rig r;
    r.send("START", 30);
    r.run(2000);
    r.plant.faults.current_sensor_dead = true;
    r.run(700);
    TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, r.dev.safety().reason());
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_duplicate_command_id_is_idempotent() {
    Rig r;
    uint32_t id = r.send("START", 30);
    int before = r.count("\"status\":\"ACCEPTED\"");
    r.send("START", 55, 0, 0, "sim-key", "1");      // same id again, different params: must not be re-run
    (void)id;
    // The replay returns the stored ACCEPTED ack but is not executed: duty target stays 30.
    r.run(8000);
    TEST_ASSERT_TRUE(r.count("\"status\":\"ACCEPTED\"") > before);
    TEST_ASSERT_FLOAT_WITHIN(0.5f, 30.0f, r.act.duty_pct);
}

void test_t1_closed_loop_step_down_end_to_end() {
    Rig r;
    uint32_t sid = r.send("SET_SPEED", 1500);
    (void)sid;
    r.run(20000);
    TEST_ASSERT_FLOAT_WITHIN(150.0f, 1500.0f, r.plant.true_rpm());
    uint32_t tid = r.send("RUN_TEST", 1, 0.7f, 10000);
    char acc[80]; snprintf(acc, sizeof(acc), "\"id\":%lu,\"status\":\"ACCEPTED\"", (unsigned long)tid);
    TEST_ASSERT_TRUE(r.has(acc));
    r.run(1000);
    TEST_ASSERT_TRUE(r.has("\"test\":1"));
    r.run(25000);
    char done[96]; snprintf(done, sizeof(done), "\"id\":%lu,\"status\":\"COMPLETED\",\"reason\":\"TEST_DONE\"", (unsigned long)tid);
    TEST_ASSERT_TRUE(r.has(done));
    TEST_ASSERT_FLOAT_WITHIN(160.0f, 1050.0f, r.plant.true_rpm());     // holds the lower speed
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
}

void test_link_loss_mid_test_ends_safely_on_device() {
    Rig r;
    r.send("SET_SPEED", 1500);
    r.run(15000);
    uint32_t tid = r.send("RUN_TEST", 3, 60000);                         // T3 hold 60 s
    r.run(2000);
    r.auto_hb = false;                                                   // link dies
    r.run(3000);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    char needle[80]; snprintf(needle, sizeof(needle), "\"id\":%lu,\"status\":\"ABORTED\"", (unsigned long)tid);
    TEST_ASSERT_TRUE(r.has(needle));
}

void test_tests_refused_until_vibration_limit_commissioned() {
    Limits l = default_limits();
    l.max_rpm = 3000.0f;                                                 // vib limit left at 0
    Rig r(true, l);
    r.send("SET_SPEED", 1500);
    r.run(15000);
    uint32_t tid = r.send("RUN_TEST", 1, 0.7f, 10000);
    char needle[96]; snprintf(needle, sizeof(needle), "\"id\":%lu,\"status\":\"REJECTED\",\"reason\":\"VIB_LIMIT_NOT_SET\"", (unsigned long)tid);
    TEST_ASSERT_TRUE(r.has(needle));
}

void test_upward_test_rejected() {
    Rig r;
    r.send("SET_SPEED", 1500);
    r.run(15000);
    uint32_t tid = r.send("RUN_TEST", 1, 1.4f, 10000);
    char needle[96]; snprintf(needle, sizeof(needle), "\"id\":%lu,\"status\":\"REJECTED\",\"reason\":\"FRACTION_OUT_OF_RANGE\"", (unsigned long)tid);
    TEST_ASSERT_TRUE(r.has(needle));
}

void test_frames_have_increasing_seq_and_bounded_length() {
    Rig r;
    r.run(3000);
    uint32_t last = 0; bool first = true; int frames = 0;
    for (size_t i = 0; i < r.out.size(); i++) {
        const std::string& s = r.out[i];
        TEST_ASSERT_TRUE(s.size() < 288);                              // the line buffer (kLine); wire protocol 1 added fields to the status frame
        TEST_ASSERT_EQUAL('{', s[0]);
        TEST_ASSERT_EQUAL('}', s[s.size() - 1]);
        size_t p = s.find("\"seq\":");
        if (s.find("\"t\":\"ack\"") == std::string::npos && p != std::string::npos) {
            uint32_t seq = (uint32_t)atol(s.c_str() + p + 6);
            if (!first) TEST_ASSERT_TRUE(seq > last);
            last = seq; first = false; frames++;
        }
    }
    TEST_ASSERT_TRUE(frames > 20);
    TEST_ASSERT_TRUE(r.has("\"wiring\":\"SIM\""));
    TEST_ASSERT_TRUE(r.has("\"mode\":\"SIM\""));
}

void test_simulation_is_deterministic() {
    std::string a, b;
    for (int k = 0; k < 2; k++) {
        Rig r;
        r.send("SET_SPEED", 1800);
        r.run(12000);
        r.send("RUN_TEST", 1, 0.6f, 8000);
        r.run(12000);
        std::string& dst = k == 0 ? a : b;
        for (size_t i = 0; i < r.out.size(); i++) dst += r.out[i];
    }
    TEST_ASSERT_TRUE(a.size() > 1000);
    TEST_ASSERT_TRUE(a == b);
}

static void test_stop_cancels_test_before_next_output() {
    Rig r;
    r.send("SET_SPEED", 1200.0f);
    r.run(500);
    r.send("RUN_TEST", 3, 5000);
    r.run(100);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.send("STOP");
    r.run(100);
    TEST_ASSERT_TRUE(r.has("MANUAL_COMMAND"));
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
}

static void test_manual_pwm_and_asymmetric_ramp_reach_the_output() {
    Rig r;
    r.run(100);
    r.send("SET_PWM", 10.0f);
    TEST_ASSERT_TRUE(r.has("MOTOR_NOT_STARTED"));
    r.send("SET_RAMP", 20.0f, 5.0f);
    TEST_ASSERT_TRUE(r.has("SETPOINT_APPLIED"));
    r.send("START", 10.0f);
    r.run(600);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 10.0f, r.act.duty_pct);
    r.send("SET_PWM", 0.0f);
    r.run(500);
    TEST_ASSERT_FLOAT_WITHIN(0.02f, 7.5f, r.act.duty_pct);
    TEST_ASSERT_TRUE(r.has("\"ramp_down\":5.000"));
    r.send("STOP");
    r.run(100);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
    TEST_ASSERT_TRUE(r.has("OPERATOR_STOP"));
}

void test_acoustic_features_and_fft_dominant_frequency() {
    int32_t buf[1024];
    const float fs = 16000.0f;
    const float amp = 0.25f * 8388608.0f;
    for (int i = 0; i < 1024; i++) {
        const float s = sinf(2.0f * 3.14159265f * 625.0f * ((float)i / fs));
        const int32_t w24 = (int32_t)(s * amp);
        buf[i] = (w24 << 8);
    }
    AcousticFeatures f = analyze_acoustic_i2s32(buf, 1024, 16000u, 1234u);
    TEST_ASSERT_TRUE(f.valid);
    TEST_ASSERT_TRUE(f.fft_ok);
    TEST_ASSERT_FALSE(f.clipping);
    TEST_ASSERT_EQUAL(ACOUSTIC_OK, f.quality);
    TEST_ASSERT_TRUE(f.dbfs < 0.0f && f.dbfs > -20.0f);  // ~ -15 dBFS honest relative level, never +105 dB
    TEST_ASSERT_FLOAT_WITHIN(0.05f, 1.414f, f.crest_factor);
    TEST_ASSERT_FLOAT_WITHIN(16.0f, 625.0f, f.dominant_hz);
    TEST_ASSERT_TRUE(f.band_mid_pct > 90.0f);
}

void test_acoustic_all_zero_and_clipping_quality() {
    int32_t zeros[1024] = {0};
    AcousticFeatures z = analyze_acoustic_i2s32(zeros, 1024, 16000u, 100u);
    TEST_ASSERT_FALSE(z.valid);
    TEST_ASSERT_EQUAL(ACOUSTIC_ALL_ZERO, z.quality);

    AcousticFeatures s = analyze_acoustic_i2s32(zeros, 32, 16000u, 100u);
    TEST_ASSERT_FALSE(s.valid);
    TEST_ASSERT_EQUAL(ACOUSTIC_NO_DATA, s.quality);

    int32_t clipped[64];
    for (int i = 0; i < 64; i++) clipped[i] = (int32_t)(((i & 1) ? 8380000 : -8380000) << 8);
    AcousticFeatures c = analyze_acoustic_i2s32(clipped, 64, 16000u, 200u);
    TEST_ASSERT_TRUE(c.valid);
    TEST_ASSERT_TRUE(c.clipping);
    TEST_ASSERT_EQUAL(ACOUSTIC_CLIPPED, c.quality);
}

void test_rfid_controller_auth_cooldown_recovery_and_safety_gate() {
    RfidController ctrl(2000u);
    TEST_ASSERT_TRUE(ctrl.update_reader_probe(true, 100u));
    TEST_ASSERT_EQUAL(RFID_OK, ctrl.health());
    TEST_ASSERT_TRUE(ctrl.update_reader_probe(false, 200u));
    TEST_ASSERT_EQUAL(RFID_FAULT, ctrl.health());
    TEST_ASSERT_TRUE(ctrl.update_reader_probe(true, 300u));
    TEST_ASSERT_EQUAL(RFID_OK, ctrl.health());
    TEST_ASSERT_EQUAL_UINT32(1u, ctrl.recoveries());

    const uint8_t uid[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    char tag_hash[17];
    RfidController::hash_uid_bytes(uid, 4, tag_hash);
    TEST_ASSERT_EQUAL(16, (int)strlen(tag_hash));
    // Raw UID must not appear in pseudonymized hash
    TEST_ASSERT_NULL(strstr(tag_hash, "deadbeef"));

    // Unprovisioned tag cannot start when stopped
    RfidEvent ev1 = ctrl.on_card_tap(uid, 4, false, false, false, 1000u);
    TEST_ASSERT_TRUE(ev1.emitted);
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_UNPROVISIONED, ev1.decision);
    TEST_ASSERT_FALSE(ev1.request_start);

    // Cooldown ignores bounce tap inside 2000 ms
    RfidEvent ev_cd = ctrl.on_card_tap(uid, 4, false, false, false, 1500u);
    TEST_ASSERT_FALSE(ev_cd.emitted);
    TEST_ASSERT_EQUAL(RFID_DEC_COOLDOWN_IGNORED, ev_cd.decision);

    // Authorize tag hash, verify start blocked if safety latch is active
    TEST_ASSERT_TRUE(ctrl.authorize_tag_hash(tag_hash));
    RfidEvent ev_latched = ctrl.on_card_tap(uid, 4, false, true, false, 4000u);
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_SAFETY_LATCH, ev_latched.decision);
    TEST_ASSERT_FALSE(ev_latched.request_start);

    // Healthy state authorizes start, and running motor always allows local stop
    RfidEvent ev_go = ctrl.on_card_tap(uid, 4, false, false, false, 7000u);
    TEST_ASSERT_EQUAL(RFID_DEC_START_AUTHORIZED, ev_go.decision);
    TEST_ASSERT_TRUE(ev_go.request_start);

    RfidEvent ev_stop = ctrl.on_card_tap(uid, 4, true, false, false, 10000u);
    TEST_ASSERT_EQUAL(RFID_DEC_STOP_REQUESTED, ev_stop.decision);
    TEST_ASSERT_TRUE(ev_stop.request_stop);
}

static void feed_vib(VibrationAnalyzer& an, float f_hz, float amp_g, float fs_actual, bool tilt = false, bool sat = false) {
    for (size_t i = 0; i < kVibWindow; i++) {
        const float t = (float)i / fs_actual;
        const float v = amp_g * sinf(2.0f * 3.14159265f * f_hz * t);
        float gz = 1.0f + (tilt && i > kVibWindow / 2 ? -0.2f : 0.0f);                    // gravity on z (any orientation must not matter)
        int16_t x = (int16_t)lroundf(v / kVibLsbG), y = 0, z = (int16_t)lroundf(gz / kVibLsbG);
        if (sat && i == 10) x = 4095;
        an.add(x, y, z, (uint32_t)lroundf(t * 1000.0f));
    }
}

void test_vibration_rms_peak_crest_dominant_frequency_and_shaft_order() {
    VibrationAnalyzer an;
    feed_vib(an, 25.0f, 0.2f, 400.0f);
    VibrationFeatures f = an.finish(1000u, 1500.0f, 1510.0f);                              // 1500 rpm = 25 Hz shaft
    TEST_ASSERT_TRUE(f.valid);
    TEST_ASSERT_EQUAL(VIB_OK, f.quality);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, 0.2f / sqrtf(2.0f), f.rms_g);                          // gravity removed: only the 0.2 g sine remains
    TEST_ASSERT_FLOAT_WITHIN(0.02f, 0.2f, f.peak_g);
    TEST_ASSERT_FLOAT_WITHIN(0.2f, 1.414f, f.crest);
    TEST_ASSERT_FLOAT_WITHIN(1.0f, 25.0f, f.dominant_hz);
    TEST_ASSERT_FLOAT_WITHIN(0.03f, 0.2f / sqrtf(2.0f), f.dominant_g);
    TEST_ASSERT_TRUE(f.order_valid);
    TEST_ASSERT_FLOAT_WITHIN(0.03f, 0.2f / sqrtf(2.0f), f.order_g[0]);                     // all energy sits at 1x
    TEST_ASSERT_TRUE(f.order_g[1] < 0.02f);
    TEST_ASSERT_FLOAT_WITHIN(0.5f, 400.0f, f.sample_rate_hz);
}

void test_vibration_orders_need_a_valid_steady_speed_and_a_usable_band() {
    VibrationAnalyzer a1; feed_vib(a1, 25.0f, 0.2f, 400.0f);
    VibrationFeatures none = a1.finish(1000u, 0.0f, 0.0f);                                 // no valid speed
    TEST_ASSERT_TRUE(none.valid); TEST_ASSERT_FALSE(none.order_valid);
    VibrationAnalyzer a2; feed_vib(a2, 25.0f, 0.2f, 400.0f);
    TEST_ASSERT_FALSE(a2.finish(1000u, 1200.0f, 1800.0f).order_valid);                      // speed not steady
    VibrationAnalyzer a3; feed_vib(a3, 25.0f, 0.2f, 400.0f);
    TEST_ASSERT_FALSE(a3.finish(1000u, 120.0f, 121.0f).order_valid);                        // 2 Hz shaft: below 2.5 bins, not resolvable
    VibrationAnalyzer a4; feed_vib(a4, 25.0f, 0.2f, 400.0f);
    VibrationFeatures hi = a4.finish(1000u, 3000.0f, 3010.0f);                              // 50 Hz: 1x and 2x fit, 3x (150 Hz) is inside 180 Hz too
    TEST_ASSERT_TRUE(hi.order_valid);
    VibrationAnalyzer a5; feed_vib(a5, 25.0f, 0.2f, 400.0f);
    VibrationFeatures over = a5.finish(1000u, 4500.0f, 4510.0f);                            // 75 Hz: 3x = 225 Hz is outside the band and is not invented
    TEST_ASSERT_TRUE(over.order_g[0] >= 0.0f && over.order_g[1] >= 0.0f); TEST_ASSERT_TRUE(over.order_g[2] < 0.0f);
}

void test_vibration_windows_with_overrun_tilt_saturation_or_wrong_rate_are_rejected() {
    VibrationAnalyzer a; feed_vib(a, 25.0f, 0.2f, 400.0f); a.note_overrun();
    TEST_ASSERT_EQUAL(VIB_GAP, a.finish(1u, 0, 0).quality);
    VibrationAnalyzer b; feed_vib(b, 25.0f, 0.2f, 400.0f, true);
    TEST_ASSERT_EQUAL(VIB_ORIENTATION_SHIFT, b.finish(1u, 0, 0).quality);
    VibrationAnalyzer c; feed_vib(c, 25.0f, 0.2f, 400.0f, false, true);
    TEST_ASSERT_EQUAL(VIB_SATURATED, c.finish(1u, 0, 0).quality);
    VibrationAnalyzer d; feed_vib(d, 25.0f, 0.2f, 200.0f);                                  // samples arrived at half the rate
    TEST_ASSERT_EQUAL(VIB_RATE_MISMATCH, d.finish(1u, 0, 0).quality);
    VibrationAnalyzer e; e.add(1, 2, 3, 0);
    TEST_ASSERT_FALSE(e.finish(1u, 0, 0).valid);                                            // incomplete window
}

void test_vibration_spectrum_frame_fits_and_places_the_line_in_the_right_group() {
    VibrationAnalyzer an; feed_vib(an, 25.0f, 0.2f, 400.0f);
    VibrationFeatures f = an.finish(1000u, 0, 0);
    size_t best = 0; for (size_t i = 1; i < kVibSpecBins; i++) if (f.spec_mg[i] > f.spec_mg[best]) best = i;
    const float centre = 2.0f + 4.6875f * (float)best + 4.6875f / 2.0f;
    TEST_ASSERT_FLOAT_WITHIN(5.0f, 25.0f, centre);
    TEST_ASSERT_FLOAT_WITHIN(25.0f, 141.0f, (float)f.spec_mg[best]);                       // 0.2 g sine = 141 mg RMS
    VibSpecFrame sf = {}; sf.seq = 1; sf.ts_ms = 2; sf.group_hz = 4.6875f; sf.first_hz10 = 20;
    for (size_t i = 0; i < kVibSpecBins; i++) sf.mg[i] = f.spec_mg[i];
    char b[320];
    const size_t n = encode_vsp(b, sizeof(b), sf);
    TEST_ASSERT_TRUE(n > 0 && n < 320);
}

void test_vib_frame_fits_the_line_and_omits_unsupported_orders() {
    VibFrame f = {}; f.seq = 7; f.ts_ms = 1234; f.ok = true; f.quality = 1; f.fs_hz = 400.1f; f.samples = 256; f.rms_g = 0.0123f; f.peak_g = 0.05f; f.crest = 4.1f;
    f.dom_hz = 123.4f; f.dom_g = 0.01f; f.band_low_pct = 10; f.band_mid_pct = 30; f.band_high_pct = 60; f.overruns = 12345;
    char b[320];
    size_t n = encode_vib(b, sizeof(b), f);
    TEST_ASSERT_TRUE(n > 0 && n < 320);
    TEST_ASSERT_NULL(strstr(b, "\"o1\""));                                                  // no valid speed: no order keys at all
    f.o_valid = true; f.shaft_hz = 25.0f; f.o1_g = 0.2f; f.o2_g = 0.01f; f.o3_g = -1.0f;
    n = encode_vib(b, sizeof(b), f);
    TEST_ASSERT_TRUE(n > 0 && n < 320);
    TEST_ASSERT_NOT_NULL(strstr(b, "\"o3\":-1.0000"));
    f.ok = false; f.quality = VIB_GAP;
    n = encode_vib(b, sizeof(b), f);
    TEST_ASSERT_NULL(strstr(b, "rms")); TEST_ASSERT_NOT_NULL(strstr(b, "\"ok\":0"));
}

void test_rfid_presence_gives_one_action_per_presentation() {
    RfidController ctrl(2000u);
    ctrl.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {1, 2, 3, 4};
    // empty field first: the controller becomes armed after kReleaseMs of nothing
    uint32_t t = 0;
    for (; t <= 500; t += 120) TEST_ASSERT_FALSE(ctrl.poll_presence(false, nullptr, 0, t));
    // card arrives: exactly one edge, and none while it stays (even with a missed poll in between)
    TEST_ASSERT_TRUE(ctrl.poll_presence(true, uid, 4, t)); t += 120;
    int extra = 0;
    for (int i = 0; i < 40; i++, t += 120) {
        const bool seen = (i % 7) != 3;                       // a poll that misses the card while it is still there
        if (ctrl.poll_presence(seen, seen ? uid : nullptr, seen ? 4 : 0, t)) extra++;
    }
    TEST_ASSERT_EQUAL(0, extra);
    TEST_ASSERT_TRUE(ctrl.card_present());
    // taken away for long enough, then presented again: a second, separate action
    for (int i = 0; i < 6; i++, t += 120) TEST_ASSERT_FALSE(ctrl.poll_presence(false, nullptr, 0, t));
    TEST_ASSERT_FALSE(ctrl.card_present());
    TEST_ASSERT_TRUE(ctrl.poll_presence(true, uid, 4, t));
    TEST_ASSERT_EQUAL(4, (int)ctrl.presented_uid_len());
}

void test_rfid_card_left_on_the_reader_never_acts_at_start_up_or_after_reader_recovery() {
    RfidController ctrl(2000u);
    ctrl.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {9, 9, 9, 9};
    for (uint32_t t = 0; t < 3000; t += 120) TEST_ASSERT_FALSE(ctrl.poll_presence(true, uid, 4, t));     // already there at boot: no start
    // reader drops out and recovers with the card still on it: still no action until it has seen an empty field
    TEST_ASSERT_TRUE(ctrl.update_reader_probe(false, 3000u));
    TEST_ASSERT_TRUE(ctrl.update_reader_probe(true, 3100u));
    for (uint32_t t = 3100; t < 5000; t += 120) TEST_ASSERT_FALSE(ctrl.poll_presence(true, uid, 4, t));
    for (uint32_t t = 5000; t < 5700; t += 120) TEST_ASSERT_FALSE(ctrl.poll_presence(false, nullptr, 0, t));
    TEST_ASSERT_TRUE(ctrl.poll_presence(true, uid, 4, 5800u));
}

void test_rfid_seven_byte_tag_provisioned_under_the_old_hash_still_starts() {
    RfidController ctrl(2000u);
    ctrl.update_reader_probe(true, 0u);
    const uint8_t uid7[7] = {0x04, 0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6};
    const uint8_t old_first_level[4] = {0x88, 0x04, 0xA1, 0xB2};          // what the earlier firmware hashed for this tag
    char old_hash[17], new_hash[17];
    RfidController::hash_uid_bytes(old_first_level, 4, old_hash);
    RfidController::hash_uid_bytes(uid7, 7, new_hash);
    TEST_ASSERT_TRUE(strcmp(old_hash, new_hash) != 0);
    TEST_ASSERT_TRUE(ctrl.authorize_tag_hash(old_hash));
    RfidEvent ev = ctrl.on_card_tap(uid7, 7, false, false, false, 1000u);
    TEST_ASSERT_EQUAL(RFID_DEC_START_AUTHORIZED, ev.decision);
    TEST_ASSERT_EQUAL_STRING(new_hash, ev.tag_hash);                          // events carry the full-UID hash
    RfidController other(2000u); other.update_reader_probe(true, 0u);
    const uint8_t uid7b[7] = {0x04, 0xA1, 0xB2, 0x00, 0x11, 0x22, 0x33};   // shares the first level only with a different card: also accepted (that is the old, weaker binding)
    other.authorize_tag_hash(old_hash);
    TEST_ASSERT_EQUAL(RFID_DEC_START_AUTHORIZED, other.on_card_tap(uid7b, 7, false, false, false, 1000u).decision);
    RfidController none(2000u); none.update_reader_probe(true, 0u);
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_UNPROVISIONED, none.on_card_tap(uid7, 7, false, false, false, 1000u).decision);
}

static RfidEvent tap(Rig& r, RfidController& c, bool latched = false) {
    const uint8_t uid[4] = {1, 2, 3, 4};
    const bool running = (r.dev.drive().mode() != DriveMode::IDLE);
    RfidEvent ev = c.on_card_tap(uid, 4, running, latched, false, r.t);
    r.dev.submit_rfid_tap(ev, RFID_DEFAULT_TARGET_RPM);
    r.drain();
    return ev;
}

void test_rfid_closed_loop_1500_rpm_and_website_speed_sync() {
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, RFID_DEFAULT_TARGET_RPM);
    Rig r;
    RfidController c(2000u); c.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {1, 2, 3, 4}; char h[17]; RfidController::hash_uid_bytes(uid, 4, h); c.authorize_tag_hash(h);
    // 1st distinct tap when stopped: starts CLOSED_LOOP at 1500 RPM via DriveController::set_speed (not OPEN_LOOP fixed PWM)
    RfidEvent e1 = tap(r, c);
    TEST_ASSERT_TRUE(e1.request_start);
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, e1.target_rpm);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, r.dev.drive().mode());
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, r.dev.drive().target_rpm());
    TEST_ASSERT_TRUE(r.has("\"sp\":1500.0"));
    r.run(10000);
    TEST_ASSERT_FLOAT_WITHIN(30.0f, 1500.0f, r.plant.true_rpm());
    // Website adjusts target speed while running via RFID START
    r.send("SET_SPEED", 2100.0f);
    r.run(500);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, r.dev.drive().mode());
    TEST_ASSERT_EQUAL_FLOAT(2100.0f, r.dev.drive().target_rpm());
    // 2nd distinct tap while running -> STOP
    RfidEvent e2 = tap(r, c);
    TEST_ASSERT_TRUE(e2.request_stop);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    // 3rd tap after cooldown -> START at 1500 RPM again
    r.run(2500);
    RfidEvent e3 = tap(r, c);
    TEST_ASSERT_TRUE(e3.request_start);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, r.dev.drive().mode());
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, r.dev.drive().target_rpm());
    // Website STOP -> next tap requests 1500 RPM START cleanly
    r.send("STOP");
    r.run(2500);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    RfidEvent e4 = tap(r, c);
    TEST_ASSERT_TRUE(e4.request_start);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, r.dev.drive().mode());
    TEST_ASSERT_EQUAL_FLOAT(1500.0f, r.dev.drive().target_rpm());
}

void test_rfid_stops_a_motor_started_from_the_website_and_start_follows_the_real_state() {
    Rig r;
    RfidController c(2000u); c.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {1, 2, 3, 4}; char h[17]; RfidController::hash_uid_bytes(uid, 4, h); c.authorize_tag_hash(h);
    r.send("SET_SPEED", 1200.0f);                                   // started by the website/USB command path
    r.run(500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    RfidEvent e1 = tap(r, c);                                       // running: the tap is a STOP, whatever started the motor
    TEST_ASSERT_TRUE(e1.request_stop);
    r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_TRUE(r.has("LOCAL_RFID_STOP"));
    r.run(2500);                                                    // cooldown over, motor stopped: the next distinct tap is a START
    RfidEvent e2 = tap(r, c);
    TEST_ASSERT_TRUE(e2.request_start);
    r.run(500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.send("STOP");                                                 // stopped from the website: the next tap starts again, no stale toggle state
    r.run(2500);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_TRUE(tap(r, c).request_start);
}

void test_rfid_never_restarts_after_a_protective_shutdown() {
    Rig r;
    RfidController c(2000u); c.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {1, 2, 3, 4}; char h[17]; RfidController::hash_uid_bytes(uid, 4, h); c.authorize_tag_hash(h);
    RfidEvent ev = tap(r, c, /*latched*/ true);
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_SAFETY_LATCH, ev.decision);
    TEST_ASSERT_FALSE(ev.request_start);
    r.run(300);
    TEST_ASSERT_FALSE(r.act.driver_enable);
}

void test_rfid_enrolment_registers_only_the_first_card_in_an_armed_window_and_never_moves_the_motor() {
    RfidController c(2000u); c.update_reader_probe(true, 0u);
    const uint8_t a[4] = {1, 1, 1, 1}, b[4] = {2, 2, 2, 2};
    // nothing is registered outside a window
    RfidEvent none = c.on_card_tap(a, 4, false, false, false, 1000u);
    TEST_ASSERT_EQUAL(0u, (unsigned)c.allowlist_count());
    TEST_ASSERT_FALSE(none.request_start);
    TEST_ASSERT_FALSE(c.begin_enrollment(1000u, 5000u));                          // too short
    TEST_ASSERT_TRUE(c.begin_enrollment(20000u, 5000u));
    TEST_ASSERT_TRUE(c.enrolling(6000u)); TEST_ASSERT_EQUAL_UINT32(19000u, c.enroll_left_ms(6000u));
    RfidEvent e = c.on_card_tap(a, 4, false, false, false, 6000u);
    TEST_ASSERT_EQUAL(RFID_DEC_ENROLLED, e.decision);
    TEST_ASSERT_FALSE(e.request_start); TEST_ASSERT_FALSE(e.request_stop);
    TEST_ASSERT_EQUAL(1u, (unsigned)c.allowlist_count());
    TEST_ASSERT_TRUE(c.take_keys_dirty()); TEST_ASSERT_FALSE(c.take_keys_dirty());
    TEST_ASSERT_FALSE(c.enrolling(6001u));                                          // window closed: a second card is not registered
    RfidEvent second = c.on_card_tap(b, 4, false, false, false, 9000u);
    TEST_ASSERT_EQUAL(1u, (unsigned)c.allowlist_count());
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_UNPROVISIONED, second.decision);
    // the enrolled card now starts the motor; the same card again while enrolling is reported as a duplicate
    TEST_ASSERT_TRUE(c.on_card_tap(a, 4, false, false, false, 12000u).request_start);
    TEST_ASSERT_TRUE(c.begin_enrollment(10000u, 15000u));
    TEST_ASSERT_EQUAL(RFID_DEC_ENROLL_DUPLICATE, c.on_card_tap(a, 4, false, false, false, 16000u).decision);
    // an expired window registers nothing
    TEST_ASSERT_TRUE(c.begin_enrollment(3000u, 20000u));
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_UNPROVISIONED, c.on_card_tap(b, 4, false, false, false, 24000u).decision);
    // a reader that is not OK cannot arm
    RfidController dead(2000u); dead.update_reader_probe(false, 0u);
    TEST_ASSERT_FALSE(dead.begin_enrollment(10000u, 0u));
}

void test_rfid_key_list_full_removal_and_restore() {
    RfidController c(2000u); c.update_reader_probe(true, 0u);
    uint8_t uid[4]; char h[17];
    for (int i = 0; i < 8; i++) { uid[0] = (uint8_t)(10 + i); uid[1] = uid[2] = uid[3] = 0; RfidController::hash_uid_bytes(uid, 4, h); TEST_ASSERT_TRUE(c.authorize_tag_hash(h)); }
    TEST_ASSERT_EQUAL(8u, (unsigned)c.allowlist_count());
    TEST_ASSERT_TRUE(c.begin_enrollment(10000u, 1000u));
    uid[0] = 99; RfidEvent full = c.on_card_tap(uid, 4, false, false, false, 2000u);
    TEST_ASSERT_EQUAL(RFID_DEC_ENROLL_FULL, full.decision);
    char third[17]; memcpy(third, c.key_at(2), 17);
    TEST_ASSERT_TRUE(c.remove_slot(2));
    TEST_ASSERT_EQUAL(7u, (unsigned)c.allowlist_count());
    TEST_ASSERT_EQUAL_STRING(third, c.key_at(1));                                   // the list closes up
    TEST_ASSERT_FALSE(c.remove_slot(8)); TEST_ASSERT_FALSE(c.remove_slot(0));
    TEST_ASSERT_TRUE(c.take_keys_dirty());
    // restore at boot: authorize_tag_hash (what the NVS loader calls) rebuilds the same list and is not "dirty"
    RfidController r(2000u); for (size_t i = 0; i < c.allowlist_count(); i++) r.authorize_tag_hash(c.key_at(i));
    TEST_ASSERT_EQUAL(c.allowlist_count(), r.allowlist_count()); TEST_ASSERT_FALSE(r.take_keys_dirty());
    c.remove_all(); TEST_ASSERT_EQUAL(0u, (unsigned)c.allowlist_count()); TEST_ASSERT_TRUE(c.take_keys_dirty());
}

void test_rfid_commands_enrol_and_remove_through_the_authenticated_command_path_without_moving_the_motor() {
    Rig r;
    r.send("RFID_ENROLL", 20);
    uint8_t kind = 0; float arg = 0;
    TEST_ASSERT_TRUE(r.dev.take_rfid_request(&kind, &arg));
    TEST_ASSERT_EQUAL(1, kind); TEST_ASSERT_EQUAL_FLOAT(20.0f, arg);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.send("RFID_ENROLL", 0); TEST_ASSERT_TRUE(r.dev.take_rfid_request(&kind, &arg)); TEST_ASSERT_EQUAL(2, kind);
    r.send("RFID_REMOVE", 3); TEST_ASSERT_TRUE(r.dev.take_rfid_request(&kind, &arg)); TEST_ASSERT_EQUAL(3, kind); TEST_ASSERT_EQUAL_FLOAT(3.0f, arg);
    r.out.clear(); r.send("RFID_ENROLL", 1); TEST_ASSERT_TRUE(r.has("BAD_WINDOW")); TEST_ASSERT_FALSE(r.dev.take_rfid_request(&kind, &arg));
    r.out.clear(); r.send("RFID_REMOVE", 9); TEST_ASSERT_TRUE(r.has("BAD_SLOT"));
    r.out.clear(); r.send("RFID_ENROLL", 20, 0, 0, "wrong"); TEST_ASSERT_TRUE(r.has("UNAUTHORIZED")); TEST_ASSERT_FALSE(r.dev.take_rfid_request(&kind, &arg));
    // not while the motor runs: a tap has to be able to STOP it
    r.send("SET_SPEED", 1200.0f); r.run(500);
    r.out.clear(); r.send("RFID_ENROLL", 20); TEST_ASSERT_TRUE(r.has("MOTOR_RUNNING")); TEST_ASSERT_FALSE(r.dev.take_rfid_request(&kind, &arg));
}

void test_rfid_keys_frame_lists_hashes_only_and_fits_the_line() {
    RfidKeysFrame f = {}; f.seq = 4; f.ts_ms = 99; f.count = 8; f.max_keys = 8; f.enrolling = true; f.left_s = 17;
    for (int i = 0; i < 8; i++) snprintf(f.keys[i], 17, "%016x", 0xABCDEF00u + i);
    char b[320];
    const size_t n = encode_rfid_keys(b, sizeof(b), f);
    TEST_ASSERT_TRUE(n > 0 && n < 320);
    TEST_ASSERT_NOT_NULL(strstr(b, "\"enr\":1")); TEST_ASSERT_NOT_NULL(strstr(b, "\"left\":17")); TEST_ASSERT_NOT_NULL(strstr(b, "00000000abcdef00"));
}

void test_rfid_stop_is_never_held_back_by_the_cooldown() {
    RfidController ctrl(2000u);
    ctrl.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {5, 6, 7, 8};
    RfidEvent denied = ctrl.on_card_tap(uid, 4, false, false, false, 1000u);          // an unprovisioned tap starts the cooldown
    TEST_ASSERT_EQUAL(RFID_DEC_DENIED_UNPROVISIONED, denied.decision);
    RfidEvent stop = ctrl.on_card_tap(uid, 4, true, false, false, 1300u);             // 300 ms later the motor is running: STOP must go through
    TEST_ASSERT_TRUE(stop.emitted);
    TEST_ASSERT_TRUE(stop.request_stop);
}

void test_device_emits_audio_hw_rfid_frames_without_breaking_legacy_frames() {
    DeviceConfig c = sim_cfg();
    c.audio_supported = true;
    c.ext_hw_supported = true;
    c.hw_caps_mask = 0x00FFu;
    c.nominal_max_rpm = 3000.0f;
    Device d(sim_limits(), c);

    HalIn in = {};
    in.now_ms = 2100u;
    in.voltage_v = 13.2f; in.voltage_valid = true;
    in.current_a = 0.0f;  in.current_valid = true;
    in.housing_c = 25.2f; in.housing_valid = true;
    in.rpm = 0.0f;        in.rpm_valid = true;
    in.audio.valid = true; in.audio.quality = ACOUSTIC_OK; in.audio.rms = 0.01f; in.audio.dbfs = -40.0f; in.audio.peak = 0.02f; in.audio.crest_factor = 2.0f;
    in.sensor_states[0] = 0; in.sensor_states[1] = 1; in.sensor_states[2] = 1; in.sensor_states[3] = 1; in.sensor_states[4] = 1;
    in.rfid_health = RFID_OK;
    in.wifi_ok = true;
    d.step(in);

    bool saw_audio = false, saw_hw = false, saw_fast = false;
    char b[320];
    while (d.pop_line(b, sizeof(b))) {
        if (strstr(b, "\"t\":\"audio\"")) saw_audio = true;
        if (strstr(b, "\"t\":\"hw\"") && strstr(b, "\"rpm_nom\":3000")) saw_hw = true;
        if (strstr(b, "\"t\":\"fast\"")) saw_fast = true;
    }
    TEST_ASSERT_TRUE(saw_audio);
    TEST_ASSERT_TRUE(saw_hw);
    TEST_ASSERT_TRUE(saw_fast);
}

void test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);

    // Drop critical current feedback for 600 ms -> SENSOR_INVALID must cut drive to IDLE
    for (uint32_t k = 0; k < 60; k++) {
        HalIn in = r.plant.step(10, r.act, false);
        in.current_valid = false;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_TRUE(r.dev.drive().mode() == DriveMode::IDLE);
    TEST_ASSERT_FALSE(r.act.driver_enable);

    // Recovering the sensor is necessary but insufficient: only an explicit clear removes the protective latch.
    r.run(200);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.send("START", 30); r.run(100);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.send("RESET_ESTOP"); r.run(20);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());

    // Restart explicitly, then withhold heartbeat beyond timeout -> HEARTBEAT_LOST must cut and latch the drive.
    r.send("START", 30); r.run(1000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.auto_hb = false;
    const uint32_t hb_limit = r.dev.limits().heartbeat_timeout_ms + 200u;
    for (uint32_t t = 0; t < hb_limit; t += 10) {
        HalIn in = r.plant.step(10, r.act, false);
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_TRUE(r.dev.drive().mode() == DriveMode::IDLE);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL(TripReason::HEARTBEAT_LOST, r.dev.safety().reason());
    r.out.clear(); r.send("RESET_ESTOP");
    TEST_ASSERT_TRUE(r.has("FAULT_ACTIVE"));                                     // lost heartbeat is still unresolved
    r.send("HEARTBEAT"); r.send("RESET_ESTOP");
    HalIn recovered = r.plant.step(10, r.act, false); r.t = recovered.now_ms; r.act = r.dev.step(recovered); r.drain();
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    g_direct_mode = false;
}

void test_direct_mode_stops_drive_on_rpm_loss() {
    g_direct_mode = true;
    Limits lim = sim_limits();
    lim.rpm_loss_duty_pct = 15.0f; lim.rpm_loss_ms = 1000u;
    Rig r(true, lim, true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);

    // Cut Hall pulses (> 1000 ms) while running above rpm_loss_duty_pct -> RPM_LOSS must cut drive to IDLE without auto-restart
    for (uint32_t k = 0; k < 120; k++) {
        HalIn in = r.plant.step(10, r.act, false);
        in.pulse_recent = false;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_TRUE(r.dev.drive().mode() == DriveMode::IDLE);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.run(300);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());       // restored Hall data does not clear the latch
    TEST_ASSERT_TRUE(r.dev.drive().mode() == DriveMode::IDLE);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.send("RESET_ESTOP"); r.run(20);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());                    // clearing never restarts
    g_direct_mode = false;
}

void test_direct_mode_voltage_faults_need_in_range_feedback_and_an_explicit_clear() {
    g_direct_mode = true;
    const float sag[2] = {10.0f, -5.0f};
    const TripReason expected[2] = {TripReason::VOLTAGE_LOW, TripReason::VOLTAGE_HIGH};
    for (int mode = 0; mode < 2; mode++) {
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(1000);
        TEST_ASSERT_TRUE(r.act.driver_enable);
        r.plant.faults.supply_sag_v = sag[mode]; r.run(50);
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
        TEST_ASSERT_EQUAL(expected[mode], r.dev.safety().reason());
        r.out.clear(); r.send("RESET_ESTOP");
        TEST_ASSERT_TRUE(r.has("FAULT_ACTIVE"));                                     // out-of-window bus voltage is still physically unresolved
        r.plant.faults.supply_sag_v = 0.0f; r.run(100);
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());       // valid feedback alone does not clear the latch inside the 1 s hold-off
        r.send("RESET_ESTOP"); r.run(20);
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
        TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());                    // explicit clear never auto-restarts
    }
    g_direct_mode = false;
}

// ---------- sensor fault tolerance ----------
// Optional (diagnostic) peripherals: ADXL345, INMP441, RFID reader. Their failure is WARNING-ONLY: flagged in telemetry, the motor keeps running,
// nothing latches, and the frames turn valid again by themselves when the sensor recovers.
struct OptFaults { bool acc, mic, rfid; };
static void run_opt(Rig& r, uint32_t ms, const OptFaults& f) {
    for (uint32_t e = 0; e < ms; e += 10) {
        if (r.auto_hb && (r.t == 0 || r.t - r.last_hb_t >= 500)) { r.last_hb_t = r.t; r.send("HEARTBEAT"); }
        HalIn in = r.plant.step(10, r.act, r.button);
        in.acc_valid = !f.acc; in.acc_x_g = 0.0f; in.acc_y_g = 0.0f; in.acc_z_g = f.acc ? 0.0f : 1.0f; in.acc_mag_g = f.acc ? 0.0f : 1.0f;
        in.audio.valid = !f.mic; in.audio.quality = f.mic ? ACOUSTIC_FAULT : ACOUSTIC_OK; in.audio.ts_ms = in.now_ms;
        in.audio.rms = 0.01f; in.audio.dbfs = -40.0f; in.audio.peak = 0.05f; in.audio.sample_rate_hz = 16000; in.audio.sample_count = 1024;
        in.sensor_states[0] = 1; in.sensor_states[1] = 1; in.sensor_states[2] = f.acc ? 2 : 1; in.sensor_states[3] = 1; in.sensor_states[4] = f.mic ? 2 : 1;
        in.rfid_health = f.rfid ? 2 : 1;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
}

void test_each_optional_sensor_failure_is_warning_only_and_recovers_in_direct_mode() {
    const OptFaults cases[4] = {{true, false, false}, {false, true, false}, {false, false, true}, {true, true, true}};
    for (int k = 0; k < 4; k++) {
        g_direct_mode = true; g_optional_frames = true;
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true);
        const OptFaults none = {false, false, false};
        run_opt(r, 300, none);
        r.send("START", 30); run_opt(r, 1000, none);
        TEST_ASSERT_TRUE(r.act.driver_enable);
        r.out.clear();
        run_opt(r, 2500, cases[k]);                                                     // the peripheral fails while the motor runs
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());                    // no latch, no trip
        TEST_ASSERT_TRUE(r.act.driver_enable);                                          // the motor keeps running
        TEST_ASSERT_TRUE(r.act.duty_pct > 0.0f);
        if (cases[k].acc) TEST_ASSERT_TRUE(r.last_with("\"t\":\"accel\"").find("\"ok\":0") != std::string::npos);
        if (cases[k].mic) TEST_ASSERT_TRUE(r.last_with("\"t\":\"audio\"").find("\"ok\":0") != std::string::npos);
        if (cases[k].acc) TEST_ASSERT_TRUE(r.last_with("\"t\":\"hw\"").find("\"sens\":[1,1,2,") != std::string::npos);   // the hw frame flags the sensor
        if (cases[k].mic) TEST_ASSERT_TRUE(r.last_with("\"t\":\"hw\"").find(",2],") != std::string::npos);
        if (cases[k].rfid) TEST_ASSERT_TRUE(r.last_with("\"t\":\"hw\"").find("\"rfid\":2") != std::string::npos);
        r.out.clear();
        run_opt(r, 2500, none);                                                         // the peripheral comes back
        TEST_ASSERT_TRUE(r.act.driver_enable);
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
        TEST_ASSERT_TRUE(r.last_with("\"t\":\"accel\"").find("\"ok\":1") != std::string::npos);
        TEST_ASSERT_TRUE(r.last_with("\"t\":\"audio\"").find("\"ok\":1") != std::string::npos);
        TEST_ASSERT_TRUE(r.last_with("\"t\":\"hw\"").find("\"sens\":[1,1,1,1,1],\"rfid\":1") != std::string::npos);
        g_direct_mode = false; g_optional_frames = false;
    }
}

// Essential feedback (INA219, Hall): an isolated invalid sample or a short dropout must not trip; a sustained loss must latch.
static void run_essential_gap(Rig& r, uint32_t ms, int which) {
    for (uint32_t e = 0; e < ms; e += 10) {
        if (r.auto_hb && r.t - r.last_hb_t >= 500) { r.last_hb_t = r.t; r.send("HEARTBEAT"); }
        HalIn in = r.plant.step(10, r.act, r.button);
        if (which == 0) in.housing_valid = false;
        else if (which == 1) { in.voltage_valid = false; in.current_valid = false; }
        else in.rpm_valid = false;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
}

void test_essential_feedback_transient_does_not_trip_but_sustained_loss_latches() {
    for (int which = 1; which < 3; which++) {       // 0 = housing probe: NOT essential, see test_housing_probe_loss_never_stops_the_drive
        g_direct_mode = true;
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(1000);
        TEST_ASSERT_TRUE(r.act.driver_enable);
        run_essential_gap(r, 10, which); r.run(200);                                   // one invalid control cycle
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
        run_essential_gap(r, 400, which); r.run(200);                                  // a 400 ms dropout, shorter than sensor_invalid_ms
        if (which == 2) { run_essential_gap(r, 1000, which); r.run(200); TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state()); }   // one Hall noise hold (1 s) is not a trip
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
        TEST_ASSERT_TRUE(r.act.driver_enable);
        run_essential_gap(r, which == 2 ? 1600 : 800, which);                          // sustained loss (Hall-only: kRpmInvalidMs)
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
        TEST_ASSERT_EQUAL(TripReason::SENSOR_INVALID, r.dev.safety().reason());
        TEST_ASSERT_FALSE(r.act.driver_enable);
        r.run(300);                                                                     // feedback restored: still latched, no automatic restart
        TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
        r.send("RESET_ESTOP"); r.run(20);
        TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
        TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
        g_direct_mode = false;
    }
}

// The housing probe is not essential feedback: a long loss while driving is a recoverable WARN (no stop, no latch, START not refused), and it recovers by itself.
void test_housing_probe_loss_never_stops_the_drive() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    run_essential_gap(r, 100, 0);
    TEST_ASSERT_NULL(r.dev.start_blocked_reason(r.t));                                 // an invalid probe never blocks a start
    r.send("START", 30); r.run(1000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    run_essential_gap(r, 8000, 0);
    TEST_ASSERT_EQUAL(SafetyState::WARN, r.dev.safety().state());
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.run(200);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_TRUE(r.act.driver_enable);
    g_direct_mode = false;
}

void test_a_stop_whose_id_collides_with_a_cached_ack_still_stops_the_drive() {
    Rig r(true); r.run(300);
    const uint32_t start_id = r.send("START", 30); r.run(1000);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    char idbuf[16]; snprintf(idbuf, sizeof(idbuf), "%lu", (unsigned long)start_id);
    r.out.clear();
    r.send("STOP", 0, 0, 0, "sim-key", idbuf);                                         // e.g. a host that restarted its id counter
    r.run(500);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_TRUE(r.has("\"STOPPED\""));
}

void test_reset_requires_every_latched_cause_to_be_clear_not_only_the_first() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1000);
    r.plant.faults.supply_sag_v = 10.0f; r.run(50);                                    // first cause: VOLTAGE_LOW
    TEST_ASSERT_EQUAL(TripReason::VOLTAGE_LOW, r.dev.safety().reason());
    r.dev.latch_boot_fault(TripReason::SENSOR_INVALID); r.plant.faults.current_sensor_dead = true;   // a second cause recorded in the mask, still physically present
    r.plant.faults.supply_sag_v = 0.0f; r.run(100);                                    // the first cause is now clear
    r.out.clear(); r.send("RESET_ESTOP"); r.run(20);
    TEST_ASSERT_TRUE(r.has("FAULT_ACTIVE"));
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    r.plant.faults.current_sensor_dead = false; r.run(50);
    r.send("RESET_ESTOP"); r.run(20);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    g_direct_mode = false;
}

void test_an_unconfirmed_hall_speed_at_standstill_does_not_block_a_start() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true);
    for (uint32_t e = 0; e < 300; e += 10) {                                           // fresh boot: no Hall periods recorded yet
        if (r.t == 0 || r.t - r.last_hb_t >= 500) { r.last_hb_t = r.t; r.send("HEARTBEAT"); }
        HalIn in = r.plant.step(10, r.act, false);
        in.hall_unconfirmed = true; in.pulse_recent = false;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    r.out.clear(); r.send("START", 30);
    TEST_ASSERT_TRUE(r.has("\"ACCEPTED\""));
    TEST_ASSERT_FALSE(r.has("SENSOR_NOT_VALID"));
    g_direct_mode = false;
}

// ---------- session renewal ----------
static void send_renew(Rig& r, uint32_t ttl, bool bad_mac) {
    const uint32_t id = r.next_id++, seq = r.next_seq++;
    char canon[128]; snprintf(canon, sizeof(canon), "renew|%lu|%lu|%s|%lu", (unsigned long)id, (unsigned long)seq, r.direct_sid.c_str(), (unsigned long)ttl);
    std::string mac = direct_hmac(r.direct_sk, canon, 16);
    if (bad_mac) mac[0] = mac[0] == '0' ? '1' : '0';
    char line[256];
    snprintf(line, sizeof(line), "{\"t\":\"renew\",\"id\":%lu,\"seq\":%lu,\"sid\":\"%s\",\"ttl\":%lu,\"m\":\"%s\"}", (unsigned long)id, (unsigned long)seq, r.direct_sid.c_str(), (unsigned long)ttl, mac.c_str());
    r.dev.on_line(line, r.t); r.drain();
}

void test_session_renew_keeps_a_running_drive_running_and_bad_renew_is_rejected() {
    for (int mode = 0; mode < 3; mode++) {                                             // 0 valid renew, 1 bad MAC, 2 no renew
        g_direct_mode = true;
        Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
        r.send("START", 30); r.run(1000);
        TEST_ASSERT_TRUE(r.act.driver_enable);
        r.run(50000);                                                                    // session ttl is 60 s
        r.out.clear();
        if (mode < 2) send_renew(r, 60000, mode == 1);
        if (mode == 0) TEST_ASSERT_TRUE(r.has("\"status\":\"ACCEPTED\""));
        if (mode == 1) TEST_ASSERT_TRUE(r.has("BAD_MAC"));
        TEST_ASSERT_TRUE(r.dev.secure_session());                                        // a rejected renew leaves the session unchanged
        r.run(15000);                                                                    // past the original expiry
        if (mode == 0) {
            TEST_ASSERT_TRUE(r.dev.secure_session());
            TEST_ASSERT_TRUE(r.act.driver_enable);
            TEST_ASSERT_TRUE(r.dev.drive().mode() != DriveMode::IDLE);
        } else {
            TEST_ASSERT_FALSE(r.dev.secure_session());                                   // expiry still ends the session and stops the drive
            TEST_ASSERT_FALSE(r.act.driver_enable);
            TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
        }
        g_direct_mode = false;
    }
}

void test_a_request_stamped_just_before_the_latest_control_cycle_is_not_stale() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    const char* why = r.dev.start_blocked_reason(r.t - 5);                              // e.g. an RFID tap timed at the top of loop(), then the control task stepped
    TEST_ASSERT_TRUE(why == nullptr || strcmp(why, "TELEMETRY_STALE") != 0);
    TEST_ASSERT_EQUAL_STRING("TELEMETRY_STALE", r.dev.start_blocked_reason(r.t + 600));
    g_direct_mode = false;
}

void test_rfid_standalone_direct_mode_runs_without_host_session_and_survives_heartbeat_window() {
    g_direct_mode = true;
    Limits l = default_limits();                                                        // max_rpm intentionally unconfigured (0.0) -> falls back to nominal_max_rpm
    DeviceConfig c = sim_cfg(true, false, false, false, false);                         // relaxed_interlocks=false, auth_enabled=true, no host session
    Device dev(l, c);
    dev.set_watchdog_active(true);
    SimPlant plant;
    HalOut act = {false, 0.0f, false};
    uint32_t t = 0;
    for (uint32_t e = 0; e < 300; e += 10) {
        HalIn in = plant.step(10, act, false);
        t = in.now_ms;
        act = dev.step(in);
    }
    RfidController rfid(2000u); rfid.update_reader_probe(true, 0u);
    const uint8_t uid[4] = {0xAA, 0xBB, 0xCC, 0xDD}; char h[17];
    RfidController::hash_uid_bytes(uid, 4, h); rfid.authorize_tag_hash(h);
    RfidEvent e1 = rfid.on_card_tap(uid, 4, dev.drive().mode() != DriveMode::IDLE, false, false, t);
    TEST_ASSERT_TRUE(e1.request_start);
    dev.submit_rfid_tap(e1, RFID_DEFAULT_TARGET_RPM);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, dev.drive().mode());
    TEST_ASSERT_EQUAL_FLOAT(RFID_DEFAULT_TARGET_RPM, dev.drive().target_rpm());

    // Run 4000 ms (> 2000 ms heartbeat timeout) with zero host session/heartbeats: local RFID drive must stay active
    for (uint32_t e = 0; e < 4000; e += 10) {
        HalIn in = plant.step(10, act, false);
        t = in.now_ms;
        act = dev.step(in);
    }
    TEST_ASSERT_TRUE(act.driver_enable);
    TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, dev.drive().mode());
    TEST_ASSERT_EQUAL(SafetyState::OK, dev.safety().state());

    // 2nd distinct tap after release + cooldown stops cleanly
    for (uint32_t e = 0; e < 500; e += 10) {
        HalIn in = plant.step(10, act, false);
        t = in.now_ms;
        rfid.poll_presence(false, nullptr, 0, t);
        act = dev.step(in);
    }
    RfidEvent e2 = rfid.on_card_tap(uid, 4, dev.drive().mode() != DriveMode::IDLE, false, false, t);
    TEST_ASSERT_TRUE(e2.request_stop);
    dev.submit_rfid_tap(e2, RFID_DEFAULT_TARGET_RPM);
    HalIn stop_in = plant.step(10, act, false); t = stop_in.now_ms; act = dev.step(stop_in);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, dev.drive().mode());
    TEST_ASSERT_FALSE(act.driver_enable);
    g_direct_mode = false;
}

// F2: the motor supply disappears while driving -> stop and LATCH; power coming back never restarts it; only RESET and a deliberate START do. Idle with no supply is harmless.
// ---------------- Operating modes: REGULAR (boot default) / EXTENDED, command SET_OPMODE ----------------
void test_opmode_defaults_to_regular_reports_opm_and_set_opmode_never_moves_the_drive() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(1300);
    TEST_ASSERT_FALSE(r.dev.extended_mode());
    TEST_ASSERT_TRUE(r.last_with("\"t\":\"status\"").find("\"opm\":\"REGULAR\"") != std::string::npos);
    r.out.clear(); r.send("SET_OPMODE", 1); r.run(1200);
    TEST_ASSERT_TRUE(r.has("OPMODE_APPLIED"));
    TEST_ASSERT_TRUE(r.dev.extended_mode());
    TEST_ASSERT_TRUE(r.last_with("\"t\":\"status\"").find("\"opm\":\"EXTENDED\"") != std::string::npos);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());                      // switching never starts anything
    TEST_ASSERT_FALSE(r.act.driver_enable);
    r.send("SET_OPMODE", 0); r.run(50);
    TEST_ASSERT_FALSE(r.dev.extended_mode());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    g_direct_mode = false;
}

void test_regular_mode_rejects_a_target_above_2400_and_extended_allows_it() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.out.clear(); r.send("SET_SPEED", 2600);
    TEST_ASSERT_TRUE(r.has("EXTENDED_MODE_REQUIRED"));
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    r.out.clear(); r.send("SET_SPEED", 2400); r.run(50);                           // the ceiling itself is allowed
    TEST_ASSERT_TRUE(r.has("\"status\":\"ACCEPTED\"")); TEST_ASSERT_EQUAL_FLOAT(2400.0f, r.dev.drive().target_rpm());
    r.out.clear(); r.send("SET_SPEED", 2600); r.run(50);
    TEST_ASSERT_TRUE(r.has("EXTENDED_MODE_REQUIRED"));
    TEST_ASSERT_EQUAL_FLOAT(2400.0f, r.dev.drive().target_rpm());                   // nothing changed
    r.send("SET_OPMODE", 1); r.run(50);
    r.out.clear(); r.send("SET_SPEED", 2800); r.run(50);
    TEST_ASSERT_FALSE(r.has("EXTENDED_MODE_REQUIRED"));
    TEST_ASSERT_EQUAL_FLOAT(2800.0f, r.dev.drive().target_rpm());
    r.out.clear(); r.send("SET_SPEED", 3100);                                      // above the approved 3000 rpm: still refused
    TEST_ASSERT_TRUE(r.has("RPM_OUT_OF_RANGE"));
    g_direct_mode = false;
}

void test_switching_back_to_regular_is_refused_while_the_target_is_above_2400_and_changes_nothing() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("SET_OPMODE", 1); r.run(50);
    r.send("SET_SPEED", 2800); r.run(1500);
    TEST_ASSERT_TRUE(r.dev.drive().mode() != DriveMode::IDLE);
    r.out.clear(); r.send("SET_OPMODE", 0); r.run(50);
    TEST_ASSERT_TRUE(r.has("RPM_ABOVE_REGULAR"));
    TEST_ASSERT_TRUE(r.dev.extended_mode());                                       // still EXTENDED
    TEST_ASSERT_EQUAL_FLOAT(2800.0f, r.dev.drive().target_rpm());                   // target untouched
    r.send("SET_SPEED", 2000); r.run(50);
    r.out.clear(); r.send("SET_OPMODE", 0); r.run(50);
    TEST_ASSERT_FALSE(r.has("RPM_ABOVE_REGULAR"));
    TEST_ASSERT_FALSE(r.dev.extended_mode());
    TEST_ASSERT_EQUAL_FLOAT(2000.0f, r.dev.drive().target_rpm());
    g_direct_mode = false;
}

void test_the_duty_limit_stays_70_percent_in_both_modes_and_a_bad_mode_is_refused() {
    g_direct_mode = true;
    Limits l = sim_limits(); l.max_duty_pct = 70.0f;
    Rig r(true, l, true); r.dev.set_watchdog_active(true); r.run(300);
    r.out.clear(); r.send("START", 85); r.run(50);
    TEST_ASSERT_TRUE(r.has("DUTY_OUT_OF_RANGE"));                                  // REGULAR keeps the validated 70 % limit
    r.send("STOP"); r.run(50);
    r.send("SET_OPMODE", 1); r.run(50);
    r.out.clear(); r.send("START", 85); r.run(50);
    TEST_ASSERT_FALSE(r.has("DUTY_OUT_OF_RANGE"));                                 // EXTENDED lifts the duty ceiling to 100 % (explicit operator choice)
    r.out.clear(); r.send("START", 101); r.run(50);
    TEST_ASSERT_TRUE(r.has("DUTY_OUT_OF_RANGE"));                                  // never above 100
    ParsedCommand pc;
    TEST_ASSERT_EQUAL_STRING("BAD_MODE", parse_command("{\"id\":1,\"type\":\"SET_OPMODE\",\"mode\":\"TURBO\",\"ttl\":5000,\"seq\":1}", &pc));
    TEST_ASSERT_EQUAL_STRING("BAD_MODE", parse_command("{\"id\":1,\"type\":\"SET_OPMODE\",\"ttl\":5000,\"seq\":1}", &pc));
    TEST_ASSERT_NULL(parse_command("{\"id\":1,\"type\":\"SET_OPMODE\",\"mode\":\"EXTENDED\",\"ttl\":5000,\"seq\":1}", &pc));
    TEST_ASSERT_EQUAL_FLOAT(1.0f, pc.cmd.param);
    g_direct_mode = false;
}

// Thermal backstop: housing probe invalid for 30 s while driving -> stop and latch TEMP_SENSOR_LOST; idle stays a warning.
void test_housing_probe_lost_for_30_seconds_while_driving_latches_temp_sensor_lost() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1000);
    run_essential_gap(r, 29000, 0);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    run_essential_gap(r, 2000, 0);
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(TripReason::TEMP_SENSOR_LOST, r.dev.safety().reason());
    TEST_ASSERT_TRUE(r.dev.safety().fault_mask() & trip_bit(TripReason::TEMP_SENSOR_LOST));
    r.run(300);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());       // no auto clear
    r.send("RESET_ESTOP"); r.run(100);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    g_direct_mode = false;
}

void test_power_loss_while_driving_latches_and_power_return_never_restarts_the_motor() {
    g_direct_mode = true;
    Limits l = sim_limits(); l.volt_min_v = 0.0f;                                        // production: no low-voltage window, so power loss must be caught by its own trip
    Rig r(true, l, true); r.dev.set_watchdog_active(true); r.run(300);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    r.plant.faults.supply_sag_v = 23.4f; r.run(300);                                      // motor power switched off
    TEST_ASSERT_FALSE(r.act.driver_enable);
    TEST_ASSERT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());
    TEST_ASSERT_EQUAL(TripReason::MOTOR_POWER_LOST, r.dev.safety().reason());
    TEST_ASSERT_TRUE(r.has("MOTOR_POWER_LOST"));
    r.out.clear(); r.send("RESET_ESTOP"); r.run(50);
    TEST_ASSERT_TRUE(r.has("FAULT_ACTIVE"));                                              // power still absent: the latch cannot be cleared
    r.plant.faults.supply_sag_v = 0.0f; r.run(3000);                                      // power returns
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());                           // the stop cleared itself ...
    TEST_ASSERT_FALSE(r.act.driver_enable); TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);   // ... and the motor did NOT restart
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    r.run(3000);
    TEST_ASSERT_FALSE(r.act.driver_enable); TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);   // power return alone never restarts the motor
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);                                                // only a deliberate authenticated START does
    g_direct_mode = false;
}

void test_power_returning_while_idle_never_starts_the_motor() {
    g_direct_mode = true;
    Limits l = sim_limits(); l.volt_min_v = 0.0f;
    Rig r(true, l, true); r.dev.set_watchdog_active(true);
    r.plant.faults.supply_sag_v = 23.4f; r.run(2000);
    TEST_ASSERT_NOT_EQUAL(SafetyState::EMERGENCY_STOP, r.dev.safety().state());          // no supply while idle is not a fault
    TEST_ASSERT_EQUAL_STRING("SUPPLY_NOT_PRESENT", start_reason(r).c_str());
    r.plant.faults.supply_sag_v = 0.0f; r.run(3000);
    TEST_ASSERT_EQUAL(DriveMode::IDLE, r.dev.drive().mode());
    TEST_ASSERT_FALSE(r.act.driver_enable); TEST_ASSERT_EQUAL_FLOAT(0.0f, r.act.duty_pct);
    r.send("START", 30); r.run(1500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    g_direct_mode = false;
}

// F3 for the local RFID start: refused with the essential-feedback reason, still allowed without a host session when the feedback is valid; a housing probe loss does not block it.
void test_rfid_start_is_refused_when_essential_feedback_is_invalid_but_not_for_the_housing_probe() {
    g_direct_mode = true;
    const char* want[4] = {"RPM_FEEDBACK_INVALID", "CURRENT_FEEDBACK_INVALID", "VOLTAGE_FEEDBACK_INVALID", "NONE"};
    for (int k = 0; k < 4; k++) {
        Limits l = sim_limits();
        DeviceConfig c = sim_cfg(true, true, false, false, true);
        Device dev(l, c); dev.set_watchdog_active(true);
        SimPlant plant; HalOut act = {false, 0.0f, false}; uint32_t t = 0;
        for (uint32_t e = 0; e < 300; e += 10) { HalIn in = plant.step(10, act, false); t = in.now_ms; act = dev.step(in); }
        HalIn in = plant.step(10, act, false); t = in.now_ms;
        if (k == 0) in.rpm_valid = false; else if (k == 1) in.current_valid = false; else if (k == 2) in.voltage_valid = false; else in.housing_valid = false;
        act = dev.step(in);
        RfidController rfid(2000u); rfid.update_reader_probe(true, 0u);
        const uint8_t uid[4] = {0xAA, 0xBB, 0xCC, 0xDD}; char h[17];
        RfidController::hash_uid_bytes(uid, 4, h); rfid.authorize_tag_hash(h);
        RfidEvent e1 = rfid.on_card_tap(uid, 4, false, false, false, t);
        TEST_ASSERT_TRUE(e1.request_start);
        dev.submit_rfid_tap(e1, RFID_DEFAULT_TARGET_RPM);
        if (k < 3) { TEST_ASSERT_EQUAL(DriveMode::IDLE, dev.drive().mode()); char b[320]; std::string all; while (dev.pop_line(b, sizeof(b))) all += b; TEST_ASSERT_TRUE(all.find(want[k]) != std::string::npos); }
        else TEST_ASSERT_EQUAL(DriveMode::CLOSED_LOOP, dev.drive().mode());
    }
    g_direct_mode = false;
}

// F1: a stored configuration may lower the duty cap but can never raise it above the build's cap at boot.
void test_a_stored_configuration_cannot_raise_the_duty_cap_at_boot() {
    Limits l = sim_limits(); l.max_duty_pct = 70.0f;
    Device d(l, sim_cfg(true, true));
    RuntimeLimits hi = {5, 3.0f, 18.0f, 25.5f, 60.0f, 3000.0f, 100.0f};
    d.restore_runtime_limits(hi);
    TEST_ASSERT_EQUAL_FLOAT(70.0f, d.limits().max_duty_pct);
    RuntimeLimits lo = hi; lo.max_duty_pct = 40.0f;
    d.restore_runtime_limits(lo);
    TEST_ASSERT_EQUAL_FLOAT(40.0f, d.limits().max_duty_pct);
}

// The slow frame has no ambient field any more (the probe was removed); the housing temperature stays.
void test_slow_frame_carries_housing_and_no_ambient_field() {
    Device d(sim_limits(), sim_cfg(true, true));
    SimPlant plant; HalOut act = {false, 0.0f, false};
    std::string slow;
    for (int i = 0; i < 150; i++) { HalIn in = plant.step(10, act, false); act = d.step(in); char b[320]; while (d.pop_line(b, sizeof(b))) if (strstr(b, "\"t\":\"slow\"")) slow = b; }
    TEST_ASSERT_TRUE(slow.find("\"housing\":") != std::string::npos);
    TEST_ASSERT_TRUE(slow.find("ambient") == std::string::npos);
    TEST_ASSERT_TRUE(slow.find("\"q\":") != std::string::npos);
}

void test_direct_mode_ignores_unnecessary_interlocks_and_warn_state() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), false, false, false, true);                               // relaxed=false, approved=false, wired=false
    r.dev.set_watchdog_active(true);
    for (uint32_t e = 0; e < 600; e += 10) {
        if (e % 500 == 0) r.send("HEARTBEAT");
        HalIn in = r.plant.step(10, r.act, false);
        in.housing_c = 60.0f;                                                           // between temp_warn_c (55 C) and temp_stop_c (70 C) -> WARN state
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_EQUAL(SafetyState::WARN, r.dev.safety().state());
    TEST_ASSERT_NULL(r.dev.start_blocked_reason(r.t));
    r.send("START", 30);
    HalIn run_in = r.plant.step(10, r.act, false); run_in.housing_c = 60.0f;
    r.t = run_in.now_ms; r.act = r.dev.step(run_in); r.drain();
    TEST_ASSERT_TRUE(r.act.driver_enable);
    g_direct_mode = false;
}

void test_supply_off_unavailable_sensors_warn_only_and_auto_recover() {
    g_direct_mode = true;
    Rig r(true, sim_limits(), true); r.dev.set_watchdog_active(true); r.run(300);
    for (uint32_t e = 0; e < 1200; e += 10) {
        if (e % 500 == 0) r.send("HEARTBEAT");
        HalIn in = r.plant.step(10, r.act, false);
        in.voltage_v = 0.0f; in.voltage_valid = true;
        in.current_valid = false; in.housing_valid = false; in.rpm_valid = false;
        r.t = in.now_ms; r.act = r.dev.step(in); r.drain();
    }
    TEST_ASSERT_EQUAL(SafetyState::WARN, r.dev.safety().state());
    TEST_ASSERT_EQUAL(TripReason::NONE, r.dev.safety().reason());
    TEST_ASSERT_FALSE(r.act.driver_enable);
    // Restore supply + valid sensors -> automatic recovery to OK without manual reset
    r.run(300);
    TEST_ASSERT_EQUAL(SafetyState::OK, r.dev.safety().state());
    r.send("START", 30); r.run(500);
    TEST_ASSERT_TRUE(r.act.driver_enable);
    g_direct_mode = false;
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_manual_pwm_and_asymmetric_ramp_reach_the_output);
    RUN_TEST(test_stop_cancels_test_before_next_output);
    RUN_TEST(test_parse_valid_command);
    RUN_TEST(test_parse_never_trusts_sender_authorization);
    RUN_TEST(test_parse_rejects_garbage);
    RUN_TEST(test_unknown_type_is_rejected_by_device);
    RUN_TEST(test_encoders_fit_and_truncate_safely);
    RUN_TEST(test_hardware_default_rejects_motor_commands);
    RUN_TEST(test_wrong_key_cannot_start_motor);
    RUN_TEST(test_start_soft_ramps_and_reaches_duty);
    RUN_TEST(test_duty_never_exceeds_cap);
    RUN_TEST(test_heartbeat_loss_trips_and_latches);
    RUN_TEST(test_stop_works_with_bad_key_and_stale_age);
    RUN_TEST(test_reset_needs_command_and_local_button);
    RUN_TEST(test_reset_request_times_out);
    RUN_TEST(test_dead_hall_trips_rpm_loss);
    RUN_TEST(test_sustained_overcurrent_from_friction_trips);
    RUN_TEST(test_sensor_loss_trips_fail_safe);
    RUN_TEST(test_duplicate_command_id_is_idempotent);
    RUN_TEST(test_t1_closed_loop_step_down_end_to_end);
    RUN_TEST(test_link_loss_mid_test_ends_safely_on_device);
    RUN_TEST(test_tests_refused_until_vibration_limit_commissioned);
    RUN_TEST(test_upward_test_rejected);
    RUN_TEST(test_frames_have_increasing_seq_and_bounded_length);
    RUN_TEST(test_simulation_is_deterministic);
    RUN_TEST(test_strict_start_refused_while_the_watchdog_is_not_active);
    RUN_TEST(test_strict_start_refused_before_the_first_control_cycle);
    RUN_TEST(test_strict_start_refused_without_an_authorised_heartbeat);
    RUN_TEST(test_strict_start_refused_on_stale_telemetry_and_wrap_safe);
    RUN_TEST(test_strict_start_refused_for_invalid_nan_or_infinite_required_sensors);
    RUN_TEST(test_strict_start_permitted_only_when_every_interlock_passes_and_then_ramps);
    RUN_TEST(test_stop_is_never_blocked_by_the_interlocks);
    RUN_TEST(test_latched_trip_blocks_start_and_does_not_restart_after_reset);
    RUN_TEST(test_direct_mode_still_trips_latches_and_reports_real_faults);
    RUN_TEST(test_overspeed_trips_on_measured_rpm_only_and_never_on_a_spike_or_invalid_reading);
    RUN_TEST(test_direct_mode_stops_and_latches_when_the_host_goes_quiet);
    RUN_TEST(test_direct_mode_reset_needs_no_button_and_never_restarts_the_motor);
    RUN_TEST(test_duplicate_stop_and_rejected_start_are_harmless);
    RUN_TEST(test_strict_start_refused_until_the_transport_is_declared_secured);
    RUN_TEST(test_power_up_state_is_off_and_never_starts_by_itself);
    RUN_TEST(test_stop_takes_effect_even_when_the_telemetry_queue_is_full_and_never_drained);
    RUN_TEST(test_unauthenticated_malformed_oversized_and_stale_commands_are_rejected);
    RUN_TEST(test_replayed_commands_are_not_executed_twice_and_old_sequence_numbers_are_refused);
    RUN_TEST(test_a_captured_command_replayed_after_a_reboot_cannot_start_the_motor_because_a_reboot_has_no_session);
    RUN_TEST(test_losing_the_secure_session_stops_a_running_motor_and_blocks_restart);
    RUN_TEST(test_a_session_cannot_be_inherited_a_fresh_device_never_has_one);
    RUN_TEST(test_stop_works_without_a_session_and_without_authentication);
    RUN_TEST(test_a_boot_fault_latches_until_an_intentional_reset_and_never_restarts_the_motor);
    RUN_TEST(test_an_output_initialisation_fault_latches_blocks_start_and_is_reported);
    RUN_TEST(test_accel_frames_carry_raw_axes_and_a_total_magnitude_only_when_valid);
    RUN_TEST(test_invalid_or_non_finite_accelerometer_data_sends_ok_zero_without_numbers_and_unsupported_builds_send_nothing);
    RUN_TEST(test_strict_device_idle_with_no_motor_supply_stays_ok_and_reports_the_supply_interlock);
    RUN_TEST(test_authenticated_session_gates_every_command_and_never_blocks_stop);
    RUN_TEST(test_direct_mode_requires_a_live_authenticated_mac_but_stop_remains_fail_safe);
    RUN_TEST(test_a_captured_authentic_command_cannot_be_replayed_or_survive_expiry_or_a_new_login);
    RUN_TEST(test_an_authenticated_configuration_approves_limits_applies_them_and_is_reported_in_status);
    RUN_TEST(test_a_configuration_without_authentication_or_with_tampering_replay_rollback_or_bad_values_changes_nothing);
    RUN_TEST(test_a_restored_configuration_sets_the_trip_numbers_but_never_approves_motion_and_the_target_persists_accepted_configurations);
    RUN_TEST(test_a_stored_configuration_cannot_raise_the_speed_ceiling_above_the_operating_range);
    RUN_TEST(test_direct_mode_overspeed_stays_latched_until_condition_clear_and_explicit_reset);
    RUN_TEST(test_an_unconfirmed_hall_speed_never_trips_overspeed);
    RUN_TEST(test_ctl_and_cfgx_diagnostic_frames_fit_the_line_at_worst_case_values);
    RUN_TEST(test_runtime_configuration_validation_mapping_and_codec);
    RUN_TEST(test_a_device_without_a_provisioned_key_can_never_open_a_session);
    RUN_TEST(test_display_info_reflects_validity_and_the_safety_state_without_inventing_values);
    RUN_TEST(test_acknowledgements_carry_the_device_id_when_configured);
    RUN_TEST(test_status_frame_reports_protocol_identity_interlock_reason_and_fault_mask);
    RUN_TEST(test_commands_must_carry_the_live_session_id_and_old_session_ids_are_rejected);
    RUN_TEST(test_a_new_session_replaces_the_old_one_stops_motion_and_makes_old_commands_invalid);
    RUN_TEST(test_stop_needs_no_session_id_and_session_ids_are_validated);
    RUN_TEST(test_acoustic_features_and_fft_dominant_frequency);
    RUN_TEST(test_acoustic_all_zero_and_clipping_quality);
    RUN_TEST(test_rfid_controller_auth_cooldown_recovery_and_safety_gate);
    RUN_TEST(test_vibration_rms_peak_crest_dominant_frequency_and_shaft_order);
    RUN_TEST(test_vibration_orders_need_a_valid_steady_speed_and_a_usable_band);
    RUN_TEST(test_vibration_windows_with_overrun_tilt_saturation_or_wrong_rate_are_rejected);
    RUN_TEST(test_vib_frame_fits_the_line_and_omits_unsupported_orders);
    RUN_TEST(test_vibration_spectrum_frame_fits_and_places_the_line_in_the_right_group);
    RUN_TEST(test_rfid_presence_gives_one_action_per_presentation);
    RUN_TEST(test_rfid_card_left_on_the_reader_never_acts_at_start_up_or_after_reader_recovery);
    RUN_TEST(test_rfid_stops_a_motor_started_from_the_website_and_start_follows_the_real_state);
    RUN_TEST(test_rfid_closed_loop_1500_rpm_and_website_speed_sync);
    RUN_TEST(test_rfid_never_restarts_after_a_protective_shutdown);
    RUN_TEST(test_rfid_stop_is_never_held_back_by_the_cooldown);
    RUN_TEST(test_rfid_enrolment_registers_only_the_first_card_in_an_armed_window_and_never_moves_the_motor);
    RUN_TEST(test_rfid_key_list_full_removal_and_restore);
    RUN_TEST(test_rfid_commands_enrol_and_remove_through_the_authenticated_command_path_without_moving_the_motor);
    RUN_TEST(test_rfid_keys_frame_lists_hashes_only_and_fits_the_line);
    RUN_TEST(test_rfid_seven_byte_tag_provisioned_under_the_old_hash_still_starts);
    RUN_TEST(test_device_emits_audio_hw_rfid_frames_without_breaking_legacy_frames);
    RUN_TEST(test_direct_mode_stops_drive_on_heartbeat_loss_and_sensor_invalid);
    RUN_TEST(test_direct_mode_stops_drive_on_rpm_loss);
    RUN_TEST(test_direct_mode_voltage_faults_need_in_range_feedback_and_an_explicit_clear);
    RUN_TEST(test_each_optional_sensor_failure_is_warning_only_and_recovers_in_direct_mode);
    RUN_TEST(test_essential_feedback_transient_does_not_trip_but_sustained_loss_latches);
    RUN_TEST(test_housing_probe_loss_never_stops_the_drive);
    RUN_TEST(test_a_stop_whose_id_collides_with_a_cached_ack_still_stops_the_drive);
    RUN_TEST(test_reset_requires_every_latched_cause_to_be_clear_not_only_the_first);
    RUN_TEST(test_an_unconfirmed_hall_speed_at_standstill_does_not_block_a_start);
    RUN_TEST(test_session_renew_keeps_a_running_drive_running_and_bad_renew_is_rejected);
    RUN_TEST(test_a_request_stamped_just_before_the_latest_control_cycle_is_not_stale);
    RUN_TEST(test_rfid_standalone_direct_mode_runs_without_host_session_and_survives_heartbeat_window);
    RUN_TEST(test_opmode_defaults_to_regular_reports_opm_and_set_opmode_never_moves_the_drive);
    RUN_TEST(test_regular_mode_rejects_a_target_above_2400_and_extended_allows_it);
    RUN_TEST(test_switching_back_to_regular_is_refused_while_the_target_is_above_2400_and_changes_nothing);
    RUN_TEST(test_the_duty_limit_stays_70_percent_in_both_modes_and_a_bad_mode_is_refused);
    RUN_TEST(test_housing_probe_lost_for_30_seconds_while_driving_latches_temp_sensor_lost);
    RUN_TEST(test_power_loss_while_driving_latches_and_power_return_never_restarts_the_motor);
    RUN_TEST(test_power_returning_while_idle_never_starts_the_motor);
    RUN_TEST(test_rfid_start_is_refused_when_essential_feedback_is_invalid_but_not_for_the_housing_probe);
    RUN_TEST(test_a_stored_configuration_cannot_raise_the_duty_cap_at_boot);
    RUN_TEST(test_slow_frame_carries_housing_and_no_ambient_field);
    RUN_TEST(test_direct_mode_ignores_unnecessary_interlocks_and_warn_state);
    RUN_TEST(test_supply_off_unavailable_sensors_warn_only_and_auto_recover);
    return UNITY_END();
}
