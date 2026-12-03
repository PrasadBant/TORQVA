#include "edge_ai/edge_capture.h"
#include <stdio.h>
#include <string.h>

namespace torqva {
namespace edge {

namespace {
uint32_t crc32_update(uint32_t crc, const uint8_t* p, size_t n) {          // zlib-compatible: init 0xFFFFFFFF, reflected 0xEDB88320, final xor by the caller
    for (size_t i = 0; i < n; i++) {
        crc ^= p[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc;
}
bool valid_cid(const char* s) {
    if (!s || !s[0]) return false;
    size_t n = 0;
    for (; s[n]; n++) {
        const char c = s[n];
        if (n >= 12 || !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'))) return false;
    }
    return true;
}
}  // namespace

EdgeCapture::EdgeCapture()
    : active_(false), pend_(P_NONE), cid_(), why_(), total_(0), every_(0), offered_(0), taken_(0), windows_sent_(0), skipped_busy_(0), t_start_(0), fs_(16000u),
      buf_full_(false), chunk_(0), crc_(0xFFFFFFFFu), win_ts_(0), win_rpm_(0.0f), win_rpm_valid_(false), buf_() {}

const char* EdgeCapture::start(const char* cid, uint32_t windows, uint32_t every, uint32_t now_ms) {
    if (active_) return "CAPTURE_BUSY";
    if (!valid_cid(cid) || windows < 1 || windows > (uint32_t)kCapMaxWindows || every < (uint32_t)kCapMinEvery || every > (uint32_t)kCapMaxEvery) return "BAD_CAP_PARAMS";
    strncpy(cid_, cid, sizeof(cid_) - 1);
    cid_[sizeof(cid_) - 1] = 0;
    why_[0] = 0;
    total_ = windows; every_ = every; offered_ = taken_ = windows_sent_ = skipped_busy_ = 0;
    t_start_ = now_ms;
    buf_full_ = false; chunk_ = 0;
    active_ = true;
    pend_ = P_STARTED;
    return nullptr;
}

void EdgeCapture::stop(const char* state, const char* why, uint32_t) {
    if (!active_ || pend_ == P_CANCELLED || pend_ == P_ABORTED) return;
    buf_full_ = false;                                     // a window in flight is discarded, never half-delivered as data
    snprintf(why_, sizeof(why_), "%s", why ? why : "");
    pend_ = (state[0] == 'c') ? P_CANCELLED : P_ABORTED;
}

void EdgeCapture::offer_window(const int32_t* words, size_t n, float rpm, bool rpm_valid, uint32_t now_ms) {
    if (!active_ || pend_ != P_NONE) return;
    if ((uint32_t)(now_ms - t_start_) > kCapMaxDurationMs) {          // hard ceiling: the capture ends by itself
        snprintf(why_, sizeof(why_), "EXPIRED");
        pend_ = P_DONE;
        buf_full_ = false;
        return;
    }
    if (!words || n != 1024u) return;
    const uint32_t idx = offered_++;
    if (idx % every_ != 0) return;                                       // decimation by design: not a drop
    if (taken_ >= total_) return;
    if (buf_full_) { skipped_busy_++; return; }                          // still sending the previous window: drop the NEW one, count it
    memcpy(buf_, words, sizeof(buf_));
    buf_full_ = true;
    chunk_ = 0;
    crc_ = 0xFFFFFFFFu;
    win_ts_ = now_ms;
    win_rpm_ = rpm;
    win_rpm_valid_ = rpm_valid;
    taken_++;
}

size_t EdgeCapture::status_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms, const char* state) {
    const int w = snprintf(buf, cap,
        "{\"t\":\"caps\",\"seq\":%lu,\"ts\":%lu,\"cid\":\"%s\",\"st\":\"%s\",\"n\":%lu,\"ev\":%lu,\"fs\":%lu,\"bits\":24,\"win\":1024,\"sent\":%lu,\"skip\":%lu,\"why\":\"%s\"}",
        (unsigned long)seq, (unsigned long)ts_ms, cid_, state, (unsigned long)total_, (unsigned long)every_, (unsigned long)fs_, (unsigned long)windows_sent_,
        (unsigned long)skipped_busy_, why_);
    return (w > 0 && (size_t)w < cap) ? (size_t)w : 0;
}

size_t EdgeCapture::next_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms) {
    if (!active_) return 0;
    if (pend_ != P_NONE) {
        const Pending p = pend_;
        const char* st = p == P_STARTED ? "started" : p == P_DONE ? "done" : p == P_CANCELLED ? "cancelled" : "aborted";
        const size_t n = status_line(buf, cap, seq, ts_ms, st);
        if (p == P_STARTED) pend_ = P_NONE;
        else { pend_ = P_NONE; active_ = false; buf_full_ = false; }     // terminal state reported: the capture is over
        return n;
    }
    if (!buf_full_) return 0;
    if (chunk_ < kCapChunksPerWindow) {
        char hex[kCapSamplesPerChunk * 6 + 1];
        uint8_t bytes[kCapSamplesPerChunk * 3];
        const int base = chunk_ * kCapSamplesPerChunk;
        for (int i = 0; i < kCapSamplesPerChunk; i++) {
            const int32_t v = buf_[base + i] >> 8;                       // the 24-bit signed sample
            bytes[i * 3] = (uint8_t)(v & 0xFF);
            bytes[i * 3 + 1] = (uint8_t)((v >> 8) & 0xFF);
            bytes[i * 3 + 2] = (uint8_t)((v >> 16) & 0xFF);
        }
        crc_ = crc32_update(crc_, bytes, sizeof(bytes));
        static const char* H = "0123456789abcdef";
        for (size_t i = 0; i < sizeof(bytes); i++) { hex[i * 2] = H[bytes[i] >> 4]; hex[i * 2 + 1] = H[bytes[i] & 15]; }
        hex[sizeof(bytes) * 2] = 0;
        const int w = snprintf(buf, cap, "{\"t\":\"capc\",\"seq\":%lu,\"ts\":%lu,\"cid\":\"%s\",\"w\":%lu,\"c\":%d,\"nc\":%d,\"d\":\"%s\"}",
                               (unsigned long)seq, (unsigned long)ts_ms, cid_, (unsigned long)windows_sent_, chunk_, kCapChunksPerWindow, hex);
        chunk_++;
        return (w > 0 && (size_t)w < cap) ? (size_t)w : 0;
    }
    const int w = snprintf(buf, cap,
        "{\"t\":\"capw\",\"seq\":%lu,\"ts\":%lu,\"cid\":\"%s\",\"w\":%lu,\"ws\":%lu,\"rpm\":%.1f,\"rv\":%u,\"n\":1024,\"nc\":%d,\"crc\":\"%08lx\",\"fs\":%lu,\"sk\":%lu}",
        (unsigned long)seq, (unsigned long)ts_ms, cid_, (unsigned long)windows_sent_, (unsigned long)win_ts_, (double)(win_rpm_valid_ ? win_rpm_ : 0.0f),
        win_rpm_valid_ ? 1u : 0u, kCapChunksPerWindow, (unsigned long)(crc_ ^ 0xFFFFFFFFu), (unsigned long)fs_, (unsigned long)skipped_busy_);
    buf_full_ = false;
    windows_sent_++;
    if (windows_sent_ >= total_) { snprintf(why_, sizeof(why_), "COMPLETE"); pend_ = P_DONE; }
    return (w > 0 && (size_t)w < cap) ? (size_t)w : 0;
}

}  // namespace edge
}  // namespace torqva
