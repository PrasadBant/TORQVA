#include "gateway_discovery.h"

#include <string.h>

namespace torqva {
namespace gwd {

bool parse_ipv4(const char* s, uint32_t* out) {
    if (!s || !*s) return false;
    uint32_t v = 0;
    int octets = 0;
    const char* p = s;
    while (true) {
        if (*p < '0' || *p > '9') return false;
        uint32_t o = 0;
        int digits = 0;
        while (*p >= '0' && *p <= '9') {
            o = o * 10 + (uint32_t)(*p - '0');
            if (++digits > 3 || o > 255) return false;
            p++;
        }
        v = (v << 8) | o;
        octets++;
        if (*p == '.') { p++; continue; }
        break;
    }
    if (*p != 0 || octets != 4) return false;
    if (out) *out = v;
    return true;
}

namespace {
const char kScheme[] = "https://";
// [start, end) of the host inside base, end at ':' '/' or the end of the string.
bool host_span(const char* base, size_t* start, size_t* end) {
    if (!base || strncmp(base, kScheme, sizeof(kScheme) - 1) != 0) return false;
    const size_t s = sizeof(kScheme) - 1;
    size_t e = s;
    while (base[e] && base[e] != ':' && base[e] != '/') e++;
    if (e == s) return false;
    *start = s; *end = e;
    return true;
}
}  // namespace

bool base_host(const char* base, char* host_out, size_t cap) {
    size_t s, e;
    if (!host_span(base, &s, &e) || !host_out || e - s + 1 > cap) return false;
    memcpy(host_out, base + s, e - s);
    host_out[e - s] = 0;
    return true;
}

bool swap_host(const char* base, const char* new_ip, char* out, size_t cap) {
    size_t s, e;
    uint32_t ip;
    if (!host_span(base, &s, &e) || !parse_ipv4(new_ip, &ip) || !out) return false;
    const size_t head = s, ipn = strlen(new_ip), tail = strlen(base + e);
    if (head + ipn + tail + 1 > cap) return false;
    memcpy(out, base, head);
    memcpy(out + head, new_ip, ipn);
    memcpy(out + head + ipn, base + e, tail + 1);
    return true;
}

bool candidate_ok(uint32_t local_ip, uint32_t netmask, uint32_t candidate, const char* current_host) {
    if (netmask == 0 || netmask == 0xFFFFFFFFu) return false;               // no usable subnet information
    if (((local_ip ^ candidate) & netmask) != 0) return false;               // not on this station's own network
    if (candidate == local_ip) return false;                                 // this board itself
    if ((candidate & ~netmask) == 0 || (candidate | netmask) == 0xFFFFFFFFu) return false;   // network or broadcast address
    const uint32_t top = candidate >> 24;
    if (top == 0 || top == 127 || top >= 224) return false;                  // unspecified, loopback, multicast, reserved
    uint32_t cur;
    if (current_host && parse_ipv4(current_host, &cur) && cur == candidate) return false;   // the address already being tried
    return true;
}

void Tracker::on_attempt_failed(bool associated) {
    if (associated && failures_ < 255) failures_++;
}

bool Tracker::should_query(uint32_t now_ms) const {
    if (failures_ < kFailuresBeforeQuery) return false;
    return !asked_ || (uint32_t)(now_ms - last_query_ms_) >= kQueryEveryMs;
}

}  // namespace gwd
}  // namespace torqva
