// INA219 current / bus-voltage sample handling for the control loop: which value the safety core sees when an I2C read fails. Host-testable, no Arduino dependency.
//
// Every control cycle (10 ms) the platform reads the INA219 and calls update() once. The result is one of three things, and the caller can tell which:
//   FRESH    this cycle's read succeeded; the value is a post-median measurement.                                      fresh = true,  *_valid = true (when in range)
//   HELD     a read failed, but fewer than `limit` in a row (limit 3, as for the housing probe): the previous post-median value is kept. It is at most `limit - 1` cycles
//            old, i.e. 20 ms at 100 Hz, and it is NEVER reported as fresh.                                             fresh = false, *_valid = true
//   INVALID  the `limit`-th consecutive failure, or a sensor that has not produced a good read since start / since the last outage: no value is claimed.
//                                                                                                                     fresh = false, *_valid = false (value 0)
// Why holding is not weaker than going invalid at once: while a signal is invalid the SafetyMonitor skips its over-current comparisons for that signal altogether and only
// stops a running drive after sensor_invalid_ms (500 ms) of continuous invalidity, so for those cycles an invalid sample protects LESS than a held, recent, in-range value, which is still compared.
// Whether two failed reads of tolerance is the right number is a question about how often a real I2C read fails on this rig; that has NOT been measured (NOT VERIFIED on hardware),
// the value follows the existing housing-probe guard (sensors/sample_guard.h). One good read restores FRESH at once. Nothing here changes a limit or a safety-monitor timing.
#pragma once
#include <math.h>
#include <stdint.h>
#include "sensors/sample_guard.h"

namespace torqva {

struct InaSample {
    float current_a;
    float voltage_v;
    bool current_valid;
    bool voltage_valid;
    bool fresh;              // this cycle's read succeeded (false while a previous value is held, and when invalid)
    uint8_t held_cycles;     // 0 when fresh; 1..limit-1 while held; the failure count (>= limit) when invalid
};

class InaSampler {
public:
    // limit: consecutive failed reads that invalidate the signal. The in-range windows are the INA219's own: current -10..20 A, bus voltage 0..26 V (26 V is its absolute maximum).
    explicit InaSampler(uint8_t limit = 3) : limit_(limit ? limit : 1), guard_(limit ? limit : 1), i_out_(0.0f), v_out_(0.0f) {}

    // After a sensor outage (the platform's ina_alive() recovery): nothing old is held, the sensor is invalid until a read succeeds.
    void reset() { i_med_.reset(); v_med_.reset(); guard_ = ReadFailGuard(limit_); i_out_ = v_out_ = 0.0f; }

    // read_ok: both the current and the bus-voltage read succeeded. current_a / voltage_v: the raw converted values (ignored when read_ok is false).
    InaSample update(bool read_ok, float current_a, float voltage_v) {
        InaSample s = {0.0f, 0.0f, false, false, false, 0};
        const bool guard_ok = guard_.update(read_ok);
        if (read_ok) {
            s.current_a = current_a;
            s.voltage_v = voltage_v;
            s.current_valid = isfinite(s.current_a) && s.current_a > -10.0f && s.current_a < 20.0f;
            s.voltage_valid = isfinite(s.voltage_v) && s.voltage_v >= 0.0f && s.voltage_v < 26.0f;
            // a running median of the last three VALID samples: one corrupted read can never reach the instantaneous over-current or the voltage window on its own
            if (s.current_valid) s.current_a = i_med_.update(s.current_a);
            if (s.voltage_valid) s.voltage_v = v_med_.update(s.voltage_v);
            i_out_ = s.current_a;
            v_out_ = s.voltage_v;
            s.fresh = true;
            s.held_cycles = 0;
        } else {
            s.current_a = i_out_;
            s.voltage_v = v_out_;
            s.current_valid = guard_ok && isfinite(i_out_) && i_out_ > -10.0f && i_out_ < 20.0f;
            s.voltage_valid = guard_ok && isfinite(v_out_) && v_out_ >= 0.0f && v_out_ < 26.0f;
            s.held_cycles = guard_.consecutive_failures();
            if (!guard_ok) { s.current_a = 0.0f; s.voltage_v = 0.0f; }          // invalid: no stale number is left lying in the sample
        }
        return s;
    }

private:
    uint8_t limit_;
    ReadFailGuard guard_;
    Median3 i_med_, v_med_;
    float i_out_, v_out_;
};

}  // namespace torqva
