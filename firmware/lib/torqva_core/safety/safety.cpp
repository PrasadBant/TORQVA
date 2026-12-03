#include "safety/safety.h"

namespace torqva {

const char* trip_reason_name(TripReason r) {
    switch (r) {
        case TripReason::NONE: return "NONE";
        case TripReason::OVER_CURRENT_SUSTAINED: return "OVER_CURRENT_SUSTAINED";
        case TripReason::OVER_CURRENT_INSTANT: return "OVER_CURRENT_INSTANT";
        case TripReason::TEMP_STOP: return "TEMP_STOP";
        case TripReason::VIBRATION: return "VIBRATION";
        case TripReason::RPM_LOSS: return "RPM_LOSS";
        case TripReason::VOLTAGE_LOW: return "VOLTAGE_LOW";
        case TripReason::VOLTAGE_HIGH: return "VOLTAGE_HIGH";
        case TripReason::HEARTBEAT_LOST: return "HEARTBEAT_LOST";
        case TripReason::SENSOR_INVALID: return "SENSOR_INVALID";
        case TripReason::RESET_FAULT: return "RESET_FAULT";
        case TripReason::OUTPUT_INIT_FAULT: return "OUTPUT_INIT_FAULT";
        case TripReason::OVERSPEED: return "OVERSPEED";
        case TripReason::MOTOR_POWER_LOST: return "MOTOR_POWER_LOST";
        case TripReason::TEMP_SENSOR_LOST: return "TEMP_SENSOR_LOST";
    }
    return "UNKNOWN";
}

SafetyMonitor::SafetyMonitor(const Limits& l)
    : lim_(l), state_(SafetyState::OK), reason_(TripReason::NONE), fault_mask_(0),
      oc_active_(false), oc_start_(0), rl_active_(false), rl_start_(0),
      inv_active_(false), inv_start_(0), os_active_(false), os_start_(0), last_hb_ms_(0), hb_seen_(false) {}

void SafetyMonitor::trip(TripReason r) {
    fault_mask_ |= trip_bit(r);                      // record every cause, even when a first cause is already latched
    if (state_ != SafetyState::EMERGENCY_STOP) {   // keep the FIRST cause
        state_ = SafetyState::EMERGENCY_STOP;
        reason_ = r;
    }
}

bool SafetyMonitor::reset_trip(bool authorized_command, bool local_button) {
    if (state_ != SafetyState::EMERGENCY_STOP) return true;
    if (!authorized_command || !local_button) return false;
    state_ = SafetyState::OK;
    reason_ = TripReason::NONE;
    fault_mask_ = 0;
    oc_active_ = rl_active_ = inv_active_ = os_active_ = pl_active_ = hs_active_ = false;
    hb_seen_ = false;          // heartbeat must be re-established after a reset
    return true;
}

SafetyOutput SafetyMonitor::update(const SafetyInputs& in) {
    const uint32_t now = in.now_ms;
    const bool current_ok = in.current_valid && finite_f(in.current_a);
    const bool voltage_ok = in.voltage_valid && finite_f(in.voltage_v);
    const bool housing_ok = in.housing_valid && finite_f(in.housing_c);
    const bool rpm_ok = in.rpm_valid && finite_f(in.rpm);
    const bool vib_ok = in.vib_valid && finite_f(in.vib_rms_g);

    if (state_ != SafetyState::EMERGENCY_STOP) {
        state_ = SafetyState::OK;

        // Driving = the controller is engaged or any duty is applied (SET_PWM 0 keeps it engaged at zero duty).
        const bool driving = in.drive_active || in.duty_pct > 0.0f;

        // Essential feedback: shaft speed (Hall), current and bus voltage (INA219). Without any of them the drive cannot be run safely.
        // While IDLE a missing signal is only a WARNING (cleared automatically when the signal returns); START itself is refused until all three are valid. While DRIVING, losing one
        // for the debounce time stops the drive and latches SENSOR_INVALID. The housing temperature is NOT essential: its loss is a recoverable warning, never a latch
        // (the over-temperature trip below still applies whenever the probe reads).
        const bool essential_invalid = !current_ok || !voltage_ok || !rpm_ok;
        if (essential_invalid && !driving) {
            inv_active_ = false;
            state_ = SafetyState::WARN;
        } else if (essential_invalid) {
            if (!inv_active_) { inv_active_ = true; inv_start_ = now; only_rpm_since_inv_ = true; }
            const bool only_rpm = current_ok && voltage_ok && !rpm_ok;
            if (!only_rpm) only_rpm_since_inv_ = false;
            const uint32_t need = only_rpm_since_inv_ ? (lim_.sensor_invalid_ms > kRpmInvalidMs ? lim_.sensor_invalid_ms : kRpmInvalidMs) : lim_.sensor_invalid_ms;
            if ((uint32_t)(now - inv_start_) >= need) trip(TripReason::SENSOR_INVALID);
        } else {
            inv_active_ = false;
        }
        if (!housing_ok) state_ = SafetyState::WARN;
        // Thermal backstop: only while driving, and only after the probe has been invalid CONTINUOUSLY for kHousingLostMs. Idle: stays an auto-clearing WARN.
        if (!housing_ok && driving) {
            if (!hs_active_) { hs_active_ = true; hs_start_ = now; }
            if ((uint32_t)(now - hs_start_) >= kHousingLostMs) trip(TripReason::TEMP_SENSOR_LOST);
        } else {
            hs_active_ = false;
        }

        // Motor supply lost while driving: stop and latch, so the motor can never restart by itself when the power returns. An absent supply while IDLE is not a fault.
        if (voltage_ok && in.voltage_v < kSupplyPresentV && driving) {
            if (!pl_active_) { pl_active_ = true; pl_start_ = now; }
            if ((uint32_t)(now - pl_start_) >= kPowerLossMs) trip(TripReason::MOTOR_POWER_LOST);
        } else {
            pl_active_ = false;
        }

        // Current
        if (current_ok) {
            if (in.current_a > lim_.current_inst_a) trip(TripReason::OVER_CURRENT_INSTANT);
            if (in.current_a > lim_.current_stop_a) {
                if (!oc_active_) { oc_active_ = true; oc_start_ = now; }
                if ((uint32_t)(now - oc_start_) >= lim_.current_stop_ms) trip(TripReason::OVER_CURRENT_SUSTAINED);
            } else {
                oc_active_ = false;
            }
        }

        // Voltage
        if (voltage_ok) {
            // Low bus voltage trips only while the drive is engaged. With the drive idle nothing can move: a supply that is absent, ramping up or deliberately turned down is a self-clearing
            // warning (start is refused by the interlock), never a latched fault that needs a manual reset.
            if (in.voltage_v < lim_.volt_min_v) { if (driving) trip(TripReason::VOLTAGE_LOW); else if (in.voltage_v >= kSupplyPresentV) state_ = SafetyState::WARN; }
            if (in.voltage_v > lim_.volt_max_v) trip(TripReason::VOLTAGE_HIGH);
        }

        // Temperature
        if (housing_ok) {
            if (in.housing_c > lim_.temp_stop_c) trip(TripReason::TEMP_STOP);
            else if (in.housing_c > lim_.temp_warn_c) state_ = SafetyState::WARN;
        }

        // Vibration (only once the human has commissioned a limit)
        if (lim_.vib_rms_stop_g > 0.0f && vib_ok && in.vib_rms_g > lim_.vib_rms_stop_g)
            trip(TripReason::VIBRATION);

        // Overspeed: MEASURED rpm above the approved ceiling. Independent of the requested speed, of the PWM command and of whether the drive is believed to be running.
        {
            const float base = lim_.max_rpm > 0.0f ? lim_.max_rpm : kOverspeedFallbackRpm;
            if (rpm_ok && in.rpm > base * kOverspeedFactor) {
                if (!os_active_) { os_active_ = true; os_start_ = now; }
                if ((uint32_t)(now - os_start_) >= kOverspeedMs) trip(TripReason::OVERSPEED);
            } else {
                os_active_ = false;
            }
        }

        // RPM loss: driving but no hall pulses
        if (in.duty_pct > lim_.rpm_loss_duty_pct && !in.rpm_pulse_seen_recently) {
            if (!rl_active_) { rl_active_ = true; rl_start_ = now; }
            if ((uint32_t)(now - rl_start_) >= lim_.rpm_loss_ms) trip(TripReason::RPM_LOSS);
        } else {
            rl_active_ = false;
        }

        // Heartbeat (Hardware-control mode only). Timer starts at first update after enable/reset.
        // The dead-man applies while the motor is being driven: if the host goes quiet the motor stops and the fault latches. An idle device is not driving anything, so a quiet host (not yet
        // connected, restarted, unplugged) is not a fault there (otherwise every boot would latch HEARTBEAT_LOST before the authenticated session can start); START itself is refused
        // without a recent heartbeat (NO_HEARTBEAT), so nothing can start without a live host.
        if (in.hardware_control_mode && driving) {
            if (!hb_seen_) { hb_seen_ = true; last_hb_ms_ = now; }
            const int32_t dt = (int32_t)(now - last_hb_ms_);
            if (lim_.heartbeat_timeout_ms > 0 && dt >= (int32_t)lim_.heartbeat_timeout_ms) trip(TripReason::HEARTBEAT_LOST);
        }
    }

    SafetyOutput out;
    out.state = state_;
    out.reason = reason_;
    out.drive_allowed = (state_ != SafetyState::EMERGENCY_STOP);
    return out;
}

}  // namespace torqva
