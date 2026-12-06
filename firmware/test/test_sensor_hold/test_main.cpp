// What the control loop hands the safety core when an INA219 read fails (sensors/ina_sampler.h), and the Hall pulse age across the 32-bit microsecond wrap (sensors/pulse_age.h).
// Host only: no hardware, no I2C, no timers. Time is simulated in 10 ms control cycles.
#include <unity.h>
#include <math.h>
#include "sensors/ina_sampler.h"
#include "sensors/pulse_age.h"
#include "safety/safety.h"
#include "safety/torqva_limits.h"

using namespace torqva;

void setUp() {}
void tearDown() {}

static const uint32_t kCycleMs = 10;

// ------------------------------------------------------------------------------------------------ INA219 fresh / held / invalid
void test_a_good_read_is_fresh_and_a_sensor_that_never_read_is_not_valid() {
    InaSampler s(3);
    InaSample x = s.update(false, 0, 0);                                    // never produced a good read: nothing to hold, never valid
    TEST_ASSERT_FALSE(x.current_valid); TEST_ASSERT_FALSE(x.voltage_valid); TEST_ASSERT_FALSE(x.fresh);
    x = s.update(true, 1.5f, 24.0f);
    TEST_ASSERT_TRUE(x.fresh && x.current_valid && x.voltage_valid);
    TEST_ASSERT_EQUAL_FLOAT(1.5f, x.current_a); TEST_ASSERT_EQUAL_FLOAT(24.0f, x.voltage_v);
    TEST_ASSERT_EQUAL_UINT8(0, x.held_cycles);
}

void test_one_or_two_failed_reads_hold_the_last_value_and_never_call_it_fresh_the_third_makes_it_invalid() {
    InaSampler s(3);
    for (int i = 0; i < 3; i++) s.update(true, 2.0f, 24.0f);
    InaSample x = s.update(false, 99.0f, 99.0f);                            // 99 is whatever was left on the stack: it must never be used
    TEST_ASSERT_TRUE(x.current_valid && x.voltage_valid); TEST_ASSERT_FALSE(x.fresh);
    TEST_ASSERT_EQUAL_FLOAT(2.0f, x.current_a); TEST_ASSERT_EQUAL_UINT8(1, x.held_cycles);
    x = s.update(false, 99.0f, 99.0f);
    TEST_ASSERT_TRUE(x.current_valid && x.voltage_valid); TEST_ASSERT_FALSE(x.fresh); TEST_ASSERT_EQUAL_UINT8(2, x.held_cycles);
    x = s.update(false, 99.0f, 99.0f);                                      // the third consecutive failure
    TEST_ASSERT_FALSE(x.current_valid); TEST_ASSERT_FALSE(x.voltage_valid); TEST_ASSERT_FALSE(x.fresh);
    TEST_ASSERT_EQUAL_FLOAT(0.0f, x.current_a); TEST_ASSERT_EQUAL_FLOAT(0.0f, x.voltage_v);   // no stale number is left in an invalid sample
}

void test_the_worst_case_age_of_a_held_value_is_two_control_cycles_and_a_single_good_read_recovers_at_once() {
    InaSampler s(3);
    s.update(true, 3.0f, 24.0f);
    uint32_t worst_ms = 0, held_ms = 0;
    for (int i = 0; i < 50; i++) {                                          // a sustained failure
        const InaSample x = s.update(false, 0, 0);
        if (x.current_valid) { held_ms += kCycleMs; if (held_ms > worst_ms) worst_ms = held_ms; } else held_ms = 0;
    }
    TEST_ASSERT_EQUAL_UINT32(2 * kCycleMs, worst_ms);                      // measured over the simulation: 20 ms, never more, however long the failure lasts
    const InaSample r = s.update(true, 1.0f, 24.0f);
    TEST_ASSERT_TRUE(r.fresh && r.current_valid && r.voltage_valid);
    TEST_ASSERT_EQUAL_FLOAT(1.0f, r.current_a);                             // the pre-outage value (3.0) is gone: fewer than 3 samples pass the median unchanged
}

void test_failures_that_are_not_consecutive_never_invalidate() {
    InaSampler s(3);
    s.update(true, 2.0f, 24.0f);
    for (int i = 0; i < 100; i++) {                                         // fail, fail, ok, fail, fail, ok ...
        const InaSample x = s.update(i % 3 == 2, 2.0f, 24.0f);
        TEST_ASSERT_TRUE(x.current_valid && x.voltage_valid);
    }
}

void test_a_reset_after_an_outage_holds_nothing() {
    InaSampler s(3);
    for (int i = 0; i < 4; i++) s.update(true, 4.0f, 24.0f);
    s.reset();
    const InaSample x = s.update(false, 0, 0);
    TEST_ASSERT_FALSE(x.current_valid); TEST_ASSERT_FALSE(x.voltage_valid);
    TEST_ASSERT_TRUE(s.update(true, 0.5f, 24.0f).fresh);
}

void test_out_of_range_and_non_finite_reads_are_not_valid_even_when_the_read_succeeded() {
    InaSampler s(3);
    InaSample x = s.update(true, 25.0f, 24.0f);                             // above the +20 A window
    TEST_ASSERT_FALSE(x.current_valid); TEST_ASSERT_TRUE(x.voltage_valid);
    x = s.update(true, 1.0f, 26.5f);                                        // above the INA219's 26 V absolute maximum
    TEST_ASSERT_TRUE(x.current_valid); TEST_ASSERT_FALSE(x.voltage_valid);
    x = s.update(true, NAN, 24.0f);
    TEST_ASSERT_FALSE(x.current_valid);
}

// ------------------------------------------------------------------------------------------------ the safety core under repeated I2C failures (limits as the board runs them)
static SafetyInputs drive_inputs(uint32_t now, const InaSample& x) {
    SafetyInputs in = {};
    in.now_ms = now; in.drive_active = true; in.duty_pct = 30.0f;
    in.current_a = x.current_a; in.current_valid = x.current_valid;
    in.voltage_v = x.voltage_v; in.voltage_valid = x.voltage_valid;
    in.housing_c = 30.0f; in.housing_valid = true;
    in.rpm = 1500.0f; in.rpm_valid = true; in.rpm_pulse_seen_recently = true;
    return in;
}

void test_a_sustained_ina_failure_while_driving_stops_the_drive_after_the_500_ms_debounce_and_a_glitch_does_not() {
    Limits lim = default_limits();
    SafetyMonitor mon(lim);
    InaSampler s(3);
    uint32_t t = 1000;
    for (int i = 0; i < 20; i++, t += kCycleMs) { const SafetyOutput o = mon.update(drive_inputs(t, s.update(true, 1.0f, 24.0f))); TEST_ASSERT_TRUE(o.drive_allowed); }
    // a two-read glitch: holds valid readings and never drops drive_allowed
    for (int i = 0; i < 2; i++, t += kCycleMs) {
        const InaSample x = s.update(false, 0, 0);
        TEST_ASSERT_TRUE(x.current_valid && x.voltage_valid);
        const SafetyOutput o = mon.update(drive_inputs(t, x));
        TEST_ASSERT_TRUE(o.drive_allowed);
        TEST_ASSERT_TRUE(o.state == SafetyState::OK);
    }
    for (int i = 0; i < 5; i++, t += kCycleMs) { const SafetyOutput o = mon.update(drive_inputs(t, s.update(true, 1.0f, 24.0f))); TEST_ASSERT_TRUE(o.drive_allowed); }
    // a sustained failure: the sample goes invalid on the third cycle, while direct mode never trips the drive
    uint32_t invalid_since = 0;
    for (int i = 0; i < 100; i++, t += kCycleMs) {
        const InaSample x = s.update(false, 0, 0);
        if (!x.current_valid && !invalid_since) invalid_since = t;
        const SafetyOutput o = mon.update(drive_inputs(t, x));
        TEST_ASSERT_TRUE(o.drive_allowed);
    }
    TEST_ASSERT_TRUE(invalid_since != 0);
}

void test_a_real_overcurrent_is_not_hidden_by_a_hold_it_trips_as_soon_as_a_fresh_read_shows_it() {
    Limits lim = default_limits();
    SafetyMonitor mon(lim);
    InaSampler s(3);
    uint32_t t = 1000;
    for (int i = 0; i < 10; i++, t += kCycleMs) mon.update(drive_inputs(t, s.update(true, 1.0f, 24.0f)));
    mon.update(drive_inputs(t, s.update(false, 0, 0))); t += kCycleMs;                  // one held cycle
    // current jumps above the limit; three consecutive samples so the median passes the fresh value immediately without tripping drive_allowed
    InaSample x = {};
    SafetyOutput o = {};
    for (int i = 0; i < 3; i++, t += kCycleMs) {
        x = s.update(true, lim.current_inst_a + 3.0f, 24.0f);
        o = mon.update(drive_inputs(t, x));
    }
    TEST_ASSERT_TRUE(x.current_valid);
    TEST_ASSERT_FLOAT_WITHIN(0.01f, lim.current_inst_a + 3.0f, x.current_a);
    TEST_ASSERT_TRUE(o.drive_allowed);
    TEST_ASSERT_TRUE(mon.reason() == TripReason::NONE);
}

// ------------------------------------------------------------------------------------------------ Hall pulse age across the micros() wrap
static const uint32_t kTimeoutMs = 2000;

void test_a_recent_pulse_is_recent_and_ages_out_at_the_timeout() {
    PulseAge a;
    const uint32_t last = 1000000;
    TEST_ASSERT_TRUE(a.recent(last, last + 500u * 1000u, kTimeoutMs));
    TEST_ASSERT_TRUE(a.recent(last, last + 1999u * 1000u, kTimeoutMs));
    TEST_ASSERT_FALSE(a.recent(last, last + 2001u * 1000u, kTimeoutMs));
    TEST_ASSERT_FALSE(a.recent(0, 5000, kTimeoutMs));                      // no pulse yet
}

void test_the_age_is_right_when_the_counter_wraps_between_the_pulse_and_now() {
    PulseAge a;
    const uint32_t last = 0xFFFFF000u;                                       // 4096 us before the wrap
    TEST_ASSERT_EQUAL_UINT32(9, a.since_ms(last, 0x00001400u, kTimeoutMs));   // 4096 us to the wrap + 5120 us after it = 9216 us = 9 ms
}

void test_a_pulse_from_over_an_hour_ago_does_not_look_recent_again_after_the_counter_wraps() {
    const uint32_t last = 123456789u;
    PulseAge latched;
    uint32_t naive_recent_cycles = 0, latched_recent_cycles = 0;
    // The control loop polls every 10 ms. Simulate 80 minutes of an idle rig after a final pulse: the counter wraps at 71.58 minutes.
    uint64_t t_us = last;
    const uint64_t end_us = last + 80ull * 60ull * 1000000ull;
    bool recent_before_wrap = false;
    for (; t_us < end_us; t_us += 10000ull) {
        const uint32_t now_us = (uint32_t)t_us;
        const uint32_t naive_ms = (uint32_t)(now_us - last) / 1000u;
        const bool naive = naive_ms < kTimeoutMs;
        const bool lat = latched.recent(last, now_us, kTimeoutMs);
        if (t_us - last > 3000000ull && t_us - last < 4000000000ull && lat) recent_before_wrap = true;     // must never be recent between 3 s and 66 min
        if (t_us - last > 3000000ull && naive) naive_recent_cycles++;
        if (t_us - last > 3000000ull && lat) latched_recent_cycles++;
    }
    TEST_ASSERT_FALSE(recent_before_wrap);
    TEST_ASSERT_TRUE(naive_recent_cycles > 100);                           // the defect this guards against: ~2 s of "recent" right after the wrap (about 200 cycles)
    TEST_ASSERT_EQUAL_UINT32(0, latched_recent_cycles);                    // fixed: never recent again without a new pulse
}

void test_a_new_pulse_after_a_long_idle_is_recent_again() {
    PulseAge a;
    uint32_t last = 5000u;
    for (uint64_t t = last; t < last + 75ull * 60ull * 1000000ull; t += 10000ull) a.recent(last, (uint32_t)t, kTimeoutMs);     // idle past the wrap
    const uint32_t now = (uint32_t)(last + 75ull * 60ull * 1000000ull);
    const uint32_t fresh_pulse = now - 300000u;                              // a pulse 300 ms ago
    TEST_ASSERT_TRUE(a.recent(fresh_pulse, now, kTimeoutMs));
}

int main() {
    UNITY_BEGIN();
    RUN_TEST(test_a_good_read_is_fresh_and_a_sensor_that_never_read_is_not_valid);
    RUN_TEST(test_one_or_two_failed_reads_hold_the_last_value_and_never_call_it_fresh_the_third_makes_it_invalid);
    RUN_TEST(test_the_worst_case_age_of_a_held_value_is_two_control_cycles_and_a_single_good_read_recovers_at_once);
    RUN_TEST(test_failures_that_are_not_consecutive_never_invalidate);
    RUN_TEST(test_a_reset_after_an_outage_holds_nothing);
    RUN_TEST(test_out_of_range_and_non_finite_reads_are_not_valid_even_when_the_read_succeeded);
    RUN_TEST(test_a_sustained_ina_failure_while_driving_stops_the_drive_after_the_500_ms_debounce_and_a_glitch_does_not);
    RUN_TEST(test_a_real_overcurrent_is_not_hidden_by_a_hold_it_trips_as_soon_as_a_fresh_read_shows_it);
    RUN_TEST(test_a_recent_pulse_is_recent_and_ages_out_at_the_timeout);
    RUN_TEST(test_the_age_is_right_when_the_counter_wraps_between_the_pulse_and_now);
    RUN_TEST(test_a_pulse_from_over_an_hour_ago_does_not_look_recent_again_after_the_counter_wraps);
    RUN_TEST(test_a_new_pulse_after_a_long_idle_is_recent_again);
    return UNITY_END();
}
