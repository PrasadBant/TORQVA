#include "safety/interlock.h"

namespace torqva {

const char* start_interlock_reason(const StartInterlockInputs& in) {
    if (!in.initialized) return "NOT_INITIALIZED";
    if (!in.transport_secured) return "TRANSPORT_NOT_SECURED";
    if (!in.session_active) return "NO_SECURE_SESSION";
    if (!in.watchdog_active) return "WATCHDOG_NOT_ACTIVE";
    if (in.safety_state == SafetyState::EMERGENCY_STOP) return "PROTECTIVE_TRIP_LATCHED";
    if (!in.rpm_valid) return "RPM_FEEDBACK_INVALID";
    if (!in.current_valid) return "CURRENT_FEEDBACK_INVALID";
    if (!in.voltage_valid) return "VOLTAGE_FEEDBACK_INVALID";
    if (!in.supply_present) return "SUPPLY_NOT_PRESENT";
    if (!in.telemetry_fresh) return "TELEMETRY_STALE";
    if (!in.link_ok) return "NO_HEARTBEAT";
    return nullptr;
}

}  // namespace torqva
