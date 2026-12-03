// Bounded raw acoustic capture: the engine (edge_capture.h) and the Device's authenticated cap_start / cap_stop frames. Host only; nothing is flashed.
#include <unity.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <string>
#include <vector>
#include "edge_ai/edge_capture.h"
#include "shared/device.h"
#include "shared/sha256.h"

using namespace torqva;
using namespace torqva::edge;

void setUp() {}
void tearDown() {}

// ----------------------------------------------------------------------------------------------------------------------------- helpers
static uint32_t crc32_ref(const std::vector<uint8_t>& v) {                 // independent bitwise zlib CRC-32
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < v.size(); i++) { c ^= v[i]; for (int b = 0; b < 8; b++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return c ^ 0xFFFFFFFFu;
}
static std::string fld(const std::string& l, const char* name) {           // value of "name":"..." or "name":123
    std::string k = std::string("\"") + name + "\":";
    size_t p = l.find(k);
    if (p == std::string::npos) return "";
    p += k.size();
    if (l[p] == '"') { size_t e = l.find('"', p + 1); return l.substr(p + 1, e - p - 1); }
    size_t e = l.find_first_of(",}", p);
    return l.substr(p, e - p);
}
static std::vector<int32_t> window(int seed) {
    std::vector<int32_t> w(1024);
    for (int i = 0; i < 1024; i++) {
        const int v = (int)(2.0e6 * sin(0.05 * i + seed)) + (seed * 977 + i * 31) % 4001 - 2000;
        w[i] = (int32_t)(v * 256);                                          // 24-bit MSB-aligned like the INMP441
    }
    w[7] = (int32_t)0x80000000u;                                             // the most negative 24-bit sample must survive the round trip
    return w;
}
struct Pulled { std::string line, t; };
static std::vector<Pulled> drain(EdgeCapture& c, uint32_t& seq, int max_lines = 100000) {
    std::vector<Pulled> out;
    char b[320];
    for (int i = 0; i < max_lines; i++) {
        const size_t n = c.next_line(b, sizeof(b), seq, 1000 + seq);
        if (!n) break;
        TEST_ASSERT_TRUE(n < 320);
        seq++;
        out.push_back({b, fld(b, "t")});
    }
    return out;
}

// ----------------------------------------------------------------------------------------------------------------------------- engine
static void test_a_capture_is_off_by_default_and_ignores_everything() {
    EdgeCapture c; uint32_t seq = 1;
    auto w = window(1);
    c.offer_window(w.data(), 1024, 1500.0f, true, 10);
    TEST_ASSERT_FALSE(c.active());
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)drain(c, seq).size());
}

static void test_start_parameters_are_bounded_and_a_second_capture_is_refused() {
    EdgeCapture c;
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("exp1", 0, 2, 0));
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("exp1", kCapMaxWindows + 1, 2, 0));
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("exp1", 5, 1, 0));                    // at most one window per two acquired
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("exp1", 5, kCapMaxEvery + 1, 0));
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("", 5, 2, 0));
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("bad id", 5, 2, 0));
    TEST_ASSERT_EQUAL_STRING("BAD_CAP_PARAMS", c.start("abcdefghijklm", 5, 2, 0));          // 13 characters
    TEST_ASSERT_FALSE(c.active());
    TEST_ASSERT_NULL(c.start("exp1", 5, 2, 0));
    TEST_ASSERT_EQUAL_STRING("CAPTURE_BUSY", c.start("exp2", 5, 2, 0));
}

static void test_a_full_capture_round_trips_every_sample_with_a_valid_crc_and_metadata() {
    EdgeCapture c; uint32_t seq = 100;
    TEST_ASSERT_NULL(c.start("rt1", 3, 2, 500));
    auto head = drain(c, seq);
    TEST_ASSERT_EQUAL_UINT32(1, (uint32_t)head.size());
    TEST_ASSERT_EQUAL_STRING("caps", head[0].t.c_str());
    TEST_ASSERT_EQUAL_STRING("started", fld(head[0].line, "st").c_str());
    TEST_ASSERT_EQUAL_STRING("16000", fld(head[0].line, "fs").c_str());                       // sampling metadata
    TEST_ASSERT_EQUAL_STRING("24", fld(head[0].line, "bits").c_str());
    TEST_ASSERT_EQUAL_STRING("1024", fld(head[0].line, "win").c_str());
    int taken = 0;
    std::vector<std::vector<int32_t>> sent;
    std::vector<Pulled> all;
    for (int off = 0; off < 12 && taken < 3; off++) {                                          // the platform keeps offering windows (decimation 2: every other one is taken)
        auto w = window(off);
        c.offer_window(w.data(), 1024, 1500.0f + off, true, 600 + off * 530);
        if (c.sent() + 0 <= (uint32_t)taken) {}
        auto lines = drain(c, seq);
        for (auto& l : lines) all.push_back(l);
        for (auto& l : lines) if (l.t == "capw") { taken++; }
        if (!lines.empty() && lines[0].t == "capc") sent.push_back(w);
    }
    // reassemble from the lines and compare with what was offered
    int win = -1; std::vector<uint8_t> bytes; std::vector<int32_t> got; int next_chunk = 0; int ok_windows = 0; uint32_t last_seq = 0;
    for (auto& l : all) {
        const uint32_t s = (uint32_t)atoi(fld(l.line, "seq").c_str());
        if (last_seq) TEST_ASSERT_EQUAL_UINT32(last_seq + 1, s);                              // gapless sequence numbers across the capture lines
        last_seq = s;
        if (l.t == "capc") {
            if (atoi(fld(l.line, "c").c_str()) == 0) { bytes.clear(); next_chunk = 0; win = atoi(fld(l.line, "w").c_str()); }
            TEST_ASSERT_EQUAL_INT(next_chunk, atoi(fld(l.line, "c").c_str()));
            next_chunk++;
            const std::string d = fld(l.line, "d");
            TEST_ASSERT_EQUAL_UINT32(96, (uint32_t)d.size());
            for (size_t i = 0; i < d.size(); i += 2) bytes.push_back((uint8_t)strtol(d.substr(i, 2).c_str(), nullptr, 16));
        } else if (l.t == "capw") {
            TEST_ASSERT_EQUAL_INT(64, next_chunk);
            TEST_ASSERT_EQUAL_UINT32(3072, (uint32_t)bytes.size());
            char want[16]; snprintf(want, sizeof(want), "%08lx", (unsigned long)crc32_ref(bytes));
            TEST_ASSERT_EQUAL_STRING(want, fld(l.line, "crc").c_str());                        // integrity: the host recomputes exactly this
            TEST_ASSERT_EQUAL_STRING("1024", fld(l.line, "n").c_str());
            TEST_ASSERT_EQUAL_INT(win, atoi(fld(l.line, "w").c_str()));
            for (size_t i = 0; i < bytes.size(); i += 3) {
                int32_t v = (int32_t)(bytes[i] | (bytes[i + 1] << 8) | (bytes[i + 2] << 16));
                if (v & 0x800000) v |= ~0xFFFFFF;                                            // sign-extend the 24-bit sample
                got.push_back(v);
            }
            const std::vector<int32_t>& orig = sent[ok_windows];
            for (int i = 0; i < 1024; i++) TEST_ASSERT_EQUAL_INT32(orig[i] >> 8, got[ok_windows * 1024 + i]);
            ok_windows++;
        }
    }
    TEST_ASSERT_EQUAL_INT(3, ok_windows);
    auto tail = drain(c, seq);
    // the final 'done' status may already have been drained with the last window
    bool done = !all.empty() && all.back().t == "caps";
    if (!tail.empty()) done = tail.back().t == "caps" && fld(tail.back().line, "st") == "done";
    TEST_ASSERT_TRUE(done);
    TEST_ASSERT_FALSE(c.active());                                                              // the capture ended by itself
    auto w = window(99);
    c.offer_window(w.data(), 1024, 1500.0f, true, 9000);
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)drain(c, seq).size());                                // and nothing more is ever sent
}

static void test_decimation_takes_one_window_in_n_and_never_more_than_requested() {
    EdgeCapture c; uint32_t seq = 1;
    TEST_ASSERT_NULL(c.start("dec", 4, 3, 0));
    drain(c, seq);
    int windows = 0;
    for (int i = 0; i < 30; i++) {
        auto w = window(i);
        c.offer_window(w.data(), 1024, 1500.0f, true, 100 + i * 530);
        for (auto& l : drain(c, seq)) if (l.t == "capw") windows++;
    }
    TEST_ASSERT_EQUAL_INT(4, windows);
}

static void test_a_busy_buffer_drops_the_new_window_counts_it_and_keeps_the_old_one_intact() {
    EdgeCapture c; uint32_t seq = 1;
    TEST_ASSERT_NULL(c.start("busy", 5, 2, 0));
    drain(c, seq);
    auto a = window(1), b = window(2);
    c.offer_window(a.data(), 1024, 1500.0f, true, 10);                                          // index 0: taken
    c.offer_window(b.data(), 1024, 1500.0f, true, 20);                                          // index 1: decimated
    c.offer_window(b.data(), 1024, 1500.0f, true, 30);                                          // index 2: wanted, but the first window has not been sent yet
    TEST_ASSERT_EQUAL_UINT32(1, c.skipped_busy());
    auto lines = drain(c, seq);
    std::vector<uint8_t> bytes;
    std::string crc;
    for (auto& l : lines) {
        if (l.t == "capc") { const std::string d = fld(l.line, "d"); for (size_t i = 0; i < d.size(); i += 2) bytes.push_back((uint8_t)strtol(d.substr(i, 2).c_str(), nullptr, 16)); }
        if (l.t == "capw") { crc = fld(l.line, "crc"); TEST_ASSERT_EQUAL_STRING("1", fld(l.line, "sk").c_str()); }       // the drop is reported to the host
    }
    char want[16]; snprintf(want, sizeof(want), "%08lx", (unsigned long)crc32_ref(bytes));
    TEST_ASSERT_EQUAL_STRING(want, crc.c_str());
}

static void test_cancel_discards_the_window_in_flight_and_ends_with_a_cancelled_status() {
    EdgeCapture c; uint32_t seq = 1;
    TEST_ASSERT_NULL(c.start("cxl", 5, 2, 0));
    drain(c, seq);
    auto w = window(3);
    c.offer_window(w.data(), 1024, 1500.0f, true, 10);
    char b[320];
    for (int i = 0; i < 10; i++) TEST_ASSERT_TRUE(c.next_line(b, sizeof(b), seq++, 1) > 0);       // part of the window is out
    c.cancel(50);
    auto rest = drain(c, seq);
    TEST_ASSERT_EQUAL_UINT32(1, (uint32_t)rest.size());
    TEST_ASSERT_EQUAL_STRING("cancelled", fld(rest[0].line, "st").c_str());
    TEST_ASSERT_EQUAL_STRING("OPERATOR_CANCEL", fld(rest[0].line, "why").c_str());
    TEST_ASSERT_FALSE(c.active());
    c.cancel(60);                                                                                 // cancelling nothing is harmless
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)drain(c, seq).size());
}

static void test_an_abort_reports_its_reason_and_the_capture_hard_expires() {
    EdgeCapture c; uint32_t seq = 1;
    TEST_ASSERT_NULL(c.start("abt", 5, 2, 0));
    drain(c, seq);
    c.abort("SESSION_LOST", 5);
    auto r = drain(c, seq);
    TEST_ASSERT_EQUAL_UINT32(1, (uint32_t)r.size());
    TEST_ASSERT_EQUAL_STRING("aborted", fld(r[0].line, "st").c_str());
    TEST_ASSERT_EQUAL_STRING("SESSION_LOST", fld(r[0].line, "why").c_str());
    TEST_ASSERT_NULL(c.start("exp", 5, 2, 1000));
    drain(c, seq);
    auto w = window(1);
    c.offer_window(w.data(), 1024, 1500.0f, true, 1000 + kCapMaxDurationMs + 1);                  // past the ceiling: it ends itself
    auto e = drain(c, seq);
    TEST_ASSERT_EQUAL_UINT32(1, (uint32_t)e.size());
    TEST_ASSERT_EQUAL_STRING("done", fld(e[0].line, "st").c_str());
    TEST_ASSERT_EQUAL_STRING("EXPIRED", fld(e[0].line, "why").c_str());
    TEST_ASSERT_FALSE(c.active());
}

static void test_a_wrong_length_window_is_never_stored() {
    EdgeCapture c; uint32_t seq = 1;
    TEST_ASSERT_NULL(c.start("len", 5, 2, 0));
    drain(c, seq);
    auto w = window(1);
    c.offer_window(w.data(), 512, 1500.0f, true, 10);
    c.offer_window(nullptr, 1024, 1500.0f, true, 20);
    TEST_ASSERT_EQUAL_UINT32(0, (uint32_t)drain(c, seq).size());
}

// ----------------------------------------------------------------------------------------------------------------------------- device frames
static uint32_t g_rng = 5;
static uint32_t rnd() { g_rng = g_rng * 1103515245u + 12345u; return g_rng; }
static std::string drain_dev(Device& d) { char b[320]; std::string o; while (d.pop_line(b, sizeof(b))) o += std::string(b) + "\n"; return o; }
static std::string field(const std::string& l, const char* name, size_t len) { std::string k = std::string("\"") + name + "\":\""; size_t p = l.find(k); return p == std::string::npos ? "" : l.substr(p + k.size(), len); }
static std::string hmachex(const uint8_t* key, const std::string& msg, size_t bytes) { uint8_t d[32]; char h[65]; hmac_sha256(key, 32, msg.data(), msg.size(), d); to_hex(d, bytes, h); return h; }

static EdgeCapture* g_cap = nullptr;
static const char* h_start(const char* cid, uint32_t w, uint32_t e, uint32_t now, void*) { return g_cap->start(cid, w, e, now); }
static void h_stop(bool op, const char* why, uint32_t now, void*) { if (op) g_cap->cancel(now); else g_cap->abort(why, now); }
static size_t h_next(char* b, size_t cap, uint32_t seq, uint32_t ts, void*) { return g_cap->next_line(b, cap, seq, ts); }

struct Rig {
    Device dev; uint8_t key[32]; uint8_t sk[32]; std::string sid; uint32_t now, seq;
    static DeviceConfig cfg(uint8_t* key, bool supported) {
        DeviceConfig c = {};
        c.fw_version = "3.2.0"; c.wiring_id = "W"; c.mode = "HW"; c.control_enabled = true; c.kp = 0.01f; c.ki = 0.03f;
        c.transport_secured = true; c.relaxed_interlocks = false;
        c.device_id = "RIG-1"; c.auth_enabled = true; c.rand32 = rnd; c.audio_supported = true;
        c.capture_supported = supported; c.cap_start = h_start; c.cap_stop = h_stop; c.cap_next_line = h_next;
        for (int i = 0; i < 32; i++) key[i] = c.auth_key[i] = (uint8_t)(i * 3 + 2);
        return c;
    }
    Rig(uint8_t* k, bool supported = true) : dev(default_limits(), cfg(k, supported)), now(1000), seq(0) { memcpy(key, k, 32); dev.set_watchdog_active(true); }
    bool login() {
        const std::string cn = "00112233445566778899aabbccddeeff";
        dev.on_line(("{\"t\":\"hello\",\"cn\":\"" + cn + "\"}").c_str(), now);
        std::string ch = drain_dev(dev); std::string dn = field(ch, "dn", 32);
        if (dn.size() != 32) return false;
        dev.on_line(("{\"t\":\"auth\",\"proof\":\"" + hmachex(key, "cli|" + dn + "|" + cn + "|RIG-1|60000", 32) + "\",\"ttl\":60000}").c_str(), now + 5);
        std::string ok = drain_dev(dev); sid = field(ok, "sid", 16);
        if (sid.size() != 16) return false;
        std::string skm = "sk|" + cn + "|" + dn; hmac_sha256(key, 32, skm.data(), skm.size(), sk);
        return true;
    }
    std::string mac(const std::string& canon, bool good) { std::string m = hmachex(sk, canon, 16); if (!good) m[0] = (m[0] == 'a') ? 'b' : 'a'; return m; }
    std::string cap_start(const char* cid = "exp1", uint32_t n = 3, uint32_t ev = 2, bool good_mac = true, uint32_t use_seq = 0) {
        const uint32_t s = use_seq ? use_seq : ++seq, id = 900 + s;
        char canon[200], line[320];
        snprintf(canon, sizeof(canon), "capstart|%lu|%lu|%s|%lu|%lu|%s", (unsigned long)id, (unsigned long)s, sid.c_str(), (unsigned long)n, (unsigned long)ev, cid);
        snprintf(line, sizeof(line), "{\"t\":\"cap_start\",\"id\":%lu,\"seq\":%lu,\"sid\":\"%s\",\"cid\":\"%s\",\"n\":%lu,\"ev\":%lu,\"m\":\"%s\"}",
                 (unsigned long)id, (unsigned long)s, sid.c_str(), cid, (unsigned long)n, (unsigned long)ev, mac(canon, good_mac).c_str());
        dev.on_line(line, now); return drain_dev(dev);
    }
    std::string cap_stop(bool good_mac = true) {
        const uint32_t s = ++seq, id = 950 + s;
        char canon[200], line[300];
        snprintf(canon, sizeof(canon), "capstop|%lu|%lu|%s", (unsigned long)id, (unsigned long)s, sid.c_str());
        snprintf(line, sizeof(line), "{\"t\":\"cap_stop\",\"id\":%lu,\"seq\":%lu,\"sid\":\"%s\",\"m\":\"%s\"}", (unsigned long)id, (unsigned long)s, sid.c_str(), mac(canon, good_mac).c_str());
        dev.on_line(line, now); return drain_dev(dev);
    }
};
static bool rejected(const std::string& out, const char* why) { return out.find("\"status\":\"REJECTED\"") != std::string::npos && out.find(std::string("\"reason\":\"") + why + "\"") != std::string::npos; }
static bool accepted(const std::string& out) { return out.find("\"status\":\"ACCEPTED\"") != std::string::npos; }
static HalIn base_in(uint32_t t) {
    HalIn in = {};
    in.now_ms = t; in.rpm = 1500; in.rpm_valid = true; in.current_valid = in.voltage_valid = true; in.voltage_v = 12; in.current_a = 0.5f; in.pulse_recent = true;
    return in;
}
static int count(const std::string& s, const char* needle) { int n = 0; for (size_t p = s.find(needle); p != std::string::npos; p = s.find(needle, p + 1)) n++; return n; }

static void test_capture_frames_are_refused_without_platform_support_and_without_an_authenticated_session() {
    EdgeCapture cap; g_cap = &cap; uint8_t k[32];
    { Rig r(k, false); TEST_ASSERT_TRUE(r.login()); TEST_ASSERT_TRUE(rejected(r.cap_start(), "CAPTURE_UNSUPPORTED")); TEST_ASSERT_FALSE(cap.active()); }
    Rig r(k);
    r.sid = "0000000000000000"; memset(r.sk, 1, 32);
    TEST_ASSERT_TRUE(rejected(r.cap_start(), "WRONG_SESSION"));                        // no login yet
    TEST_ASSERT_TRUE(r.login());
    TEST_ASSERT_TRUE(rejected(r.cap_start("exp1", 3, 2, false), "BAD_MAC"));
    TEST_ASSERT_FALSE(cap.active());
    TEST_ASSERT_TRUE(rejected(r.cap_start("exp1", 3, 1), "BAD_CAP_PARAMS"));           // validated by the engine, after authentication
    TEST_ASSERT_TRUE(accepted(r.cap_start("exp1", 3, 2)));
    TEST_ASSERT_TRUE(cap.active());
    TEST_ASSERT_TRUE(rejected(r.cap_start("exp1", 3, 2, true, r.seq), "REPLAY"));      // the same sequence number again: checked after the MAC, so only a real sender can hit it
    TEST_ASSERT_TRUE(rejected(r.cap_start("exp2", 3, 2), "CAPTURE_BUSY"));
    TEST_ASSERT_TRUE(rejected(r.cap_stop(false), "BAD_MAC"));
    TEST_ASSERT_TRUE(cap.active());                                                     // a forged cancel changes nothing
    TEST_ASSERT_TRUE(accepted(r.cap_stop()));
    for (int i = 0; i < 3; i++) { r.dev.step(base_in(1100 + i * 10)); }
    const std::string out = drain_dev(r.dev);
    TEST_ASSERT_TRUE(out.find("\"st\":\"cancelled\"") != std::string::npos);
}

static void test_capture_lines_are_throttled_and_never_crowd_out_the_acknowledgement_queue() {
    EdgeCapture cap; g_cap = &cap; uint8_t k[32]; Rig r(k); TEST_ASSERT_TRUE(r.login());
    TEST_ASSERT_TRUE(accepted(r.cap_start("thr", 20, 2)));
    auto w = window(5);
    for (int i = 0; i < 6; i++) cap.offer_window(w.data(), 1024, 1500.0f, true, 100 + i);
    // one step emits at most one capture line even when many are available
    r.dev.step(base_in(1100));
    std::string one = drain_dev(r.dev);
    TEST_ASSERT_TRUE(count(one, "\"t\":\"capc\"") + count(one, "\"t\":\"caps\"") + count(one, "\"t\":\"capw\"") <= 1);
    // never drain the queue: capture lines stop once it is a third full, leaving room for acknowledgements
    for (int i = 0; i < 400; i++) { for (int j = 0; j < 6; j++) cap.offer_window(w.data(), 1024, 1500.0f, true, 200 + i); r.dev.step(base_in(1200 + i * 10)); }
    char b[320]; int cap_lines = 0, total = 0;
    while (r.dev.pop_line(b, sizeof(b))) { total++; std::string l(b); if (l.find("\"t\":\"cap") != std::string::npos) cap_lines++; }
    TEST_ASSERT_TRUE(cap_lines <= 9);                                                  // bounded by the headroom rule, however long the host stalls
    TEST_ASSERT_TRUE(total <= 24);
    r.dev.step(base_in(9000));
    TEST_ASSERT_TRUE(accepted(r.cap_stop()));                                          // an acknowledgement still gets through
}

static void test_losing_the_session_aborts_the_capture_and_never_leaves_it_running() {
    EdgeCapture cap; g_cap = &cap; uint8_t k[32]; Rig r(k); TEST_ASSERT_TRUE(r.login());
    TEST_ASSERT_TRUE(accepted(r.cap_start("loss", 20, 2)));
    r.dev.step(base_in(1100)); drain_dev(r.dev);
    r.dev.set_secure_session(false);
    r.dev.step(base_in(1200));
    const std::string out = drain_dev(r.dev);
    TEST_ASSERT_TRUE(out.find("\"st\":\"aborted\"") != std::string::npos);
    TEST_ASSERT_TRUE(out.find("\"why\":\"SESSION_LOST\"") != std::string::npos);
    TEST_ASSERT_FALSE(cap.active());
}

static void test_a_running_capture_never_changes_what_the_motor_is_told_to_do() {
    EdgeCapture capA, capB;
    uint8_t ka[32], kb[32];
    g_cap = &capA; Rig a(ka); TEST_ASSERT_TRUE(a.login());
    TEST_ASSERT_TRUE(accepted(a.cap_start("mot", 100, 2)));
    EdgeCapture* caps[2] = {&capA, &capB};
    (void)caps;
    auto w = window(7);
    // device b has capture supported but never started; the same inputs must give identical actuator output and safety state
    Rig b(kb, false); TEST_ASSERT_TRUE(b.login());
    for (uint32_t t = 0; t < 600; t += 10) {
        g_cap = &capA; capA.offer_window(w.data(), 1024, 1500.0f, true, 1000 + t);
        HalIn ia = base_in(2000 + t), ib = base_in(2000 + t);
        const HalOut oa = a.dev.step(ia), ob = b.dev.step(ib);
        TEST_ASSERT_EQUAL(oa.driver_enable, ob.driver_enable);
        TEST_ASSERT_EQUAL_FLOAT(oa.duty_pct, ob.duty_pct);
        TEST_ASSERT_EQUAL(oa.relay_on, ob.relay_on);
        TEST_ASSERT_TRUE(a.dev.safety().state() == b.dev.safety().state());
        drain_dev(a.dev); drain_dev(b.dev);
    }
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_a_capture_is_off_by_default_and_ignores_everything);
    RUN_TEST(test_start_parameters_are_bounded_and_a_second_capture_is_refused);
    RUN_TEST(test_a_full_capture_round_trips_every_sample_with_a_valid_crc_and_metadata);
    RUN_TEST(test_decimation_takes_one_window_in_n_and_never_more_than_requested);
    RUN_TEST(test_a_busy_buffer_drops_the_new_window_counts_it_and_keeps_the_old_one_intact);
    RUN_TEST(test_cancel_discards_the_window_in_flight_and_ends_with_a_cancelled_status);
    RUN_TEST(test_an_abort_reports_its_reason_and_the_capture_hard_expires);
    RUN_TEST(test_a_wrong_length_window_is_never_stored);
    RUN_TEST(test_capture_frames_are_refused_without_platform_support_and_without_an_authenticated_session);
    RUN_TEST(test_capture_lines_are_throttled_and_never_crowd_out_the_acknowledgement_queue);
    RUN_TEST(test_losing_the_session_aborts_the_capture_and_never_leaves_it_running);
    RUN_TEST(test_a_running_capture_never_changes_what_the_motor_is_told_to_do);
    return UNITY_END();
}
