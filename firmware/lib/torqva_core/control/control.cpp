#include "control/control.h"

namespace torqva {

static float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
static float absf(float v) { return v < 0.0f ? -v : v; }

float RampLimiter::step(float target, float dt_s) {
    const float d = target - value_;
    const float maxd = (d >= 0.0f ? up_ : down_) * dt_s;
    if (d > maxd) value_ += maxd;
    else if (d < -maxd) value_ -= maxd;
    else value_ = target;
    return value_;
}

void PIController::set_bounds(float out_min, float out_max) {
    min_ = out_min;
    max_ = out_max;
    integ_ = clampf(integ_, min_, max_);
}

void PIController::set_integrator(float integ) {
    integ_ = clampf(integ, min_, max_);
}

float PIController::step(float setpoint, float measured, float dt_s, bool freeze_integ) {
    const float err = setpoint - measured;
    const float unsat = kp_ * err + integ_;
    const bool sat_hi = unsat >= max_ && err > 0.0f;
    const bool sat_lo = unsat <= min_ && err < 0.0f;
    last_sat_hi_ = sat_hi; last_sat_lo_ = sat_lo; last_unsat_ = unsat; last_integrated_ = false;
    if (!freeze_integ && !sat_hi && !sat_lo) {
        integ_ = clampf(integ_ + ki_ * err * dt_s, min_, max_);
        last_integrated_ = true;
    }
    return clampf(kp_ * err + integ_, min_, max_);
}

DriveController::DriveController(const Limits& l, float kp, float ki)
    : lim_(l), ramp_(l.ramp_pct_per_s), pi_(kp, ki, 0.0f, l.max_duty_pct), cl_cfg_(),
      kp_(kp), ki_(ki), mode_(DriveMode::IDLE), target_duty_(0.0f), target_rpm_(0.0f),
      pi_dt_accum_(0.0f), last_pi_out_(0.0f), standstill_s_(0.0f),
      in_deadband_(false), bumpless_seed_pending_(false) {}

void DriveController::set_limits(const Limits& l) {
    lim_ = l;
    ramp_.set_rate(l.ramp_pct_per_s);
    pi_.set_bounds(cl_cfg_.ff_enabled ? -cl_cfg_.max_pi_trim_pct : 0.0f, l.max_duty_pct);
}

void DriveController::set_closed_loop_config(const ClosedLoopConfig& cfg) {
    cl_cfg_ = cfg;
    if (cl_cfg_.ff_count > ClosedLoopConfig::kMaxFfPoints) {
        cl_cfg_.ff_count = ClosedLoopConfig::kMaxFfPoints;
    }
    if (cl_cfg_.ff_20v_count > ClosedLoopConfig::kMaxFfPoints) {
        cl_cfg_.ff_20v_count = ClosedLoopConfig::kMaxFfPoints;
    }
    pi_.set_gains(kp_, ki_);
    using_20v_ = false;
    const float trim = (cl_cfg_.max_pi_trim_pct > 0.0f) ? cl_cfg_.max_pi_trim_pct : lim_.max_duty_pct;
    pi_.set_bounds(cl_cfg_.ff_enabled ? -trim : 0.0f, lim_.max_duty_pct);
}

static float interpolate_ff_table(const ClosedLoopPoint* tbl, uint8_t n, float rpm) {
    if (tbl == nullptr || n == 0 || rpm <= 0.0f) return 0.0f;
    if (rpm <= tbl[0].rpm) {
        const float r0 = tbl[0].rpm;
        return (r0 > 0.0f) ? (rpm / r0) * tbl[0].duty_pct : tbl[0].duty_pct;
    }
    if (rpm >= tbl[n - 1u].rpm) {
        if (n >= 2u) {
            const float r1 = tbl[n - 2u].rpm;
            const float r2 = tbl[n - 1u].rpm;
            const float slope = (r2 > r1) ? ((tbl[n - 1u].duty_pct - tbl[n - 2u].duty_pct) / (r2 - r1)) : 0.0f;
            return tbl[n - 1u].duty_pct + slope * (rpm - r2);
        }
        const float r0 = tbl[0].rpm;
        return (r0 > 0.0f) ? (rpm / r0) * tbl[0].duty_pct : tbl[0].duty_pct;
    }
    for (uint8_t i = 1; i < n; i++) {
        const float r_lo = tbl[i - 1u].rpm;
        const float r_hi = tbl[i].rpm;
        if (rpm <= r_hi) {
            const float frac = (r_hi > r_lo) ? ((rpm - r_lo) / (r_hi - r_lo)) : 0.0f;
            return tbl[i - 1u].duty_pct + frac * (tbl[i].duty_pct - tbl[i - 1u].duty_pct);
        }
    }
    return 0.0f;
}

void DriveController::select_ff_profile(float voltage_v, bool voltage_valid,
                                        const ClosedLoopPoint*& tbl, uint8_t& count, float& v_nom) const {
    if (!cl_cfg_.ff_20v_enabled || cl_cfg_.ff_20v_count == 0) {
        using_20v_ = false;
    } else if (voltage_valid && (voltage_v == voltage_v)) {
        const float h = (cl_cfg_.v_profile_hyst_v > 0.0f) ? cl_cfg_.v_profile_hyst_v : 0.0f;
        if (!using_20v_ && voltage_v >= cl_cfg_.v_profile_switch_v + h) using_20v_ = true;
        else if (using_20v_ && voltage_v < cl_cfg_.v_profile_switch_v - h) using_20v_ = false;
    }
    if (using_20v_) {
        tbl = cl_cfg_.ff_20v_table;
        count = cl_cfg_.ff_20v_count;
        v_nom = (cl_cfg_.v_nom_20v > 0.0f) ? cl_cfg_.v_nom_20v : 20.0f;
    } else {
        tbl = cl_cfg_.ff_table;
        count = cl_cfg_.ff_count;
        v_nom = cl_cfg_.v_nom_v;
    }
}

float DriveController::effective_deadband(float rpm, float& hyst_rpm) const {
    if (cl_cfg_.deadband_pct > 0.0f) {
        float db = absf(rpm) * cl_cfg_.deadband_pct;
        if (cl_cfg_.deadband_min_rpm > 0.0f && db < cl_cfg_.deadband_min_rpm) db = cl_cfg_.deadband_min_rpm;
        if (cl_cfg_.deadband_max_rpm > 0.0f && db > cl_cfg_.deadband_max_rpm) db = cl_cfg_.deadband_max_rpm;
        hyst_rpm = (cl_cfg_.deadband_hyst_frac > 0.0f) ? (db * cl_cfg_.deadband_hyst_frac) : cl_cfg_.deadband_hyst_rpm;
        return db;
    }
    hyst_rpm = cl_cfg_.deadband_hyst_rpm;
    return cl_cfg_.deadband_rpm;
}

float DriveController::feedforward_duty_unclamped(float rpm, float voltage_v, bool voltage_valid) const {
    if (!cl_cfg_.ff_enabled || rpm <= 0.0f) return 0.0f;
    const ClosedLoopPoint* tbl = nullptr;
    uint8_t n = 0;
    float v_nom = cl_cfg_.v_nom_v;
    select_ff_profile(voltage_v, voltage_valid, tbl, n, v_nom);
    if (n == 0) return 0.0f;
    float base = interpolate_ff_table(tbl, n, rpm);
    if (voltage_valid && (voltage_v == voltage_v) && voltage_v >= cl_cfg_.v_comp_min_v && v_nom > 0.0f) {
        const float scale = clampf(v_nom / voltage_v, cl_cfg_.v_comp_scale_min, cl_cfg_.v_comp_scale_max);
        base *= scale;
    }
    return base;
}

float DriveController::feedforward_duty(float rpm, float voltage_v, bool voltage_valid) const {
    return clampf(feedforward_duty_unclamped(rpm, voltage_v, voltage_valid), 0.0f, lim_.max_duty_pct);
}

void DriveController::stop() {
    mode_ = DriveMode::IDLE;
    target_duty_ = 0.0f;
    target_rpm_ = 0.0f;
    pi_.reset();
    pi_dt_accum_ = 0.0f;
    last_pi_out_ = 0.0f;
    standstill_s_ = 0.0f;
    in_deadband_ = false;
    bumpless_seed_pending_ = false;
    using_20v_ = false;
    ramp_.reset(0.0f);   // driver is disabled and the motor coasts; no active braking
}

void DriveController::start_open_loop(float duty_pct) {
    mode_ = DriveMode::OPEN_LOOP;
    target_duty_ = clampf(duty_pct, 0.0f, 100.0f);
    target_rpm_ = 0.0f;
    pi_dt_accum_ = 0.0f;
    standstill_s_ = 0.0f;
    in_deadband_ = false;
    bumpless_seed_pending_ = false;
}

bool DriveController::set_speed(float rpm) {
    if (!(rpm >= 0.0f && rpm <= 3.0e38f)) return false;
    if (rpm == 0.0f) { stop(); return true; }
    if (mode_ == DriveMode::OPEN_LOOP) {
        bumpless_seed_pending_ = true;
    } else if (mode_ != DriveMode::CLOSED_LOOP) {
        pi_.reset();
        last_pi_out_ = 0.0f;
        bumpless_seed_pending_ = false;
    }
    mode_ = DriveMode::CLOSED_LOOP;
    target_rpm_ = rpm;
    pi_dt_accum_ = 0.0f;
    standstill_s_ = 0.0f;
    in_deadband_ = false;
    return true;
}

DriveOutput DriveController::update(float dt_s, float measured_rpm, bool drive_allowed, bool rpm_valid) {
    return update(dt_s, measured_rpm, drive_allowed, rpm_valid, true, 0.0f, false);
}

DriveOutput DriveController::update(float dt_s, float measured_rpm, bool drive_allowed, bool rpm_valid,
                                    bool rpm_new_pulse, float voltage_v, bool voltage_valid) {
    DriveOutput out;
    if (!drive_allowed) {                 // safety override: immediate, no ramp
        stop();
        ramp_.reset(0.0f);
        diag_.cycles++; diag_.flags = 0; diag_.meas_rpm = measured_rpm; diag_.target_rpm = 0.0f; diag_.err_rpm = 0.0f;   // telemetry shows the real state, not the last driven one
        diag_.ff_pct = diag_.p_pct = diag_.i_pct = diag_.pi_out_pct = diag_.demand_pct = diag_.applied_pct = 0.0f;
        out.duty_pct = 0.0f;
        out.driver_enable = false;
        return out;
    }
    float demand = 0.0f;
    bool slew_blocked = false;
    bool diag_stepped = false, diag_standstill = false, diag_closed = false, ff_clipped = false;
    float diag_dt = diag_.pi_dt_s, diag_ff = 0.0f, diag_vscale = 1.0f;
    switch (mode_) {
        case DriveMode::IDLE:
            demand = 0.0f;
            break;
        case DriveMode::OPEN_LOOP:
            demand = target_duty_;
            break;
        case DriveMode::CLOSED_LOOP: {
            if (!rpm_valid || !(measured_rpm == measured_rpm)) {
                // Direct mode: missing/noisy Hall feedback never cuts motor drive to 0; freeze PI without resetting integrator and hold calibrated/proportional feedforward.
                pi_dt_accum_ = 0.0f;
                last_pi_out_ = 0.0f;
                in_deadband_ = false;
                bumpless_seed_pending_ = false;
                if (cl_cfg_.ff_enabled) {
                    const float ff_raw = feedforward_duty_unclamped(target_rpm_, voltage_v, voltage_valid);
                    ff_clipped = (ff_raw > lim_.max_duty_pct) || (ff_raw < 0.0f);
                    demand = clampf(ff_raw, 0.0f, lim_.max_duty_pct);
                } else {
                    const float base_rpm = (lim_.max_rpm > 3000.0f) ? 3000.0f : (lim_.max_rpm > 0.0f ? lim_.max_rpm : 3000.0f);
                    demand = clampf((target_rpm_ / base_rpm) * lim_.max_duty_pct, 0.0f, lim_.max_duty_pct);
                }
            } else if (kp_ > 0.0f || ki_ > 0.0f || cl_cfg_.ff_enabled) {
                diag_closed = true;
                const ClosedLoopPoint* active_tbl = nullptr;
                uint8_t active_n = 0;
                float active_vnom = cl_cfg_.v_nom_v;
                select_ff_profile(voltage_v, voltage_valid, active_tbl, active_n, active_vnom);
                (void)active_tbl; (void)active_n;
                const float ff_raw = feedforward_duty_unclamped(target_rpm_, voltage_v, voltage_valid);
                ff_clipped = (ff_raw > lim_.max_duty_pct) || (ff_raw < 0.0f);
                const float ff = clampf(ff_raw, 0.0f, lim_.max_duty_pct);
                diag_ff = ff;
                if (cl_cfg_.ff_enabled && voltage_valid && voltage_v == voltage_v && voltage_v >= cl_cfg_.v_comp_min_v && active_vnom > 0.0f)
                    diag_vscale = clampf(active_vnom / voltage_v, cl_cfg_.v_comp_scale_min, cl_cfg_.v_comp_scale_max);
                float gain_scale = 1.0f;
                if (cl_cfg_.gain_scale_by_voltage && voltage_valid && voltage_v == voltage_v && voltage_v >= cl_cfg_.v_comp_min_v && cl_cfg_.v_nom_v > 0.0f) {
                    gain_scale = clampf(cl_cfg_.v_nom_v / voltage_v, cl_cfg_.v_comp_scale_min, cl_cfg_.v_comp_scale_max);
                }
                const float kp_eff = kp_ * gain_scale;
                const float ki_eff = ki_ * gain_scale;
                pi_.set_gains(kp_eff, ki_eff);
                const float trim = (cl_cfg_.ff_enabled && cl_cfg_.max_pi_trim_pct > 0.0f) ? cl_cfg_.max_pi_trim_pct : lim_.max_duty_pct;
                const float pi_lo = cl_cfg_.ff_enabled ? clampf(-ff, -trim, 0.0f) : 0.0f;
                const float pi_hi = cl_cfg_.ff_enabled ? clampf(lim_.max_duty_pct - ff, 0.0f, trim) : lim_.max_duty_pct;
                pi_.set_bounds(pi_lo, pi_hi);

                if (bumpless_seed_pending_) {
                    const float err0 = target_rpm_ - measured_rpm;
                    pi_.set_integrator(ramp_.value() - ff - kp_eff * err0);
                    bumpless_seed_pending_ = false;
                }

                // Deadband with hysteresis around setpoint prevents 1-PPR quantization hunting.
                const float err_abs = absf(target_rpm_ - measured_rpm);
                float db_hyst = 0.0f;
                const float db_enter = effective_deadband(target_rpm_, db_hyst);
                if (db_enter > 0.0f) {
                    if (in_deadband_) {
                        if (err_abs > (db_enter + db_hyst)) in_deadband_ = false;
                    } else if (err_abs <= db_enter) {
                        in_deadband_ = true;
                    }
                } else {
                    in_deadband_ = false;
                }
                const float eff_meas = in_deadband_ ? target_rpm_ : measured_rpm;

                // RampLimiter slew check from previous cycle: if ramp hasn't caught up to demand in error sign, freeze integral.
                const float prev_ramp = ramp_.value();
                const float prev_demand = clampf(ff + last_pi_out_, 0.0f, lim_.max_duty_pct);
                const float err_now = target_rpm_ - measured_rpm;
                slew_blocked = ((prev_demand - prev_ramp) > 0.25f && err_now > 0.0f) ||
                               ((prev_ramp - prev_demand) > 0.25f && err_now < 0.0f);

                if (cl_cfg_.pulse_gated_pi) {
                    const float cap_dt = (cl_cfg_.max_pulse_dt_s > 0.0f) ? cl_cfg_.max_pulse_dt_s : 0.35f;
                    pi_dt_accum_ = clampf(pi_dt_accum_ + dt_s, 0.0f, cap_dt);
                    if (measured_rpm > 0.0f || rpm_new_pulse) {
                        standstill_s_ = 0.0f;
                    } else {
                        standstill_s_ = clampf(standstill_s_ + dt_s, 0.0f, 10.0f);
                    }
                    const bool standstill_wait = cl_cfg_.ff_enabled && (measured_rpm <= 0.0f) && !rpm_new_pulse &&
                                                 (standstill_s_ < cl_cfg_.startup_no_pulse_s);
                    diag_standstill = standstill_wait;
                    if (!standstill_wait && (rpm_new_pulse || measured_rpm <= 0.0f)) {
                        diag_dt = pi_dt_accum_;
                        last_pi_out_ = pi_.step(target_rpm_, eff_meas, pi_dt_accum_, slew_blocked);
                        pi_dt_accum_ = 0.0f;
                        diag_stepped = true;
                    }
                } else {
                    diag_dt = dt_s;
                    last_pi_out_ = pi_.step(target_rpm_, eff_meas, dt_s, slew_blocked);
                    diag_stepped = true;
                }
                demand = ff + last_pi_out_;
            } else {
                const float base_rpm = (lim_.max_rpm > 3000.0f) ? 3000.0f : (lim_.max_rpm > 0.0f ? lim_.max_rpm : 3000.0f);
                demand = clampf((target_rpm_ / base_rpm) * lim_.max_duty_pct, 0.0f, lim_.max_duty_pct);
                pi_.reset();
                last_pi_out_ = 0.0f;
            }
            break;
        }
    }
    const float demand_raw = demand;
    demand = clampf(demand, 0.0f, lim_.max_duty_pct);
    const float duty = ramp_.step(demand, dt_s);
    {   // telemetry-only snapshot; reads state, writes only diag_
        ControlDiag& g = diag_;
        g.cycles++;
        if (rpm_new_pulse) g.pulse_flags_seen++;
        if (diag_stepped) g.pi_steps++;
        g.meas_rpm = measured_rpm; g.target_rpm = target_rpm_;
        g.err_rpm = (diag_closed ? target_rpm_ - measured_rpm : 0.0f);
        g.ff_pct = diag_ff; g.vcomp_scale = diag_vscale; g.pi_dt_s = diag_dt;
        g.pi_out_pct = diag_closed ? last_pi_out_ : 0.0f;
        g.i_pct = diag_closed ? pi_.integrator() : 0.0f;
        g.p_pct = diag_closed ? (last_pi_out_ - pi_.integrator()) : 0.0f;
        g.demand_pct = demand; g.applied_pct = duty;
        uint16_t f = 0;
        if (diag_closed) f |= CD_CLOSED;
        if (rpm_new_pulse) f |= CD_NEW_PULSE;
        if (diag_stepped) f |= CD_PI_STEPPED;
        if (in_deadband_) f |= CD_DEADBAND;
        if (slew_blocked) f |= CD_SLEW_BLOCKED;
        if (diag_closed && pi_.last_sat_hi()) f |= CD_SAT_HI;
        if (diag_closed && pi_.last_sat_lo()) f |= CD_SAT_LO;
        if (diag_stepped && pi_.last_integrated()) f |= CD_INTEGRATED;
        if (diag_standstill) f |= CD_STANDSTILL_WAIT;
        if (ff_clipped || demand_raw != demand) f |= CD_DEMAND_CLIPPED;
        g.flags = f;
    }
    out.duty_pct = duty;
    out.driver_enable = (mode_ != DriveMode::IDLE);   // IDLE = coast
    return out;
}

}  // namespace torqva
