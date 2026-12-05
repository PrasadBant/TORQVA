// Age of the last Hall pulse, safe across the 32-bit microsecond counter wrapping (every 71.58 minutes). Host-testable, no Arduino dependency.
//
// The ISR stores micros() of the last accepted pulse; the control loop (100 Hz) computes now - last. For an age shorter than one wrap that unsigned subtraction is exact,
// but a rig that sits idle for longer than 71.58 minutes makes the difference read small again, so a pulse from over an hour ago would look recent for another HALL_TIMEOUT.
// Because the control loop calls this every cycle it always sees the age pass through the timeout first: once it has, the age is pinned at the timeout until a new pulse timestamp
// arrives. (Called less often than once per 71.58 minutes - which the 10 ms control cycle never does - the latch could miss the crossing.)
#pragma once
#include <stdint.h>

namespace torqva {

class PulseAge {
public:
    PulseAge() : seen_last_(0), stale_(false) {}

    // last_us: timestamp of the last accepted pulse (0 = none yet). Returns the age in ms, never below timeout_ms once the pulse is stale.
    uint32_t since_ms(uint32_t last_us, uint32_t now_us, uint32_t timeout_ms) {
        const uint32_t ms = (last_us != 0) ? (uint32_t)(now_us - last_us) / 1000u : 0u;
        if (last_us != seen_last_) { seen_last_ = last_us; stale_ = false; }
        if (last_us != 0 && ms >= timeout_ms) stale_ = true;
        return (stale_ && ms < timeout_ms) ? timeout_ms : ms;
    }

    bool recent(uint32_t last_us, uint32_t now_us, uint32_t timeout_ms) { return last_us != 0 && since_ms(last_us, now_us, timeout_ms) < timeout_ms; }

private:
    uint32_t seen_last_;
    bool stale_;
};

}  // namespace torqva
