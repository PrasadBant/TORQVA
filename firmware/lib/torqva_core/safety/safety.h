// Device safety monitor: pure logic, no Arduino dependencies, host-testable.
// Fail-safe: any protective trip latches until reset_trip(authorized, local_button); it never clears by itself and the drive never restarts by itself.
#pragma once
#include <stdint.h>
#include "safety/torqva_limits.h"

namespace torqva {

// A bus voltage below this is 'no motor supply connected/switched on' (a valid measurement of an absent supply), not a sensor fault. It is NOT an approved limit.
static const float kSupplyPresentV = 1.0f;

// Measured-speed protection. The trip speed is kOverspeedFactor x the approved max_rpm (3000 -> 3600 rpm, the figure the backend already reports as overspeed_protect_rpm), or the same
// factor on kOverspeedFallbackRpm while max_rpm is still 0 (not commissioned), so an uncommissioned board is protected too. It is NOT a motor datasheet rating (not verified); it is
// derived from the operator-approved speed. A reading must stay above it for kOverspeedMs, so a single glitched Hall interval cannot trip. Readings the Hall channel itself calls
// invalid are never used.
static const float kOverspeedFactor = 1.2f;
static const float kOverspeedFallbackRpm = 3000.0f;
static const uint32_t kOverspeedMs = 100;
// Hall-only invalidity is debounced longer than the other critical signals: one noisy 100 ms Hall window makes the speed "unavailable" for the qualifier's
// 1000 ms hold (kHallNoiseHoldMs), which by itself must not latch SENSOR_INVALID while current, voltage and temperature are valid. Persistent noise re-extends the
// hold and still trips after this time; a dead sensor while driving is also caught by RPM_LOSS. Electrical and thermal signals keep sensor_invalid_ms.
static const uint32_t kRpmInvalidMs = 1500;
// Motor supply lost while driving: the bus voltage must stay below kSupplyPresentV this long (on top of the 3-sample median in main.cpp) before the drive is stopped and latched.
static const uint32_t kPowerLossMs = 50;
// Thermal backstop: the housing probe is not essential for a START, but a drive that runs this long with no valid housing reading is stopped and latched (TEMP_SENSOR_LOST).
static const uint32_t kHousingLostMs = 30000;

enum class SafetyState : uint8_t { OK = 0, WARN = 1, EMERGENCY_STOP = 2 };

enum class TripReason : uint8_t {
    // Numeric values are part of the wire (the "fm" fault mask carries trip_bit(reason)): they never change. Value 4 (was TEMP_RISE, needed the removed ambient probe) and
    // value 11 (was EXTERNAL_ESTOP, no such input exists) are RETIRED: never emitted, never reused.
    NONE = 0, OVER_CURRENT_SUSTAINED = 1, OVER_CURRENT_INSTANT = 2, TEMP_STOP = 3,
    VIBRATION = 5, RPM_LOSS = 6, VOLTAGE_LOW = 7, VOLTAGE_HIGH = 8, HEARTBEAT_LOST = 9, SENSOR_INVALID = 10,
    RESET_FAULT = 12,        // the controller restarted because of a watchdog, brown-out or panic: latched until an intentional reset
    OUTPUT_INIT_FAULT = 13,  // the motor-driver PWM could not be initialised: the driver stays disabled and the fault is latched
    OVERSPEED = 14,          // MEASURED shaft speed above kOverspeedFactor x the approved max_rpm, independent of the requested speed and of PWM
    TEMP_SENSOR_LOST = 16,   // the housing probe stayed invalid for kHousingLostMs while the drive was engaged (thermal protection blind): stop and latch
    MOTOR_POWER_LOST = 15    // the bus voltage fell below kSupplyPresentV while the motor was being driven: the drive is stopped and stays latched when power returns
};

const char* trip_reason_name(TripReason r);

// A NaN or infinite reading compares false against every limit; it must never be treated as a healthy value.
inline bool finite_f(float x) { return x == x && x <= 3.0e38f && x >= -3.0e38f; }

inline uint32_t trip_bit(TripReason r) { return 1u << (uint8_t)r; }

struct SafetyInputs {
    uint32_t now_ms;
    float current_a;      bool current_valid;
    float voltage_v;      bool voltage_valid;
    float housing_c;      bool housing_valid;
    float rpm;            bool rpm_valid;
    bool  rpm_pulse_seen_recently;   // any hall pulse within rpm_loss_ms
    float vib_rms_g;      bool vib_valid;
    float duty_pct;                  // currently applied duty
    bool  drive_active;              // the drive controller is engaged (any mode but IDLE), even at zero duty (SET_PWM 0 keeps it engaged)
    bool  hardware_control_mode;     // heartbeat only enforced in this mode
};

struct SafetyOutput {
    SafetyState state;
    TripReason reason;
    bool drive_allowed;   // false -> firmware must disable driver (EN low, relay off, coast)
};

class SafetyMonitor {
public:
    explicit SafetyMonitor(const Limits& l);
    // Call at >= 100 Hz. Never blocks.
    SafetyOutput update(const SafetyInputs& in);
    void heartbeat(uint32_t now_ms) { last_hb_ms_ = now_ms; hb_seen_ = true; }
    // The host session ended (disconnect, expiry, replaced) and the drive is stopped: the dead-man timer restarts when the next session begins heartbeating. Never clears a trip.
    void forget_heartbeat() { hb_seen_ = false; }
    // Reset needs BOTH an authorized command and the local button press.
    bool reset_trip(bool authorized_command, bool local_button);
    // Latch a fault detected outside update() (e.g. the reason for the last reset). Same latch, same intentional-reset requirement.
    void latch_external(TripReason r) { trip(r); }
    SafetyState state() const { return state_; }
    TripReason reason() const { return reason_; }
    // Every distinct condition that tripped since the last reset (reason() keeps only the FIRST cause). Bit = trip_bit(TripReason).
    uint32_t fault_mask() const { return fault_mask_; }
    const Limits& limits() const { return lim_; }
    // Replaces limits. Caller must have human approval; learning code must not call this.
    void set_limits(const Limits& l) { lim_ = l; }

private:
    void trip(TripReason r);
    Limits lim_;
    SafetyState state_;
    TripReason reason_;
    uint32_t fault_mask_;
    bool oc_active_; uint32_t oc_start_;
    bool rl_active_; uint32_t rl_start_;
    bool inv_active_; uint32_t inv_start_;
    bool os_active_; uint32_t os_start_;
    bool only_rpm_since_inv_ = true;   // the current invalid episode has involved ONLY the Hall speed so far
    bool hs_active_ = false; uint32_t hs_start_ = 0;   // housing-probe-lost debounce (driving only)
    bool pl_active_ = false; uint32_t pl_start_ = 0;   // motor-supply-loss debounce
    uint32_t last_hb_ms_; bool hb_seen_;
};

}  // namespace torqva
