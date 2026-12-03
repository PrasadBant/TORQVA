// Device safety monitor: pure logic, no Arduino dependencies, host-testable.
// Fail-safe: any trip latches until reset_trip(authorized, local_button).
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

enum class SafetyState : uint8_t { OK = 0, WARN = 1, EMERGENCY_STOP = 2 };

enum class TripReason : uint8_t {
    NONE = 0, OVER_CURRENT_SUSTAINED, OVER_CURRENT_INSTANT, TEMP_STOP, TEMP_RISE,
    VIBRATION, RPM_LOSS, VOLTAGE_LOW, VOLTAGE_HIGH, HEARTBEAT_LOST, SENSOR_INVALID,
    EXTERNAL_ESTOP,
    RESET_FAULT,             // the controller restarted because of a watchdog, brown-out or panic: latched until an intentional reset
    OUTPUT_INIT_FAULT,       // the motor-driver PWM could not be initialised: the driver stays disabled and the fault is latched
    OVERSPEED                // MEASURED shaft speed above kOverspeedFactor x the approved max_rpm, independent of the requested speed and of PWM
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
    float ambient_c;      bool ambient_valid;
    float rpm;            bool rpm_valid;
    bool  rpm_pulse_seen_recently;   // any hall pulse within rpm_loss_ms
    float vib_rms_g;      bool vib_valid;
    float duty_pct;                  // currently applied duty
    bool  hardware_control_mode;     // heartbeat only enforced in this mode
    bool  external_estop_active;     // sensed from relay/E-stop feedback if wired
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
    bool crit_seen_ok_;          // all critical signals have been valid at least once since power-up
    uint32_t last_hb_ms_; bool hb_seen_;
};

}  // namespace torqva
