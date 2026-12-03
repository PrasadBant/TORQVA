// Edge Neural AI unit tests (host): features, INT8 runtime and the scoring state machine against golden vectors from the Python reference,
// plus the optional telemetry frame and its isolation from the existing device. Host execution only.
#include <unity.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <string>
#include "edge_ai/edge_ai.h"
#include "edge_ai/edge_model.h"
#include "shared/device.h"
#include "golden.h"
#include "sensors/acoustic.h"
#include "communication/protocol.h"

using namespace torqva;

static const int32_t* gw(int i) { return i == 0 ? g0_words : i == 1 ? g1_words : i == 2 ? g2_words : g3_words; }
static const float* gfeat(int i) { return i == 0 ? g0_features : i == 1 ? g1_features : g2_features; }
static const float* gx(int i) { return i == 0 ? g0_x : i == 1 ? g1_x : g2_x; }
static const int32_t* gacc(int i) { return i == 0 ? g0_acc : i == 1 ? g1_acc : g2_acc; }
static float gmse(int i) { return i == 0 ? g0_mse : i == 1 ? g1_mse : g2_mse; }

void setUp() {}
void tearDown() {}

static void test_features_match_the_python_reference_on_golden_windows() {
    for (int c = 0; c < 3; c++) {
        float f[edge::kFeatures];
        const uint8_t q = edge::extract_features(gw(c), 1024, f);
        TEST_ASSERT_EQUAL_UINT8(edge::Q_OK, q);
        for (int i = 0; i < edge::kFeatures; i++) {
            const float ref = gfeat(c)[i];
            const float tol = 1.0e-4f * fabsf(ref) + 2.0e-3f;       // measured worst case is ~5e-3 on centroid_hz (a 1.7e-6 relative error); see the parity report
            if (fabsf(f[i] - ref) > tol) { char m[96]; snprintf(m, sizeof(m), "case %d feature %d: %g vs %g", c, i, (double)f[i], (double)ref); TEST_FAIL_MESSAGE(m); }
        }
    }
}

static void test_signal_quality_classification() {
    float f[edge::kFeatures];
    static int32_t zeros[1024];
    TEST_ASSERT_EQUAL_UINT8(edge::Q_NO_SIGNAL, edge::extract_features(zeros, 1024, f));
    TEST_ASSERT_EQUAL_UINT8(edge::Q_CLIPPED, edge::extract_features(g3_words, 1024, f));
    TEST_ASSERT_EQUAL_UINT8(edge::Q_BAD_FEATURES, edge::extract_features(g0_words, 512, f));
    TEST_ASSERT_EQUAL_UINT8(edge::Q_BAD_FEATURES, edge::extract_features(nullptr, 1024, f));
}

static void test_model_accumulators_are_bit_identical_and_mse_matches() {
    for (int c = 0; c < 3; c++) {
        int32_t acc[edge::kAccTotal];
        const float mse = edge::infer(gx(c), nullptr, acc);
        for (int i = 0; i < edge::kAccTotal; i++) TEST_ASSERT_EQUAL_INT32(gacc(c)[i], acc[i]);
        TEST_ASSERT_FLOAT_WITHIN(1.0e-5f * gmse(c) + 1.0e-9f, gmse(c), mse);
    }
}

static void test_standardisation_reproduces_the_golden_model_input() {
    float x[edge::kModelInputs];
    edge::standardize(g0_features, g0_rpm, x);
    for (int i = 0; i < edge::kModelInputs; i++) TEST_ASSERT_FLOAT_WITHIN(1.0e-3f, g0_x[i], x[i]);
}

static EdgeAi warmed() {            // an instance that has settled into NORMAL on the healthy golden window
    EdgeAi ai;
    for (int i = 0; i < 3; i++) ai.submit_features(g0_features, edge::Q_OK, g0_rpm, true, 100 + i);
    return ai;
}

static void test_healthy_window_is_normal_and_not_a_fault() {
    EdgeAi ai = warmed();
    TEST_ASSERT_EQUAL_UINT8(2, ai.snapshot().state);                // NORMAL
    TEST_ASSERT_TRUE(ai.snapshot().valid);
    TEST_ASSERT_TRUE(ai.snapshot().norm_score < 1.0f);
}

static void test_unfamiliar_sound_becomes_suspect_then_persistent_anomaly_and_then_clears() {
    EdgeAi ai = warmed();
    float odd[edge::kFeatures];
    memcpy(odd, g0_features, sizeof(odd));
    odd[0] += 25.0f; odd[4] *= 3.0f; odd[8] += 15.0f;               // loud, bright and strong low band: far from the healthy reference
    ai.submit_features(odd, edge::Q_OK, g0_rpm, true, 1000);
    TEST_ASSERT_EQUAL_UINT8(3, ai.snapshot().state);                // one window: SUSPECT only
    TEST_ASSERT_TRUE(ai.snapshot().norm_score >= 1.0f);
    for (int i = 0; i < 2; i++) ai.submit_features(odd, edge::Q_OK, g0_rpm, true, 1001 + i);
    TEST_ASSERT_EQUAL_UINT8(3, ai.snapshot().state);                // still below the persistence count
    ai.submit_features(odd, edge::Q_OK, g0_rpm, true, 1010);
    TEST_ASSERT_EQUAL_UINT8(4, ai.snapshot().state);                // 4 consecutive windows: ANOMALY
    TEST_ASSERT_TRUE(ai.snapshot().severity >= 1);
    for (int i = 0; i < 5; i++) ai.submit_features(g0_features, edge::Q_OK, g0_rpm, true, 1100 + i);
    TEST_ASSERT_EQUAL_UINT8(4, ai.snapshot().state);                // hysteresis: needs 6 healthy windows to clear
    ai.submit_features(g0_features, edge::Q_OK, g0_rpm, true, 1200);
    TEST_ASSERT_EQUAL_UINT8(2, ai.snapshot().state);
}

static void test_stopped_motor_missing_speed_and_bad_input_abstain_instead_of_alarming() {
    EdgeAi ai = warmed();
    ai.submit_features(g0_features, edge::Q_OK, 0.0f, true, 2000);
    TEST_ASSERT_EQUAL_UINT8(1, ai.snapshot().state);                // NOT_RUNNING
    TEST_ASSERT_EQUAL_UINT8(edge::Q_STOPPED, ai.snapshot().quality);
    ai.submit_features(g0_features, edge::Q_OK, 0.0f, false, 2001);
    TEST_ASSERT_EQUAL_UINT8(0, ai.snapshot().state);                // UNAVAILABLE: no speed context
    TEST_ASSERT_EQUAL_UINT8(edge::Q_NO_SPEED, ai.snapshot().quality);
    ai.submit_features(g0_features, edge::Q_CLIPPED, g0_rpm, true, 2002);
    TEST_ASSERT_EQUAL_UINT8(0, ai.snapshot().state);                // clipping never becomes an anomaly
    TEST_ASSERT_EQUAL_UINT8(edge::Q_CLIPPED, ai.snapshot().quality);
    TEST_ASSERT_FALSE(ai.snapshot().valid);
    ai.submit(g1_words, 300, g1_rpm, true, 2003);                   // wrong length
    TEST_ASSERT_EQUAL_UINT8(0, ai.snapshot().state);
    TEST_ASSERT_TRUE(ai.snapshot().dropped >= 1);
}

static uint32_t g_fake_us = 0;
static uint32_t fake_micros() { return g_fake_us += 137; }

static void test_timing_instrumentation_records_worst_case_and_counts_windows() {
    EdgeAi ai;
    ai.set_micros(fake_micros);
    for (int i = 0; i < 5; i++) ai.submit(g0_words, 1024, g0_rpm, true, 3000 + i);
    const EdgeSnapshot& s = ai.snapshot();
    TEST_ASSERT_EQUAL_UINT32(5, s.window_count);
    TEST_ASSERT_TRUE(s.feature_us > 0);
    TEST_ASSERT_TRUE(s.inference_us > 0);
    TEST_ASSERT_TRUE(s.max_total_us >= s.feature_us + s.inference_us);
    TEST_ASSERT_EQUAL_STRING("ea-0.1.0", s.model);
}

// --- the optional telemetry frame and its isolation from the existing device ---------------------------------------------------------------
static DeviceConfig dev_cfg(bool edge) {
    DeviceConfig c = {};
    c.fw_version = "3.0.0-test"; c.wiring_id = "SIM"; c.mode = "SIM";
    strcpy(c.key, "sim-key");
    c.control_enabled = true; c.kp = 0.01f; c.ki = 0.03f; c.relaxed_interlocks = true; c.audio_supported = true;
    c.edge_supported = edge;
    return c;
}
static std::string step_and_collect(Device& d, const HalIn& in) {
    d.step(in);
    std::string all;
    char b[320];
    while (d.pop_line(b, sizeof(b))) { all += b; all += "\n"; }
    return all;
}
static HalIn base_in(uint32_t t) {
    HalIn in = {};
    in.now_ms = t; in.rpm = 1500; in.rpm_valid = true; in.current_valid = in.voltage_valid = true; in.voltage_v = 12; in.current_a = 0.5f; in.pulse_recent = true;
    return in;
}

static void test_edge_frame_is_emitted_only_when_the_build_declares_the_module() {
    EdgeAi ai = warmed();
    HalIn in = base_in(1000);
    in.edge = ai.snapshot();
    {
        Device d(default_limits(), dev_cfg(true));
        const std::string s = step_and_collect(d, in);
        TEST_ASSERT_TRUE(s.find("\"t\":\"edge\"") != std::string::npos);
        TEST_ASSERT_TRUE(s.find("\"mv\":\"ea-0.1.0\"") != std::string::npos);
        TEST_ASSERT_TRUE(s.find("\"fv\":\"edge_feat_v1\"") != std::string::npos);
        TEST_ASSERT_TRUE(s.find("\"ok\":1") != std::string::npos);
    }
    {
        Device d(default_limits(), dev_cfg(false));                 // an existing build: no frame, nothing else changes
        const std::string s = step_and_collect(d, in);
        TEST_ASSERT_TRUE(s.find("\"t\":\"edge\"") == std::string::npos);
        TEST_ASSERT_TRUE(s.find("\"t\":\"audio\"") != std::string::npos);
    }
}

static void test_edge_frame_without_a_score_carries_only_state_and_quality() {
    EdgeAi ai;
    ai.submit_features(g0_features, edge::Q_CLIPPED, g0_rpm, true, 10);
    HalIn in = base_in(1000);
    in.edge = ai.snapshot();
    Device d(default_limits(), dev_cfg(true));
    const std::string s = step_and_collect(d, in);
    TEST_ASSERT_TRUE(s.find("\"t\":\"edge\"") != std::string::npos);
    TEST_ASSERT_TRUE(s.find("\"ok\":0") != std::string::npos);
    TEST_ASSERT_TRUE(s.find("\"sc\"") == std::string::npos);
}

static void test_an_edge_anomaly_never_changes_what_the_motor_is_told_to_do() {
    // The same sensor inputs with a healthy and with a strongly anomalous Edge AI result must produce identical actuator output.
    EdgeAi healthy = warmed(), odd = warmed();
    float f[edge::kFeatures];
    memcpy(f, g0_features, sizeof(f)); f[0] += 30.0f; f[8] += 20.0f;
    for (int i = 0; i < 6; i++) odd.submit_features(f, edge::Q_OK, g0_rpm, true, 500 + i);
    TEST_ASSERT_EQUAL_UINT8(4, odd.snapshot().state);
    Device a(default_limits(), dev_cfg(true)), b(default_limits(), dev_cfg(true));
    for (uint32_t t = 0; t < 400; t += 10) {
        HalIn ia = base_in(t), ib = base_in(t);
        ia.edge = healthy.snapshot(); ib.edge = odd.snapshot();
        const HalOut oa = a.step(ia), ob = b.step(ib);
        TEST_ASSERT_EQUAL(oa.driver_enable, ob.driver_enable);
        TEST_ASSERT_EQUAL_FLOAT(oa.duty_pct, ob.duty_pct);
        TEST_ASSERT_EQUAL(oa.relay_on, ob.relay_on);
        TEST_ASSERT_TRUE(a.safety().state() == b.safety().state());
    }
}

static bool is_hex16(const char* h) {
    if (!h || strlen(h) != 16) return false;
    for (const char* p = h; *p; p++) if (!((*p >= '0' && *p <= '9') || (*p >= 'a' && *p <= 'f'))) return false;
    return true;
}

static void test_model_identity_hash_quantization_and_loaded_check() {
    TEST_ASSERT_TRUE(edge::model_loaded());
    TEST_ASSERT_TRUE(is_hex16(edge::model_hash()));
    TEST_ASSERT_EQUAL_STRING(edge::model_hash(), edge::model_hash());          // stable
    TEST_ASSERT_EQUAL_STRING("int8", edge::quantization());
    EdgeAi ai = warmed();
    const EdgeSnapshot& s = ai.snapshot();
    TEST_ASSERT_TRUE(s.model_loaded);
    TEST_ASSERT_EQUAL_STRING(edge::model_hash(), s.model_hash);
    TEST_ASSERT_EQUAL_STRING("int8", s.quant);
    HalIn in = base_in(1000);
    in.edge = s;
    Device d(default_limits(), dev_cfg(true));
    const std::string out = step_and_collect(d, in);
    TEST_ASSERT_TRUE(out.find("\"t\":\"edm\"") != std::string::npos);
    TEST_ASSERT_TRUE(out.find(std::string("\"mh\":\"") + edge::model_hash() + "\"") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"qz\":\"int8\"") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"ml\":1") != std::string::npos);
    TEST_ASSERT_TRUE(s.flash_bytes > 500 && s.flash_bytes < 4096);                  // ~1 KB of INT8 weights and float constants
    TEST_ASSERT_TRUE(s.ram_bytes > 18000 && s.ram_bytes < 20000);                   // static feature workspace + arena
    TEST_ASSERT_TRUE(s.arena_bytes > 0 && s.arena_bytes < 512);
    TEST_ASSERT_TRUE(out.find("\"fb\":") != std::string::npos && out.find("\"rb\":") != std::string::npos && out.find("\"ab\":") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"ius\":") != std::string::npos);                 // latency fields travel with a valid score
}

static void test_a_snapshot_without_a_loaded_model_is_never_reported_as_a_valid_score() {
    EdgeAi ai = warmed();
    HalIn in = base_in(1000);
    in.edge = ai.snapshot();
    in.edge.model_loaded = false;                                                  // as if the compiled network had failed its structural check
    Device d(default_limits(), dev_cfg(true));
    const std::string out = step_and_collect(d, in);
    TEST_ASSERT_TRUE(out.find("\"t\":\"edge\"") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"ok\":0") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"ml\":0") != std::string::npos);                    // reported by the edm frame
    TEST_ASSERT_TRUE(out.find("\"sc\"") == std::string::npos);
}

static void test_worst_case_edge_and_acoustic_spectrum_frames_fit_the_device_line() {
    char b[320];
    EdgeFrame ef = {};
    ef.seq = 4294967295u; ef.ts_ms = 4294967295u; ef.ok = true; ef.state = 4; ef.quality = 5; ef.severity = 3; ef.speed_bin = 3;
    ef.norm_score = 999999.0f; ef.mse = 999999.0f; ef.threshold = 999999.0f; ef.rpm = 69999.9f;
    ef.feature_us = ef.inference_us = ef.max_total_us = ef.dropped = ef.window_count = ef.window_ts_ms = 4294967295u;
    ef.model = "ea-0.1.0"; ef.feature_version = "edge_feat_v1";
    const size_t n = encode_edge(b, sizeof(b), ef);
    TEST_ASSERT_TRUE(n > 0 && n < sizeof(b));
    EdgeModelFrame mf = {};
    mf.seq = mf.ts_ms = 4294967295u; mf.model_loaded = true; mf.model = "ea-0.1.0-longer"; mf.feature_version = "edge_feat_v1_long_name"; mf.model_hash = "0123456789abcdef"; mf.quant = "int8";
    mf.flash_bytes = mf.ram_bytes = mf.arena_bytes = mf.feature_us = mf.inference_us = mf.max_total_us = mf.window_count = 4294967295u;
    const size_t k = encode_edm(b, sizeof(b), mf);
    TEST_ASSERT_TRUE(k > 0 && k < sizeof(b));
    AudioSpecFrame sf = {};
    sf.seq = 4294967295u; sf.ts_ms = 4294967295u; sf.f1_hz = 62.5f; sf.df_hz = 187.5f; sf.fs_hz = 16000; sf.nfft = 1024;
    for (int i = 0; i < 40; i++) sf.db[i] = -120;
    const size_t m = encode_asp(b, sizeof(b), sf);
    TEST_ASSERT_TRUE(m > 0 && m < sizeof(b));
    TEST_ASSERT_TRUE(std::string(b).find("\"t\":\"asp\"") == 1);
}

static void test_acoustic_spectrum_puts_a_tone_in_its_band_and_is_consistent_with_dbfs() {
    static int32_t w[1024];
    const float f0 = 1000.0f;                                                     // group (1000/15.625 - 4)/12 = 5
    for (int i = 0; i < 1024; i++) w[i] = (int32_t)(0.25f * 8388607.0f * sinf(2.0f * 3.14159265f * f0 * (float)i / 16000.0f)) * 256;
    const AcousticFeatures a = analyze_acoustic_i2s32(w, 1024, 16000, 5);
    TEST_ASSERT_TRUE(a.valid && a.fft_ok && a.spec_ok);
    int best = 0;
    for (size_t g = 1; g < kAcousticSpecBins; g++) if (a.spec_db[g] > a.spec_db[best]) best = (int)g;
    TEST_ASSERT_EQUAL_INT(5, best);
    TEST_ASSERT_INT_WITHIN(2, (int)lrintf(a.dbfs), a.spec_db[best]);             // a pure tone: its band carries (almost) all of the window's power
    for (size_t g = 0; g < kAcousticSpecBins; g++) TEST_ASSERT_TRUE(a.spec_db[g] >= -120 && a.spec_db[g] <= 0);
    const AcousticFeatures short_win = analyze_acoustic_i2s32(w, 512, 16000, 5);  // no full FFT window: no spectrum is claimed
    TEST_ASSERT_FALSE(short_win.spec_ok);
}

static void test_asp_frame_is_emitted_only_by_builds_that_declare_it_and_only_for_new_valid_windows() {
    static int32_t w[1024];
    for (int i = 0; i < 1024; i++) w[i] = (int32_t)(0.1f * 8388607.0f * sinf(2.0f * 3.14159265f * 440.0f * (float)i / 16000.0f)) * 256;
    HalIn in = base_in(3000);
    in.audio = analyze_acoustic_i2s32(w, 1024, 16000, 2990);
    DeviceConfig c = dev_cfg(true); c.audio_spec_supported = true;
    Device d(default_limits(), c);
    std::string s = step_and_collect(d, in);
    TEST_ASSERT_TRUE(s.find("\"t\":\"asp\"") != std::string::npos);
    TEST_ASSERT_TRUE(s.find("\"f1\":62.50,\"df\":187.50") != std::string::npos);
    in.now_ms = 6000; s = step_and_collect(d, in);                                 // the same window again: no repeated spectrum
    TEST_ASSERT_TRUE(s.find("\"t\":\"asp\"") == std::string::npos);
    in.audio.valid = false; in.audio.ts_ms = 5990; in.now_ms = 9000; s = step_and_collect(d, in);   // an invalid window: nothing
    TEST_ASSERT_TRUE(s.find("\"t\":\"asp\"") == std::string::npos);
    Device legacy(default_limits(), dev_cfg(true));                                // a build without the flag never sends it
    in = base_in(3000); in.audio = analyze_acoustic_i2s32(w, 1024, 16000, 2990);
    TEST_ASSERT_TRUE(step_and_collect(legacy, in).find("\"t\":\"asp\"") == std::string::npos);
}

static void test_encode_asp_enforces_bounds_and_rejects_non_finite() {
    char b[320];
    AudioSpecFrame sf = {};
    sf.seq = 1; sf.ts_ms = 2000; sf.f1_hz = 62.5f; sf.df_hz = 187.5f; sf.fs_hz = 16000; sf.nfft = 1024;
    sf.db[0] = -125; sf.db[1] = 12;
    const size_t ok_len = encode_asp(b, sizeof(b), sf);
    TEST_ASSERT_TRUE(ok_len > 0 && ok_len < sizeof(b));
    TEST_ASSERT_TRUE(std::string(b).find("\"db\":[-120,0,") != std::string::npos);
    sf.df_hz = 0.0f;
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)encode_asp(b, sizeof(b), sf));
    sf.df_hz = 187.5f; sf.f1_hz = NAN;
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)encode_asp(b, sizeof(b), sf));
}

static void test_ctl_timing_instrumentation_fits_line_and_is_isolated_from_edge_ai() {
    EdgeAi odd = warmed();
    float f[edge::kFeatures];
    memcpy(f, g0_features, sizeof(f)); f[0] += 30.0f; f[8] += 20.0f;
    for (int i = 0; i < 6; i++) odd.submit_features(f, edge::Q_OK, g0_rpm, true, 500 + i);
    Device a(default_limits(), dev_cfg(true)), b(default_limits(), dev_cfg(true));
    std::string sa, sb;
    for (uint32_t t = 0; t <= 250; t += 10) {
        HalIn ia = base_in(t), ib = base_in(t);
        ia.loop_exec_us = 340u + (t == 100 ? 120u : 0u);
        ia.loop_period_us = 10020u;
        ib.loop_exec_us = ia.loop_exec_us;
        ib.loop_period_us = ia.loop_period_us;
        ib.edge = odd.snapshot();
        const HalOut oa = a.step(ia), ob = b.step(ib);
        TEST_ASSERT_EQUAL(oa.driver_enable, ob.driver_enable);
        TEST_ASSERT_EQUAL_FLOAT(oa.duty_pct, ob.duty_pct);
        char buf[320];
        while (a.pop_line(buf, sizeof(buf))) { TEST_ASSERT_TRUE(strlen(buf) < 320); sa += buf; sa += "\n"; }
        while (b.pop_line(buf, sizeof(buf))) { TEST_ASSERT_TRUE(strlen(buf) < 320); sb += buf; sb += "\n"; }
    }
    TEST_ASSERT_TRUE(sa.find("\"t\":\"ctl\"") != std::string::npos);
    TEST_ASSERT_TRUE(sa.find("\"lx\":460,\"lp\":10020") != std::string::npos);
    TEST_ASSERT_TRUE(sb.find("\"lx\":460,\"lp\":10020") != std::string::npos);
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_features_match_the_python_reference_on_golden_windows);
    RUN_TEST(test_signal_quality_classification);
    RUN_TEST(test_model_accumulators_are_bit_identical_and_mse_matches);
    RUN_TEST(test_standardisation_reproduces_the_golden_model_input);
    RUN_TEST(test_healthy_window_is_normal_and_not_a_fault);
    RUN_TEST(test_unfamiliar_sound_becomes_suspect_then_persistent_anomaly_and_then_clears);
    RUN_TEST(test_stopped_motor_missing_speed_and_bad_input_abstain_instead_of_alarming);
    RUN_TEST(test_timing_instrumentation_records_worst_case_and_counts_windows);
    RUN_TEST(test_edge_frame_is_emitted_only_when_the_build_declares_the_module);
    RUN_TEST(test_edge_frame_without_a_score_carries_only_state_and_quality);
    RUN_TEST(test_an_edge_anomaly_never_changes_what_the_motor_is_told_to_do);
    RUN_TEST(test_model_identity_hash_quantization_and_loaded_check);
    RUN_TEST(test_a_snapshot_without_a_loaded_model_is_never_reported_as_a_valid_score);
    RUN_TEST(test_worst_case_edge_and_acoustic_spectrum_frames_fit_the_device_line);
    RUN_TEST(test_acoustic_spectrum_puts_a_tone_in_its_band_and_is_consistent_with_dbfs);
    RUN_TEST(test_asp_frame_is_emitted_only_by_builds_that_declare_it_and_only_for_new_valid_windows);
    RUN_TEST(test_encode_asp_enforces_bounds_and_rejects_non_finite);
    RUN_TEST(test_ctl_timing_instrumentation_fits_line_and_is_isolated_from_edge_ai);
    return UNITY_END();
}
