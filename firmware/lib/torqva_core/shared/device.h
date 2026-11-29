// Device: composes safety monitor, drive controller, command validator and test executor behind a
// hardware-agnostic interface. main.cpp (real hardware) and SimPlant (simulation) both talk to this
// through HalIn / HalOut only, so the exact same logic is exercised in host tests.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "safety/torqva_limits.h"
#include "safety/safety.h"
#include "control/control.h"
#include "control/commands.h"
#include "control/testexec.h"
#include "communication/protocol.h"
#include "safety/interlock.h"
#include "communication/auth.h"
#include "safety/runtime_config.h"
#include "communication/ota.h"
#include "communication/wifi_trial.h"

namespace torqva {

struct DeviceConfig {
    const char* fw_version;
    const char* wiring_id;
    const char* mode;            // "SIM" | "HW"
    char key[32];                // shared secret expected in command field "k"
    bool control_enabled;        // false: motor commands rejected (default on real hardware until Phase 8)
    float kp, ki;
    // Start interlocks (see interlock.h). Zero-initialised = STRICT: motor-energising commands are refused until a human approves the limits and an
    // independent E-stop input is wired and declared. Only host simulation (SimPlant / fitl / tests) sets relaxed_interlocks.
    bool limits_approved;
    bool estop_input_wired;
    const char* device_id;       // optional identity echoed in every acknowledgement ("dev"); the backend can require it. NOT a secret and NOT authentication by itself
    bool accel_supported;        // an ADXL345 is read by this build: "accel" frames are emitted (ok=0 when the reading is invalid). False in host simulation: no frames, nothing invented
    bool transport_secured;      // declared by the deployment: the command link is an AUTHENTICATED USB link (per-device key, HMAC, replay protection, expiry). NOT encrypted. Valid only for a direct USB link to a local PC. (was: the serial/TCP protocol itself has a plaintext shared key and no challenge, so this stays false until a secured channel exists
    bool relaxed_interlocks;
    bool direct_mode;            // true: zero blockers, zero interlocks, zero E-stop latches or trip cuts
    // Authenticated session (auth.h). auth_enabled = a per-device key was provisioned. Without it no session can exist and motion commands are refused (NO_SECURE_SESSION).
    bool auth_enabled;
    uint8_t auth_key[32];
    uint32_t (*rand32)();
    uint32_t auth_max_ttl_ms;    // 0 = 600000
    // Called after a runtime configuration was authenticated, validated and applied (the target stores it for audit; it is NEVER trusted on its own after a reboot). May be null.
    void (*persist_cfg)(const RuntimeLimits&);
    // Over-the-air update (ota.h). ota_capable is decided by the platform at boot (OTA partitions, signing key compiled in, Wi-Fi / base URL / CA provisioned);
    // ota_why says why not. Zero-initialised = not capable: every "ota" request is refused with OTA_NOT_CONFIGURED.
    bool ota_capable;
    const char* ota_why;
    // OTA LED bench profile (platformio env:esp32s3_ota_led_*): a board with NO motor hardware and motor control compiled out. Its update eligibility
    // replaces the measured-standstill checks (Hall speed, motor supply) with "motion is impossible in this build", and it reports profile
    // "ota_led_bench" in ota_info. Zero-initialised = false = the production checks. Never set together with control_enabled (refused: BENCH_PROFILE_INVALID).
    bool ota_led_bench;
    void (*on_sys_cmd)(const char* cmd, void* ctx);
    void (*on_wifi_cfg)(const char* ssid, const char* pass, const char* base, void* ctx);
    void* sys_ctx;
    // Staged Wi-Fi network changes (wifi_trial.h). wifi_stage_supported is set by a platform that implements all three hooks; zero-initialised = frames refused (WIFI_STAGE_UNSUPPORTED).
    // on_wifi_stage tries a NEW network without overwriting the working one; on_wifi_commit makes the network being tried permanent (false: no trial active);
    // on_wifi_scan starts an asynchronous scan whose results the platform emits itself (false: busy or unsupported). All three need the authenticated session.
    bool wifi_stage_supported;
    bool (*on_wifi_stage)(const char* ssid, const char* pass, const char* base, uint32_t trial_s, void* ctx);
    bool (*on_wifi_commit)(void* ctx);
    bool (*on_wifi_scan)(void* ctx);
};

// Sensor / input snapshot supplied by the platform (real HAL or SimPlant).
struct HalIn {
    uint32_t now_ms;
    float current_a;  bool current_valid;
    float voltage_v;  bool voltage_valid;
    float housing_c;  bool housing_valid;
    float ambient_c;  bool ambient_valid;
    float rpm;        bool rpm_valid;
    bool  pulse_recent;
    float vib_rms_g;  bool vib_valid;
    float acc_x_g, acc_y_g, acc_z_g, acc_mag_g;   // raw acceleration per axis and total magnitude (gravity included; NOT vibration RMS)
    bool  acc_valid;
    bool  button_pressed;        // local acknowledge button, level
    bool  external_estop;        // sensed E-stop / relay feedback if wired
    uint8_t estop_state;         // reported only: 0 not monitored, 1 asserted (pressed / open circuit), 2 released (circuit healthy), 3 unknown (not yet read / debounce)
};

// Actuator demands for the platform to apply. Fail-safe values are all-off.
struct HalOut {
    bool driver_enable;          // BTS7960 R_EN/L_EN
    float duty_pct;              // RPWM
    bool relay_on;               // motor power relay
};

class Device {
public:
    Device(const Limits& l, const DeviceConfig& c);

    // Feed one received line (no trailing newline). Never blocks. Responses are queued.
    void on_line(const char* line, uint32_t now_ms);
    // Run one control/safety cycle. Call at >= 100 Hz.
    HalOut step(const HalIn& in);
    // Pop one queued output line. Returns false when empty.
    bool pop_line(char* buf, size_t n);

    const SafetyMonitor& safety() const { return safety_; }
    const DriveController& drive() const { return drive_; }
    const TestExecutor& tests() const { return tests_; }
    // The platform tells the device whether the task watchdog is actually registered for the control task (strict mode refuses to start otherwise).
    void set_watchdog_active(bool v) { watchdog_active_ = v; }
    // The transport layer calls this ONLY after an authenticated handshake succeeded, and with false on any loss/expiry of that session. Losing a session while the
    // motor is energised stops it (like a STOP), so a dropped or hijacked link cannot leave motion running. Never true after construction (a reboot has no session).
    void set_secure_session(bool v);
    bool secure_session() const { return session_active_; }
    // Runtime limits. restore_runtime_limits() loads a STORED configuration so the safety trips use the approved numbers, but does NOT approve motion: only an authenticated cfg message
    // received in this boot does (cfg_version() > 0).
    void restore_runtime_limits(const RuntimeLimits& r);
    uint16_t cfg_version() const { return cfg_runtime_valid_ ? cfg_ver_ : 0; }
    const Limits& limits() const { return lim_; }
    // Begin a session bound to a session id issued by the authenticated transport (up to 32 chars, non-empty). Every non-STOP command must then carry the same "sid";
    // commands for an earlier session id are rejected (WRONG_SESSION). Replaces any previous session. The transport calls this only after its handshake.
    bool begin_session(const char* sid);
    // Snapshot for the local display (OLED): last sensor values, validity and safety state. Read-only; never used for any decision.
    struct DisplayInfo {
        float rpm, current_a, voltage_v, housing_c, acc_mag_g;
        bool rpm_valid, current_valid, voltage_valid, housing_valid, acc_valid, have_data;
        SafetyState state; TripReason reason; const char* start_block; const char* drive;
    };
    void display_info(DisplayInfo* d, uint32_t now_ms) const;
    // Latch a fault detected before the control loop starts (reset reason). Cleared only by the normal intentional reset (authorised RESET_ESTOP + local button).
    void latch_boot_fault(TripReason r) { safety_.latch_external(r); }
    // Whether a motor-energising command would currently be permitted, and if not why (static string). Same logic the command path uses.
    const char* start_blocked_reason(uint32_t now_ms) const;
    // Only for host-side simulation/commissioning code, not reachable over the wire.
    void set_limits(const Limits& l);

    // ---- over-the-air update (ota.h). The Device authorises a request and refuses motion while it runs; the platform's OTA task does the transfer.
    // Why an update may not start now (static string), nullptr = eligible. Never relaxes anything: a latched trip, any drive demand, an unverified or turning
    // shaft, an unverified or present motor supply all refuse (an unavailable reading is never taken as zero).
    const char* ota_block_reason(uint32_t now_ms) const;
    // The OTA task takes the authorised request (once). False when there is none.
    bool take_ota_request(OtaRequest* out);
    // Progress reported by the OTA task; queued as an "ota" line. A terminal FAILED ends the update and lifts the motion refusal.
    void ota_progress(const OtaProgress& p);
    bool ota_active() const { return ota_active_; }
    // Facts the first-boot self-test reads (the commanded outputs are the only thing apply() writes, so they are the state of the driver pins).
    bool outputs_off() const { return !last_out_.driver_enable && last_out_.duty_pct == 0.0f && !last_out_.relay_on; }
    bool watchdog_active() const { return watchdog_active_; }
    uint8_t estop_state() const { return have_in_ ? last_in_.estop_state : (uint8_t)3; }
    // Facts about this boot, set once by the platform (reported in "ota_info").
    void set_ota_boot(const char* running, uint32_t inactive_size, bool pending_verify, const char* last_result, const char* last_ver);
    // The first-boot self-test outcome (pending_verify cleared on CONFIRMED).
    void ota_boot_result(OtaState s, const char* why);
    // Reported in the periodic "wifi_state" frame (only when wifi_stage_supported): whether a staged network is being tried, seconds left, and the committed network name.
    void set_wifi_state(bool trial, uint32_t left_s, const char* active_ssid);

private:
    void queue_line(const char* s, size_t len);
    void queue_ack(const Ack& a);
    void emit_frames(const HalIn& in);
    // Returns nullptr on success, else a static reason the execution layer refused the (already validated) command.
    void cancel_test_for_manual_command();
    const char* execute(const Command& c, uint32_t now_ms);
    CommandContext ctx() const;

    DeviceConfig cfg_;
    Limits lim_;
    SafetyMonitor safety_;
    DriveController drive_;
    CommandValidator validator_;
    TestExecutor tests_;
    SessionAuth auth_;
    bool cfg_runtime_valid_; uint16_t cfg_ver_;
    void handle_cfg(const char* line, uint32_t now_ms);
    void handle_ota(const char* line, uint32_t now_ms);
    bool ota_active_, ota_has_req_, ota_pending_verify_;
    OtaRequest ota_req_;
    const char* ota_running_; uint32_t ota_psz_; const char* ota_last_; const char* ota_last_ver_;
    uint32_t last_ota_info_ms_;
    uint32_t last_wifi_state_ms_;
    bool wifi_trial_; uint32_t wifi_left_s_; char wifi_act_[36];
    void handle_wifi_frame(const char* ty, const char* line, uint32_t now_ms);

    HalIn last_in_; bool have_in_; bool watchdog_active_; bool session_active_; char session_sid_[33];
    uint32_t last_step_ms_; bool stepped_;
    uint32_t last_hb_ms_; bool hb_seen_;
    uint32_t seq_;
    uint32_t last_fast_ms_, last_slow_ms_, last_status_ms_, last_accel_ms_;
    SafetyState last_state_; TripReason last_reason_;
    uint32_t test_cmd_id_; bool test_cmd_valid_;
    const char* stop_reason_ = "NONE";
    uint32_t reset_cmd_id_; bool reset_pending_; uint32_t reset_deadline_ms_;
    HalOut last_out_;
    float last_dt_s_;

    static const int kQ = 24;
    static const int kLine = 288;
    char q_[kQ][kLine];
    int q_head_, q_tail_, q_count_;
    uint32_t dropped_;
};

}  // namespace torqva
