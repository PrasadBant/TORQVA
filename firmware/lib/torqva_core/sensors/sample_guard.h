// Glitch tolerance for the PROTECTIVE sensors (DS18B20 housing temperature, INA219 bus voltage and current). Host-testable, no Arduino dependency.
// The goal is to tell an isolated bad sample apart from a sustained failure, so a single glitch neither trips a protective fault nor hides a real one:
//  - ReadFailGuard: a sensor stays valid through fewer than `limit` consecutive failed reads (the last good value is kept and ages normally); the
//    `limit`-th consecutive failure invalidates it, and the SafetyMonitor's own SENSOR_INVALID debounce (sensor_invalid_ms) then latches the fault.
//    One successful read restores validity at once. A sensor that never produced a good read is never valid.
//  - Median3: running median of the last three valid samples. A single outlier sample can never reach a trip comparison; a real step passes after one
//    extra sample (10 ms at the 100 Hz control rate). Fewer than three samples pass through unchanged.
// Nothing here changes a limit, a threshold, a calibration or a timing constant of the safety monitor.
#pragma once
#include <stdint.h>

namespace torqva {

class ReadFailGuard {
public:
    explicit ReadFailGuard(uint8_t limit) : limit_(limit ? limit : 1), fails_(0), ever_ok_(false) {}
    // Feed one read attempt; returns whether the sensor counts as valid after it.
    bool update(bool read_ok) {
        if (read_ok) { fails_ = 0; ever_ok_ = true; }
        else if (fails_ < 255) fails_++;
        return valid();
    }
    bool valid() const { return ever_ok_ && fails_ < limit_; }
    uint8_t consecutive_failures() const { return fails_; }

private:
    uint8_t limit_, fails_;
    bool ever_ok_;
};

class Median3 {
public:
    Median3() : n_(0) { s_[0] = s_[1] = s_[2] = 0.0f; }
    float update(float x) {
        s_[0] = s_[1]; s_[1] = s_[2]; s_[2] = x;
        if (n_ < 3) n_++;
        if (n_ < 3) return x;
        const float a = s_[0], b = s_[1], c = s_[2];
        if (a > b) { if (b > c) return b; return a > c ? c : a; }
        if (a > c) return a;
        return b > c ? c : b;
    }
    void reset() { n_ = 0; }

private:
    float s_[3];
    uint8_t n_;
};

}  // namespace torqva
