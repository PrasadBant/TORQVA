// Gateway rediscovery decisions (lib/torqva_core/communication/gateway_discovery.h): what is asked, what is accepted, when the new address may be persisted.
#include <unity.h>
#include <string.h>
#include "communication/gateway_discovery.h"

using namespace torqva::gwd;

void setUp() {}
void tearDown() {}

static uint32_t ip(const char* s) { uint32_t v = 0; TEST_ASSERT_TRUE(parse_ipv4(s, &v)); return v; }

static void test_ipv4_parsing_is_strict() {
    uint32_t v = 0;
    TEST_ASSERT_TRUE(parse_ipv4("10.71.51.194", &v));
    TEST_ASSERT_EQUAL_UINT32(0x0A4733C2u, v);
    const char* bad[] = {"", "10.71.51", "10.71.51.194.1", "10.71.51.256", "10.71.51.x", "10.71.51.194 ", " 10.71.51.194", "10..51.194", "0x0A.1.1.1", "1111.1.1.1", "torqva-gw.local", "::1"};
    for (const char* b : bad) TEST_ASSERT_FALSE_MESSAGE(parse_ipv4(b, &v), b);
    TEST_ASSERT_FALSE(parse_ipv4(nullptr, &v));
}

static void test_the_host_is_replaced_and_nothing_else() {
    char out[64], host[32];
    TEST_ASSERT_TRUE(swap_host("https://10.71.51.194:8443", "10.71.51.77", out, sizeof(out)));
    TEST_ASSERT_EQUAL_STRING("https://10.71.51.77:8443", out);
    TEST_ASSERT_TRUE(swap_host("https://10.71.51.194:8443/api", "192.168.4.2", out, sizeof(out)));
    TEST_ASSERT_EQUAL_STRING("https://192.168.4.2:8443/api", out);
    TEST_ASSERT_TRUE(swap_host("https://10.71.51.194", "10.71.51.77", out, sizeof(out)));
    TEST_ASSERT_EQUAL_STRING("https://10.71.51.77", out);
    TEST_ASSERT_TRUE(base_host("https://10.71.51.194:8443", host, sizeof(host)));
    TEST_ASSERT_EQUAL_STRING("10.71.51.194", host);
    // never plain HTTP, never a name from the network, never an overflow
    TEST_ASSERT_FALSE(swap_host("http://10.71.51.194:8443", "10.71.51.77", out, sizeof(out)));
    TEST_ASSERT_FALSE(swap_host("https://10.71.51.194:8443", "evil.example", out, sizeof(out)));
    TEST_ASSERT_FALSE(swap_host("https://10.71.51.194:8443", "10.71.51.77", out, 10));
    TEST_ASSERT_FALSE(swap_host("https://:8443", "10.71.51.77", out, sizeof(out)));
    TEST_ASSERT_FALSE(base_host("ftp://x", host, sizeof(host)));
}

static void test_a_candidate_must_be_a_unicast_peer_on_the_stations_own_subnet() {
    const uint32_t local = ip("10.71.51.41"), mask = ip("255.255.255.0");
    TEST_ASSERT_TRUE(candidate_ok(local, mask, ip("10.71.51.77"), "10.71.51.194"));
    TEST_ASSERT_FALSE(candidate_ok(local, mask, ip("10.71.52.77"), "10.71.51.194"));      // another network
    TEST_ASSERT_FALSE(candidate_ok(local, mask, ip("8.8.8.8"), "10.71.51.194"));          // the internet is never a gateway
    TEST_ASSERT_FALSE(candidate_ok(local, mask, local, "10.71.51.194"));                  // this board
    TEST_ASSERT_FALSE(candidate_ok(local, mask, ip("10.71.51.0"), "10.71.51.194"));       // network address
    TEST_ASSERT_FALSE(candidate_ok(local, mask, ip("10.71.51.255"), "10.71.51.194"));     // broadcast
    TEST_ASSERT_FALSE(candidate_ok(local, mask, ip("10.71.51.194"), "10.71.51.194"));     // already the one being tried
    TEST_ASSERT_FALSE(candidate_ok(local, 0, ip("10.71.51.77"), "10.71.51.194"));         // no subnet information
    TEST_ASSERT_FALSE(candidate_ok(local, ip("255.255.255.255"), ip("10.71.51.77"), "10.71.51.194"));
    TEST_ASSERT_FALSE(candidate_ok(ip("224.0.0.9"), ip("240.0.0.0"), ip("224.0.0.251"), ""));   // multicast
    TEST_ASSERT_TRUE(candidate_ok(ip("172.16.1.5"), ip("255.255.0.0"), ip("172.16.9.9"), ""));  // not only /24
}

static void test_a_missing_hotspot_is_not_a_gateway_problem() {
    Tracker t;
    for (int i = 0; i < 50; i++) t.on_attempt_failed(false);                // Wi-Fi was not associated: the saved gateway is not at fault
    TEST_ASSERT_EQUAL_UINT8(0, t.failures());
    TEST_ASSERT_FALSE(t.should_query(1000000));
}

static void test_the_query_waits_for_repeated_failures_then_runs_at_most_once_a_minute() {
    Tracker t;
    t.on_attempt_failed(true); t.on_attempt_failed(true);
    TEST_ASSERT_FALSE(t.should_query(100000));
    t.on_attempt_failed(true);
    TEST_ASSERT_TRUE(t.should_query(100000));
    t.queried(100000);
    TEST_ASSERT_FALSE(t.should_query(100000 + 59999));
    TEST_ASSERT_TRUE(t.should_query(100000 + 60000));
    t.on_link_up();                                                          // a working link ends the search
    TEST_ASSERT_FALSE(t.should_query(100000 + 600000));
}

static void test_the_query_time_survives_the_32_bit_millis_wrap() {
    Tracker t;
    for (int i = 0; i < 3; i++) t.on_attempt_failed(true);
    t.queried(0xFFFFFF00u);
    TEST_ASSERT_FALSE(t.should_query(0xFFFFFF00u + 1000u));
    TEST_ASSERT_TRUE(t.should_query(0xFFFFFF00u + 60000u));                  // wraps past zero
}

static void test_the_address_is_persisted_only_after_an_authenticated_stable_link() {
    TEST_ASSERT_FALSE(Tracker::commit_due(true, false, 60000));              // TLS up, not authenticated: never
    TEST_ASSERT_FALSE(Tracker::commit_due(true, true, kStableMs - 1));
    TEST_ASSERT_TRUE(Tracker::commit_due(true, true, kStableMs));
    TEST_ASSERT_FALSE(Tracker::commit_due(false, true, 60000));              // not a discovered candidate: nothing to persist
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_ipv4_parsing_is_strict);
    RUN_TEST(test_the_host_is_replaced_and_nothing_else);
    RUN_TEST(test_a_candidate_must_be_a_unicast_peer_on_the_stations_own_subnet);
    RUN_TEST(test_a_missing_hotspot_is_not_a_gateway_problem);
    RUN_TEST(test_the_query_waits_for_repeated_failures_then_runs_at_most_once_a_minute);
    RUN_TEST(test_the_query_time_survives_the_32_bit_millis_wrap);
    RUN_TEST(test_the_address_is_persisted_only_after_an_authenticated_stable_link);
    return UNITY_END();
}
