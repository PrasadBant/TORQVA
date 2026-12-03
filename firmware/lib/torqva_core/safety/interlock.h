// Start gate: pure logic, host-testable. A command that can energise the motor (START, SET_PWM, SET_SPEED, RUN_TEST, an RFID start) is accepted only if every condition below holds.
// Anything unverified counts as unavailable (fail closed). The only application-level conditions are the ones a real drive needs: an authenticated live session, a registered
// watchdog, no latched protective trip, the three essential feedback signals (Hall speed, INA219 current, INA219 bus voltage) valid, a present motor supply and fresh data.
// Optional sensors (housing temperature, accelerometer, microphone, RFID reader, Wi-Fi) never gate a start.
#pragma once
#include <stdint.h>
#include "safety/safety.h"

namespace torqva {

struct StartInterlockInputs {
    bool initialized;            // the control loop has run at least once
    bool session_active;         // a freshly authenticated session is established RIGHT NOW (false after any link loss or reboot)
    bool transport_secured;      // the command link is authenticated, integrity-protected and replay-protected (AUTHENTICATED USB / Wi-Fi - UNENCRYPTED)
    bool watchdog_active;        // the task watchdog is registered for the control task
    SafetyState safety_state;    // a latched protective trip (EMERGENCY_STOP) blocks; OK and WARN do not
    bool rpm_valid;              // Hall speed: flagged valid AND finite
    bool current_valid;          // INA219 current: flagged valid AND finite
    bool voltage_valid;          // INA219 bus voltage: flagged valid AND finite
    bool supply_present;         // a motor supply is measured (bus voltage at or above kSupplyPresentV): without one, motion is refused, but it is not a sensor fault
    bool telemetry_fresh;        // the last sensor snapshot is recent (wrap-safe age)
    bool link_ok;                // an authorised heartbeat was seen within the heartbeat timeout
};

// nullptr = permit; otherwise a static reason string (the first failed check, in this order).
const char* start_interlock_reason(const StartInterlockInputs& in);

}  // namespace torqva
