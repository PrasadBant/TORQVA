// Bounded raw acoustic capture for FUTURE physical dataset collection (host-testable, no platform dependencies).
//
// OFF by default. A capture exists only after an authenticated host request (Device::handle_capture_frame) and is bounded three ways: a window count
// (<= kCapMaxWindows), a decimation (at most one window per kCapMinEvery acquired) and a wall-clock ceiling (kCapMaxDurationMs). Nothing is ever sent
// continuously: every raw sample belongs to a capture the operator started, and the capture ends by itself.
//
// Wire format (device -> host), all lines <= 320 characters:
//   caps  status: started | done | cancelled | aborted, with the sampling metadata (fs, bits, window length) and the counters
//   capc  one chunk: 16 samples as 24-bit little-endian hex (96 characters); 64 chunks make one 1024-sample window
//   capw  window end: window index, device time, speed context, CRC-32 (zlib) of the 3072 payload bytes, and running drop counters
// The host rebuilds a window only when all 64 chunks arrived in order and the CRC matches, so a lost or corrupted line is detected and counted,
// never silently turned into data.
//
// Safety: the producer (microphone task) only copies one window into a private buffer when it is free; the consumer emits at most one line per
// call and the caller only calls it when the output queue has headroom. A busy buffer drops the NEW window (counted); nothing here can block.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {
namespace edge {

enum : int { kCapSamplesPerChunk = 16, kCapChunksPerWindow = 64, kCapMaxWindows = 120, kCapMinEvery = 2, kCapMaxEvery = 20 };
constexpr uint32_t kCapMaxDurationMs = 300000u;

class EdgeCapture {
public:
    EdgeCapture();
    void set_sample_rate(uint32_t hz) { fs_ = hz; }
    // Arm a capture. Returns nullptr when accepted, otherwise the rejection reason (CAPTURE_BUSY, BAD_CAP_PARAMS).
    const char* start(const char* cid, uint32_t windows, uint32_t every, uint32_t now_ms);
    void cancel(uint32_t now_ms) { stop("cancelled", "OPERATOR_CANCEL", now_ms); }
    void abort(const char* why, uint32_t now_ms) { stop("aborted", why, now_ms); }
    // Producer: one completed acquisition window. Copies it only when the capture wants it and the buffer is free.
    void offer_window(const int32_t* words, size_t n, float rpm, bool rpm_valid, uint32_t now_ms);
    // Consumer: writes the next line (status, chunk or window end) into buf and returns its length, or 0 when there is nothing to send.
    size_t next_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms);
    bool active() const { return active_; }
    uint32_t sent() const { return windows_sent_; }
    uint32_t skipped_busy() const { return skipped_busy_; }

private:
    enum Pending : uint8_t { P_NONE = 0, P_STARTED, P_DONE, P_CANCELLED, P_ABORTED };
    void stop(const char* state, const char* why, uint32_t now_ms);
    size_t status_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms, const char* state);
    bool active_;
    Pending pend_;
    char cid_[13];
    char why_[28];
    uint32_t total_, every_, offered_, taken_, windows_sent_, skipped_busy_, t_start_, fs_;
    bool buf_full_;
    int chunk_;
    uint32_t crc_, win_ts_;
    float win_rpm_;
    bool win_rpm_valid_;
    int32_t buf_[1024];
};

}  // namespace edge
}  // namespace torqva
