// Hall pulse qualification: the bench defect (a stationary, unpowered motor read as a valid ~23,900 rpm) and the cases that must stay valid.
#include <unity.h>
#include "sensors/hall_qualifier.h"

using namespace torqva;

void setUp() {}
void tearDown() {}

void test_a_saturated_period_is_noise_so_the_bench_defect_is_not_a_valid_speed() {
    HallQualifier q; uint32_t acc = 0;
    bool n = false;
    for (uint32_t t = 0; t <= 2000; t += 10) { acc += 4; n = q.update(t, acc, 0, 23955.0f); }      // the observed 23,955 rpm
    TEST_ASSERT_TRUE(n);
}

void test_genuine_speeds_through_the_overspeed_range_stay_valid() {
    const float rpms[] = {0.0f, 300.0f, 1500.0f, 3000.0f, 3700.0f, 6000.0f, 12000.0f, 19000.0f};
    for (float r : rpms) {
        HallQualifier q; uint32_t acc = 0; bool n = false;
        for (uint32_t t = 0; t <= 1000; t += 10) { acc += (r > 0 ? (uint32_t)(r / 60.0f * 0.01f) : 0); n = q.update(t, acc, 0, r); }
        TEST_ASSERT_FALSE(n);                                                                       // overspeed (3600+) must still be a real, measurable speed
    }
}

void test_a_few_bounce_edges_per_revolution_do_not_make_noise() {
    HallQualifier q; uint32_t acc = 0, rej = 0; bool n = false;
    for (uint32_t t = 0; t <= 2000; t += 10) { acc += 5; rej += 15; n = q.update(t, acc, rej, 3000.0f); }   // 3 bounce edges per accepted pulse
    TEST_ASSERT_FALSE(n);
}

void test_an_edge_burst_with_no_clean_pulses_is_noise_even_below_the_saturation_band() {
    HallQualifier q; uint32_t acc = 0, rej = 0; bool n = false;
    for (uint32_t t = 0; t <= 500; t += 10) { acc += 1; rej += 40; n = q.update(t, acc, rej, 6000.0f); }  // 40 rejected edges per accepted pulse
    TEST_ASSERT_TRUE(n);
}

void test_a_single_saturated_glitch_does_not_trigger_noise() {
    HallQualifier q; uint32_t acc = 0;
    TEST_ASSERT_FALSE(q.update(0, ++acc, 0, 23955.0f));
    TEST_ASSERT_FALSE(q.update(10, acc, 0, 0.0f));
    TEST_ASSERT_FALSE(q.noise());
}

void test_noise_is_held_then_released_and_cannot_flicker_valid() {
    HallQualifier q; uint32_t acc = 0; uint32_t t = 0;
    for (; t <= 200; t += 10) { acc += 4; q.update(t, acc, 0, 23955.0f); }
    TEST_ASSERT_TRUE(q.noise());
    uint32_t t2 = t;
    q.update(t2 += 10, acc, 0, 2000.0f);                                                            // a single clean-looking sample right after the noise
    TEST_ASSERT_TRUE(q.noise());                                                                    // still held
    bool n = true;
    for (uint32_t k = 0; k <= 1200; k += 10) n = q.update(t2 += 10, acc, 0, 2000.0f);
    TEST_ASSERT_FALSE(n);                                                                           // released after the hold
}

int main() {
    UNITY_BEGIN();
    RUN_TEST(test_a_saturated_period_is_noise_so_the_bench_defect_is_not_a_valid_speed);
    RUN_TEST(test_genuine_speeds_through_the_overspeed_range_stay_valid);
    RUN_TEST(test_a_few_bounce_edges_per_revolution_do_not_make_noise);
    RUN_TEST(test_an_edge_burst_with_no_clean_pulses_is_noise_even_below_the_saturation_band);
    RUN_TEST(test_a_single_saturated_glitch_does_not_trigger_noise);
    RUN_TEST(test_noise_is_held_then_released_and_cannot_flicker_valid);
    return UNITY_END();
}
