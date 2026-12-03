// Speed control: slew-rate limiter, PI controller with anti-windup, drive controller.
// Pure logic. Stopping = driver disabled and coast (never active braking: INA219 26 V limit).
#pragma once
#include <stdint.h>
#include "safety/torqva_limits.h"

namespace torqva {

class RampLimiter {
public:
    explicit RampLimiter(float rate_per_s) : up_(rate_per_s), down_(rate_per_s), value_(0.0f) {}
    void reset(float v = 0.0f) { value_ = v; }
    float step(float target, float dt_s);
    float value() const { return value_; }
    void set_rates(float up, float down) { up_ = up; down_ = down; }
    void set_rate(float r) { set_rates(r, r); }
    float up_rate() const { return up_; }
    float down_rate() const { return down_; }
private:
    float up_, down_, value_;
};

class PIController {
public:
    PIController(float kp, float ki, float out_min, float out_max)
        : kp_(kp), ki_(ki), min_(out_min), max_(out_max), integ_(0.0f) {}
    void reset() { integ_ = 0.0f; }
    void set_bounds(float out_min, float out_max);
    void set_gains(float kp, float ki) { kp_ = kp; ki_ = ki; }
    void set_integrator(float integ);
    // Conditional integration anti-windup: integrator frozen while saturated or externally slew-limited.
    float step(float setpoint, float measured, float dt_s, bool freeze_integ = false);
    float integrator() const { return integ_; }
    // State of the last step(): read-only diagnostics, they never influence the output.
    bool last_sat_hi() const { return last_sat_hi_; }
    bool last_sat_lo() const { return last_sat_lo_; }
    bool last_integrated() const { return last_integrated_; }
    float last_unsat() const { return last_unsat_; }
private:
    float kp_, ki_, min_, max_, integ_;
    bool last_sat_hi_ = false, last_sat_lo_ = false, last_integrated_ = false;
    float last_unsat_ = 0.0f;
};

enum class DriveMode : uint8_t { IDLE = 0, OPEN_LOOP = 1, CLOSED_LOOP = 2 };

struct ClosedLoopPoint {
    float rpm;
    float duty_pct;
};

struct ClosedLoopConfig {
    static constexpr uint8_t kMaxFfPoints = 10;
    bool ff_enabled = false;                  // false preserves original baseline PI controller
    uint8_t ff_count = 0;                     // number of validated (rpm, duty_pct) points at v_nom_v
    ClosedLoopPoint ff_table[kMaxFfPoints] = {};
    float v_nom_v = 12.0f;                    // nominal bus voltage for ff_table
    float v_comp_min_v = 6.0f;                // minimum valid supply voltage for voltage compensation
    float v_comp_scale_min = 0.5f;
    float v_comp_scale_max = 1.6f;
    float deadband_rpm = 0.0f;                // enter hysteresis deadband when |error| <= deadband_rpm
    float deadband_hyst_rpm = 0.0f;           // exit deadband only when |error| > deadband_rpm + deadband_hyst_rpm
    float deadband_pct = 0.0f;                // proportional deadband fraction of |target_rpm| when > 0
    float deadband_min_rpm = 0.0f;            // floor for proportional deadband (RPM)
    float deadband_max_rpm = 0.0f;            // ceiling for proportional deadband (RPM)
    float deadband_hyst_frac = 0.5f;          // hysteresis fraction of proportional deadband
    bool gain_scale_by_voltage = false;       // normalize effective kp, ki by active v_nom / V_bus
    bool ff_20v_enabled = false;              // optional separate secondary FF profile (e.g. 20 V supply)
    float v_profile_switch_v = 16.5f;         // bus voltage threshold selecting secondary profile
    float v_profile_hyst_v = 0.4f;            // +/- hysteresis around switch voltage preventing chatter
    float v_nom_20v = 20.0f;                  // nominal voltage for secondary profile
    uint8_t ff_20v_count = 0;                 // number of (rpm, duty_pct) points in secondary profile
    ClosedLoopPoint ff_20v_table[kMaxFfPoints] = {};
    bool pulse_gated_pi = false;              // update PI only when a fresh Hall pulse measurement arrives
    float max_pulse_dt_s = 0.30f;             // cap accumulated dt between Hall pulses
    float max_pi_trim_pct = 100.0f;           // symmetric bound [-trim, +trim] around feedforward
    float startup_no_pulse_s = 0.35f;         // max dwell at 0 RPM before allowing integral assist if ff stalled
};

// Controller internals of the most recent update(), for telemetry. Pure observation: nothing here is read by the control law.
enum ControlDiagFlags : uint16_t {
    CD_CLOSED = 1u << 0,        // CLOSED_LOOP mode and valid feedback
    CD_NEW_PULSE = 1u << 1,     // the Hall flag the controller received this cycle
    CD_PI_STEPPED = 1u << 2,    // the PI law executed this cycle
    CD_DEADBAND = 1u << 3,
    CD_SLEW_BLOCKED = 1u << 4,  // integral frozen because the ramp had not caught up with the previous demand
    CD_SAT_HI = 1u << 5,        // anti-windup: integral frozen at the upper bound
    CD_SAT_LO = 1u << 6,
    CD_INTEGRATED = 1u << 7,    // the integral term actually accumulated this PI step
    CD_STANDSTILL_WAIT = 1u << 8,
    CD_DEMAND_CLIPPED = 1u << 9 // demand was clamped to [0, max duty]
};
struct ControlDiag {
    float meas_rpm = 0, target_rpm = 0, err_rpm = 0;
    float ff_pct = 0, p_pct = 0, i_pct = 0, pi_out_pct = 0;   // contributions (duty %) of the last PI step; ff recomputed each cycle
    float demand_pct = 0, applied_pct = 0, vcomp_scale = 1.0f;
    float pi_dt_s = 0;                                        // time the last PI step integrated over
    uint32_t pi_steps = 0, pulse_flags_seen = 0, cycles = 0;  // cumulative counters
    uint16_t flags = 0;
};

struct DriveOutput {
    float duty_pct;       // applied duty after ramp and cap
    bool driver_enable;   // false -> EN low, coast
};

class DriveController {
public:
    DriveController(const Limits& l, float kp, float ki);
    void set_limits(const Limits& l);
    void set_closed_loop_config(const ClosedLoopConfig& cfg);
    const ClosedLoopConfig& closed_loop_config() const { return cl_cfg_; }
    float feedforward_duty(float rpm, float voltage_v, bool voltage_valid) const;
    void stop();                              // go IDLE, driver disabled, coast
    void start_open_loop(float duty_pct);     // commissioning: duty is capped to limits
    bool set_speed(float rpm);                // false if not commissioned / out of range
    // dt_s: loop period. drive_allowed comes from SafetyMonitor and overrides everything.
    DriveOutput update(float dt_s, float measured_rpm, bool drive_allowed, bool rpm_valid = true);
    DriveOutput update(float dt_s, float measured_rpm, bool drive_allowed, bool rpm_valid,
                       bool rpm_new_pulse, float voltage_v, bool voltage_valid);
    DriveMode mode() const { return mode_; }
    float target_rpm() const { return target_rpm_; }
    void set_ramp(float up, float down) { ramp_.set_rates(up, down); }
    float ramp_up() const { return ramp_.up_rate(); }
    float ramp_down() const { return ramp_.down_rate(); }
    float target_duty() const { return target_duty_; }
    float duty() const { return ramp_.value(); }
    float integrator() const { return pi_.integrator(); }
    bool in_deadband() const { return in_deadband_; }
    bool using_20v_profile() const { return using_20v_; }
    const ControlDiag& diag() const { return diag_; }
    float kp() const { return kp_; }
    float ki() const { return ki_; }

private:
    void select_ff_profile(float voltage_v, bool voltage_valid, const ClosedLoopPoint*& tbl, uint8_t& count, float& v_nom) const;
    float feedforward_duty_unclamped(float rpm, float voltage_v, bool voltage_valid) const;
    float effective_deadband(float rpm, float& hyst_rpm) const;
    Limits lim_;
    RampLimiter ramp_;
    PIController pi_;
    ClosedLoopConfig cl_cfg_;
    float kp_, ki_;
    DriveMode mode_;
    float target_duty_, target_rpm_;
    float pi_dt_accum_, last_pi_out_, standstill_s_;
    bool in_deadband_, bumpless_seed_pending_;
    mutable bool using_20v_ = false;
    ControlDiag diag_;
};

}  // namespace torqva
