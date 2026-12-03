// Hall pulse qualification: tells a genuine shaft signal from an input that is only toggling (electrical noise, floating or miswired signal, coupling).
// Pure logic, no Arduino dependencies, host-testable. It never turns an invalid reading into a number: a noise verdict means "no valid speed", and the caller must report the
// speed as UNAVAILABLE, never as 0 and never as a measured value.
//
// Evidence that motivated it (bench, motor unpowered and stationary): the debounce-limited pulse period (2.5 ms, exactly 24,000 rpm) was accepted as a valid 23,900 rpm.
// Two independent signatures mark noise:
//  1. SATURATION: a period shorter than kHallSaturationPeriodUs (> kHallSaturationRpm, 19,200 rpm at 1 pulse/rev) is not a speed this rig can reach: the overspeed trip sits at
//     1.2 x the approved 3000 rpm and a shaft cannot go from there to 19,200 rpm within the trip's 100 ms, so genuine overspeed is always caught well before this band. A
//     reading in this band is reported as unavailable instead (a driven motor with no valid speed still stops: SENSOR_INVALID, RPM_LOSS).
//  2. EDGE BURST: many edges rejected by the debounce for each accepted pulse. A clean magnet passes produce one edge per revolution (a few bounce edges at most).
// A noise verdict is held for kHallNoiseHoldMs so a flickering input cannot alternate between "valid" and "invalid".
#pragma once
#include <stdint.h>

namespace torqva {

static const float    kHallSaturationRpm      = 19200.0f;   // 60e6 / 3125 us at 1 pulse/rev (the 2500 us debounce limit plus 25%)
static const uint32_t kHallWindowMs           = 100;        // evaluate the edge counters over at least this long
static const uint32_t kHallBurstMinRejected   = 16;         // at least this many debounce-rejected edges in a window ...
static const uint32_t kHallBurstRatio         = 8;          // ... and at least this many per accepted pulse
static const uint32_t kHallNoiseHoldMs        = 1000;

class HallQualifier {
public:
    HallQualifier() : win_start_ms_(0), win_acc_(0), win_rej_(0), have_win_(false), sat_streak_(0), noise_until_ms_(0), noisy_(false) {}

    // Call every control cycle with the cumulative counters (accepted pulses, edges rejected by the debounce) and the latest instantaneous rpm (<= 0 when none).
    // Returns true while the input is judged to be noise.
    bool update(uint32_t now_ms, uint32_t accepted_total, uint32_t rejected_total, float inst_rpm) {
        if (!have_win_) { have_win_ = true; win_start_ms_ = now_ms; win_acc_ = accepted_total; win_rej_ = rejected_total; }
        if (inst_rpm > kHallSaturationRpm) {
            if (sat_streak_ < 255u) sat_streak_++;
        } else {
            sat_streak_ = 0;
        }
        bool noisy_now = sat_streak_ >= 3u;
        if ((uint32_t)(now_ms - win_start_ms_) >= kHallWindowMs) {
            const uint32_t d_acc = (uint32_t)(accepted_total - win_acc_);
            const uint32_t d_rej = (uint32_t)(rejected_total - win_rej_);
            if (d_rej >= kHallBurstMinRejected && d_rej >= kHallBurstRatio * (d_acc ? d_acc : 1u)) noisy_now = true;
            win_start_ms_ = now_ms; win_acc_ = accepted_total; win_rej_ = rejected_total;
        }
        if (noisy_now) { noise_until_ms_ = now_ms + kHallNoiseHoldMs; noisy_ = true; }
        else if (noisy_ && (int32_t)(now_ms - noise_until_ms_) >= 0) noisy_ = false;
        return noisy_;
    }
    bool noise() const { return noisy_; }

private:
    uint32_t win_start_ms_, win_acc_, win_rej_;
    bool have_win_;
    uint8_t sat_streak_;
    uint32_t noise_until_ms_;
    bool noisy_;
};

}  // namespace torqva
