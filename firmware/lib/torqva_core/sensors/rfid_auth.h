// Host-testable RC522 RFID state, health tracking, UID pseudonymization, and authorization policy.
// Never bypasses EMERGENCY_STOP latches or OTA motion blocks; routes authorized requests to Device.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {

// Default target speed (RPM) requested when an authorized RFID key tap starts the motor via DriveController::set_speed().
constexpr float RFID_DEFAULT_TARGET_RPM = 1500.0f;

enum RfidReaderHealth : uint8_t {
    RFID_UNKNOWN = 0,
    RFID_OK = 1,
    RFID_FAULT = 2
};

enum RfidDecision : uint8_t {
    RFID_DEC_NONE = 0,
    RFID_DEC_COOLDOWN_IGNORED = 1,
    RFID_DEC_STOP_REQUESTED = 2,
    RFID_DEC_START_AUTHORIZED = 3,
    RFID_DEC_DENIED_UNPROVISIONED = 4,
    RFID_DEC_DENIED_SAFETY_LATCH = 5,
    RFID_DEC_DENIED_OTA = 6,
    RFID_DEC_ENROLLED = 7,
    RFID_DEC_ENROLL_DUPLICATE = 8,
    RFID_DEC_ENROLL_FULL = 9
};

struct RfidEvent {
    bool emitted;
    RfidReaderHealth reader_health;
    RfidDecision decision;
    uint32_t ts_ms;
    bool request_stop;
    bool request_start;
    float target_rpm;         // target speed (RPM) requested on START (RFID_DEFAULT_TARGET_RPM), 0 otherwise
    char tag_hash[17];        // 16 lowercase hex chars of SHA-256("torqva-rfid-uid|" + UID), never raw UID
    const char* action_name;  // "NONE", "STOP", "START", "DENIED"
    const char* reason;
};

class RfidController {
public:
    static const size_t kMaxAllow = 8;
    static const uint32_t kDefaultCooldownMs = 2000u;

    explicit RfidController(uint32_t cooldown_ms = kDefaultCooldownMs);

    // Update reader presence probe; returns true when health state changes (e.g., detected, lost, recovered).
    bool update_reader_probe(bool detected, uint32_t now_ms);

    // ---- enrolment: an authenticated command opens a short window; the FIRST distinct card presented inside it is registered, then the window closes.
    // An enrolment tap never starts or stops the motor. Nothing is registered outside a window.
    bool begin_enrollment(uint32_t window_ms, uint32_t now_ms);
    void cancel_enrollment() { enroll_until_ms_ = 0; enrolling_ = false; }
    bool enrolling(uint32_t now_ms) const { return enrolling_ && (int32_t)(enroll_until_ms_ - now_ms) > 0; }
    uint32_t enroll_left_ms(uint32_t now_ms) const { return enrolling(now_ms) ? (uint32_t)(enroll_until_ms_ - now_ms) : 0u; }
    bool remove_slot(size_t slot1);                 // 1-based; false if empty
    void remove_all() { clear_allowlist(); keys_dirty_ = true; }
    const char* key_at(size_t i) const { return i < allow_n_ ? allow_[i] : ""; }
    bool take_keys_dirty() { const bool d = keys_dirty_; keys_dirty_ = false; return d; }       // the list changed and must be persisted
    // Provision a SHA-256 tag_hash (16 hex chars) allowed to request local START. STOP is safety-positive and allowed when driving.
    bool authorize_tag_hash(const char* hash16);
    void clear_allowlist();
    size_t allowlist_count() const { return allow_n_; }

    // Pseudonymize raw UID bytes into deterministic 16-hex-char tag_hash.
    static void hash_uid_bytes(const uint8_t* uid, size_t len, char out_hash17[17]);

    // Process a card tap through cooldown, authorization, and safety/OTA latch gates.
    // Presence tracking: feed EVERY reader poll (card seen or not). Returns true exactly once per presentation: when a card appears after the reader has
    // seen no card for kReleaseMs. A card that stays on the reader, a missed poll while it is still there, and a card already lying on the reader when the
    // controller starts or the reader recovers never produce a second action; the key has to be taken away and presented again.
    bool poll_presence(bool present, const uint8_t* uid, size_t uid_len, uint32_t now_ms);
    bool card_present() const { return present_; }
    const uint8_t* presented_uid() const { return pres_uid_; }
    size_t presented_uid_len() const { return pres_len_; }
    static const uint32_t kReleaseMs = 400u;

    RfidEvent on_card_tap(const uint8_t* uid, size_t uid_len, bool motor_running, bool safety_latched, bool ota_active, uint32_t now_ms);

    RfidReaderHealth health() const { return health_; }
    uint32_t recoveries() const { return recoveries_; }
    uint32_t last_seen_ms() const { return last_seen_ms_; }
    uint32_t tap_count() const { return tap_count_; }

private:
    bool is_authorized(const char* hash16) const;

    bool enrolling_ = false;
    uint32_t enroll_until_ms_ = 0;
    bool keys_dirty_ = false;
    bool present_ = false;           // a card is on the reader (as of the last poll that saw one, until kReleaseMs without one)
    bool armed_ = false;             // the reader has seen the field empty since start-up or since it last recovered
    uint32_t last_present_ms_ = 0;
    uint32_t absent_since_ms_ = 0;
    uint8_t pres_uid_[10] = {0};
    size_t pres_len_ = 0;
    uint32_t cooldown_ms_;
    uint32_t last_tap_ms_;
    bool have_tap_;
    RfidReaderHealth health_;
    bool was_ok_before_;
    uint32_t recoveries_;
    uint32_t last_seen_ms_;
    uint32_t tap_count_;
    char allow_[kMaxAllow][17];
    size_t allow_n_;
};

}  // namespace torqva
