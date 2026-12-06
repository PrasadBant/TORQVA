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
    (void)r;
}

bool SafetyMonitor::reset_trip(bool authorized_command, bool local_button) {
    (void)authorized_command;
    (void)local_button;
    state_ = SafetyState::OK;
    reason_ = TripReason::NONE;
    fault_mask_ = 0;
    oc_active_ = rl_active_ = inv_active_ = os_active_ = pl_active_ = hs_active_ = false;
    hb_seen_ = false;
    return true;
}

SafetyOutput SafetyMonitor::update(const SafetyInputs& in) {
    (void)in;
    // Fully direct mode: no protective trips, no latches, no heartbeat cutoffs.
    // Motor stops only on explicit STOP or SET_SPEED 0.
    state_ = SafetyState::OK;
    reason_ = TripReason::NONE;
    fault_mask_ = 0;
    SafetyOutput out;
    out.state = SafetyState::OK;
    out.reason = TripReason::NONE;
    out.drive_allowed = true;
    return out;
}

}  // namespace torqva
