// Gateway rediscovery: the decisions only (no radio, no NVS), so they are tested on the host.
//
// The board dials the HTTPS gateway named by the base URL in its own NVS. When the laptop's address changes (a new DHCP lease on the hotspot) that address stops
// answering although Wi-Fi is fine. After a few failed link attempts WHILE ASSOCIATED, the platform layer asks mDNS for the gateway's name (kHostName) and offers the
// answer here. The answer is only a HINT: it is tried as an ordinary link (TLS verified against the provisioned CA, the certificate must name that address, and the
// backend's device authentication must succeed), and it replaces the host in NVS only after that authenticated session has been up for kStableMs. Nothing about
// authentication, the CA, the scheme or the port changes. No motor command, interlock or protection is involved.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {
namespace gwd {

constexpr const char* kHostName = "torqva-gw";          // resolved as torqva-gw.local
constexpr uint8_t kFailuresBeforeQuery = 3;             // consecutive link attempts that failed although Wi-Fi was associated
constexpr uint32_t kQueryEveryMs = 60000;               // at most one mDNS query per minute
constexpr uint32_t kStableMs = 10000;                   // a candidate link must stay authenticated this long before NVS is rewritten

// "a.b.c.d" -> host-order integer. False for anything else (no names, no leading/trailing junk, octets <= 255).
bool parse_ipv4(const char* s, uint32_t* out);

// base is https://<host>[:port][/...]. Writes the host (without port) to host_out. False when the scheme is not https or the host is empty or too long.
bool base_host(const char* base, char* host_out, size_t cap);

// The same base with only the host replaced (scheme, port and path kept). False when it does not fit or the base is not https.
bool swap_host(const char* base, const char* new_ip, char* out, size_t cap);

// Accept a candidate address only when it is a unicast address on THIS station's own subnet, is not this board, and differs from the host being tried.
bool candidate_ok(uint32_t local_ip, uint32_t netmask, uint32_t candidate, const char* current_host);

class Tracker {
public:
    // A link attempt ended without a link. `associated` = Wi-Fi was up (a missing hotspot is not a gateway problem and is never counted).
    void on_attempt_failed(bool associated);
    void on_link_up() { failures_ = 0; }
    // True when the platform layer should ask mDNS now.
    bool should_query(uint32_t now_ms) const;
    void queried(uint32_t now_ms) { last_query_ms_ = now_ms; asked_ = true; }
    uint8_t failures() const { return failures_; }
    // The candidate link is authenticated and has been stable long enough to persist.
    static bool commit_due(bool candidate_active, bool authenticated, uint32_t up_ms) { return candidate_active && authenticated && up_ms >= kStableMs; }
private:
    uint8_t failures_ = 0;
    uint32_t last_query_ms_ = 0;
    bool asked_ = false;
};

}  // namespace gwd
}  // namespace torqva
