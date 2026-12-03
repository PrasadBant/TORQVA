#include "sensors/rfid_auth.h"
#include "shared/sha256.h"
#include <stdio.h>
#include <string.h>

namespace torqva {

RfidController::RfidController(uint32_t cooldown_ms)
    : cooldown_ms_(cooldown_ms ? cooldown_ms : kDefaultCooldownMs),
      last_tap_ms_(0),
      have_tap_(false),
      health_(RFID_UNKNOWN),
      was_ok_before_(false),
      recoveries_(0),
      last_seen_ms_(0),
      tap_count_(0),
      allow_n_(0) {
    memset(allow_, 0, sizeof(allow_));
}

bool RfidController::update_reader_probe(bool detected, uint32_t now_ms) {
    const RfidReaderHealth prev = health_;
    if (!detected) { armed_ = false; present_ = false; }    // a reader that dropped out must see an empty field again before any card counts
    if (detected) {
        if (prev == RFID_FAULT && was_ok_before_) recoveries_++;
        health_ = RFID_OK;
        was_ok_before_ = true;
        last_seen_ms_ = now_ms;
    } else {
        health_ = RFID_FAULT;
    }
    return health_ != prev;
}

bool RfidController::poll_presence(bool present, const uint8_t* uid, size_t uid_len, uint32_t now_ms) {
    if (present && uid && uid_len > 0) {
        const bool edge = !present_ && armed_;
        if (!present_) {
            pres_len_ = uid_len > sizeof(pres_uid_) ? sizeof(pres_uid_) : uid_len;
            memcpy(pres_uid_, uid, pres_len_);
        }
        present_ = true;
        last_present_ms_ = now_ms;
        return edge;
    }
    if (present_ && (uint32_t)(now_ms - last_present_ms_) >= kReleaseMs) {
        present_ = false;
        absent_since_ms_ = now_ms;
        armed_ = true;                                         // the field was empty long enough: the next card is a new presentation
    } else if (!present_ && !armed_) {
        if (absent_since_ms_ == 0) absent_since_ms_ = now_ms ? now_ms : 1u;
        if ((uint32_t)(now_ms - absent_since_ms_) >= kReleaseMs) armed_ = true;
    }
    return false;
}

bool RfidController::authorize_tag_hash(const char* hash16) {
    if (!hash16 || strlen(hash16) != 16) return false;
    char norm[17];
    for (size_t i = 0; i < 16; i++) {
        char c = hash16[i];
        if (c >= 'A' && c <= 'F') c = (char)(c - 'A' + 'a');
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
        norm[i] = c;
    }
    norm[16] = 0;
    if (is_authorized(norm)) return true;
    if (allow_n_ >= kMaxAllow) return false;
    memcpy(allow_[allow_n_], norm, 17);
    allow_n_++;
    return true;
}

bool RfidController::begin_enrollment(uint32_t window_ms, uint32_t now_ms) {
    if (window_ms < 3000u || window_ms > 60000u || health_ != RFID_OK) return false;
    enrolling_ = true;
    enroll_until_ms_ = now_ms + window_ms;
    return true;
}

bool RfidController::remove_slot(size_t slot1) {
    if (slot1 < 1 || slot1 > allow_n_) return false;
    for (size_t i = slot1 - 1; i + 1 < allow_n_; i++) memcpy(allow_[i], allow_[i + 1], 17);
    allow_n_--;
    memset(allow_[allow_n_], 0, 17);
    keys_dirty_ = true;
    return true;
}

void RfidController::clear_allowlist() {
    allow_n_ = 0;
    memset(allow_, 0, sizeof(allow_));
}

bool RfidController::is_authorized(const char* hash16) const {
    for (size_t i = 0; i < allow_n_; i++) {
        if (strcmp(allow_[i], hash16) == 0) return true;
    }
    return false;
}

void RfidController::hash_uid_bytes(const uint8_t* uid, size_t len, char out_hash17[17]) {
    char msg[64];
    size_t pos = (size_t)snprintf(msg, sizeof(msg), "torqva-rfid-uid|");
    for (size_t i = 0; i < len && i < 16 && pos + 2 < sizeof(msg); i++) {
        pos += (size_t)snprintf(msg + pos, sizeof(msg) - pos, "%02x", (unsigned)uid[i]);
    }
    uint8_t digest[32];
    sha256((const uint8_t*)msg, pos, digest);
    for (int i = 0; i < 8; i++) {
        snprintf(out_hash17 + i * 2, 3, "%02x", (unsigned)digest[i]);
    }
    out_hash17[16] = 0;
}

RfidEvent RfidController::on_card_tap(const uint8_t* uid, size_t uid_len, bool motor_running, bool safety_latched, bool ota_active, uint32_t now_ms) {
    RfidEvent ev;
    memset(&ev, 0, sizeof(ev));
    ev.reader_health = health_;
    ev.ts_ms = now_ms;
    ev.action_name = "NONE";
    ev.reason = "OK";
    if (!uid || uid_len == 0) return ev;

    hash_uid_bytes(uid, uid_len, ev.tag_hash);

    // STOP is safety-positive: a running motor must always stop on a card tap, even during an open enrolment window or within the start cooldown.
    if (motor_running) {
        if (enrolling(now_ms)) cancel_enrollment();
        have_tap_ = true;
        last_tap_ms_ = now_ms;
        tap_count_++;
        ev.emitted = true;
        ev.decision = RFID_DEC_STOP_REQUESTED;
        ev.request_stop = true;
        ev.action_name = "STOP";
        ev.reason = "LOCAL_RFID_STOP";
        return ev;
    }

    // Enrolment: only inside an armed window while stopped, the first presentation registers the card and closes the window. Never actuates the motor.
    if (enrolling(now_ms)) {
        enrolling_ = false;
        enroll_until_ms_ = 0;
        have_tap_ = true; last_tap_ms_ = now_ms;
        tap_count_++;
        ev.emitted = true;
        ev.action_name = "ENROLL";
        if (is_authorized(ev.tag_hash)) { ev.decision = RFID_DEC_ENROLL_DUPLICATE; ev.reason = "ALREADY_ENROLLED"; return ev; }
        if (allow_n_ >= kMaxAllow) { ev.decision = RFID_DEC_ENROLL_FULL; ev.reason = "KEY_LIST_FULL"; return ev; }
        memcpy(allow_[allow_n_], ev.tag_hash, 17);
        allow_n_++;
        keys_dirty_ = true;
        ev.decision = RFID_DEC_ENROLLED; ev.reason = "KEY_ENROLLED";
        return ev;
    }
    if (have_tap_ && (uint32_t)(now_ms - last_tap_ms_) < cooldown_ms_) {
        ev.emitted = false;
        ev.decision = RFID_DEC_COOLDOWN_IGNORED;
        ev.reason = "COOLDOWN_ACTIVE";
        return ev;
    }
    have_tap_ = true;
    last_tap_ms_ = now_ms;
    tap_count_++;
    ev.emitted = true;

    // Never auto-start or override an active safety latch or OTA update.
    if (safety_latched) {
        ev.decision = RFID_DEC_DENIED_SAFETY_LATCH;
        ev.action_name = "DENIED";
        ev.reason = "PROTECTIVE_TRIP_LATCHED";
        return ev;
    }
    if (ota_active) {
        ev.decision = RFID_DEC_DENIED_OTA;
        ev.action_name = "DENIED";
        ev.reason = "OTA_IN_PROGRESS";
        return ev;
    }
    // Migration: before the second cascade level was read, a 7-byte tag was identified by its first level only (0x88 + the first three UID bytes). A tag provisioned
    // under that older hash is still accepted; the event always reports the full-UID hash.
    bool authorized = is_authorized(ev.tag_hash);
    if (!authorized && uid_len == 7) {
        const uint8_t first_level[4] = {0x88, uid[0], uid[1], uid[2]};
        char legacy[17];
        hash_uid_bytes(first_level, 4, legacy);
        authorized = is_authorized(legacy);
    }
    if (!authorized) {
        ev.decision = RFID_DEC_DENIED_UNPROVISIONED;
        ev.action_name = "DENIED";
        ev.reason = "TAG_NOT_AUTHORIZED_FOR_START";
        return ev;
    }

    ev.decision = RFID_DEC_START_AUTHORIZED;
    ev.request_start = true;
    ev.target_rpm = RFID_DEFAULT_TARGET_RPM;
    ev.action_name = "START";
    ev.reason = "LOCAL_RFID_START";
    return ev;
}

}  // namespace torqva
