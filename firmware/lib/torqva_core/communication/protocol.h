// JSON-lines wire protocol (device <-> host). Minimal, allocation-free, host-testable.
// Commands are flat JSON objects; frames are flat JSON objects. One object per line.
//
// Command:  {"id":7,"type":"SET_SPEED","p":1500,"p2":0,"p3":0,"ttl":5000,"age":0,"seq":12,"k":"key"}
// Ack:      {"t":"ack","id":7,"status":"ACCEPTED","reason":"OK"}
// Frames:   t = fast | slow | status   (each has seq, ts)
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "control/commands.h"
#include "safety/safety.h"

namespace torqva {

struct ParsedCommand {
    Command cmd;
    char key[32];
    char mac[33];     // "m": hex HMAC of the command (authenticated sessions); empty if absent
    char sid[33];     // session id the command claims to belong to ("" if absent); checked against the live session by Device::on_line
};

// Returns nullptr on success, else a static error string. Never reads past the NUL terminator.
const char* parse_command(const char* line, ParsedCommand* out);

const char* cmd_type_name(CmdType t);
const char* ack_status_name(AckStatus s);

// Encoders return the number of bytes written (excluding NUL), or 0 if the buffer was too small.
// dev: optional device identity echoed as "dev" so the receiver can bind the acknowledgement to ONE device (nullptr or "" omits it).
size_t encode_ack(char* buf, size_t n, const Ack& a, const char* dev = nullptr, const char* sid = nullptr);

enum SignalBits : uint8_t {
    Q_CURRENT = 1 << 0, Q_VOLTAGE = 1 << 1, Q_HOUSING = 1 << 2,
    /* bit 3 retired (was the ambient probe) */ Q_RPM = 1 << 4, Q_VIB = 1 << 5
};

struct FastFrame {
    uint32_t seq, ts_ms;
    float rpm, setpoint_rpm, duty_pct, bus_v, current_a, power_w;
    uint8_t quality;      // SignalBits: bit set = VALID
    float target_duty_pct, ramp_up, ramp_down;
    const char* stop_reason;
};
// Controller + Hall diagnostics (additive frame "ctl", 5 Hz). Observation only: nothing in the control or safety path reads it.
// rr = RPM from the latest 1/median(3 periods) before smoothing, rw = counts-over-window RPM (unbiased), rf = smoothed RPM, which is the value the controller consumes.
struct CtlFrame {
    uint32_t seq, ts_ms;
    uint32_t per_us[3];              // last three accepted raw Hall periods (oldest slot first as stored)
    uint32_t hall_acc, hall_rej, hall_rej_recheck, hall_age_ms;
    float rpm_raw, rpm_win, rpm_filt, target_rpm;
    float ff_pct, p_pct, i_pct, pi_dt_s, req_pct, applied_pct, vcomp;
    uint16_t flags;                  // ControlDiagFlags
    uint32_t pi_steps, pulse_flags;
    uint32_t loop_exec_us_max, loop_period_us_max;
    float rpm_min, rpm_max;          // min/max of the consumed RPM over the frame window (100 Hz samples)
};
// Effective configuration and image identity ("cfgx", every 5 s and on request of nothing: purely periodic).
struct CfgxFrame {
    uint32_t seq, ts_ms;
    const char* elf_sha;             // hex prefix of the running image's ELF SHA-256 (esp_app_desc), "" on host
    const char* build;               // __DATE__ __TIME__
    const char* src_hash;            // source fingerprint stamped at build time
    float kp, ki, max_rpm, max_duty, volt_min, volt_max, ramp_up, ramp_down;
    float deadband, deadband_hyst, v_nom, trim;
    uint8_t ff_enabled, pulse_gated, ff_count, nvs_restored, non_latching, ff_20v_enabled, active_vprof;
};
struct SlowFrame {
    uint32_t seq, ts_ms;
    float housing_c;
    uint8_t quality;
};
struct StatusFrame {
    uint32_t seq, ts_ms;
    const char* fw_version;
    const char* wiring_id;
    uint16_t limits_version;
    SafetyState state;
    TripReason reason;
    const char* mode;     // "SIM" or "HW"
    const char* drive;    // IDLE / OPEN_LOOP / CLOSED_LOOP
    bool control_enabled;
    uint32_t heartbeat_age_ms;
    uint8_t test_id;      // 0 = none
    // Added in wire protocol 1 (backend bridge): who is talking, and why motion is or is not currently permitted.
    const char* device_id;   // configured identity ("" if none); a label, not authentication
    const char* start_block; // the FIRST failed start interlock (static string) or "" when a motor-energising command would currently be permitted
    uint32_t fault_mask;     // every distinct trip cause since the last reset (bit = 1 << TripReason)
    uint16_t cfg_version;    // runtime limits accepted in THIS boot over the authenticated session (0 = none: motion is refused)
    uint8_t estop_state;     // wire field "es" kept for compatibility: always 0 (no E-stop input exists)
    bool extended_mode;      // wire field "opm": "EXTENDED" or "REGULAR"
};

static const unsigned kWireProtocol = 1;

// Raw acceleration (g) per axis plus the magnitude of the TOTAL acceleration vector (gravity included, NOT vibration RMS). ok=false: no numbers are sent.
struct AccelFrame {
    uint32_t seq, ts_ms;
    bool ok;
    float x_g, y_g, z_g, mag_g;
};

// INMP441 acoustic feature summary (uncalibrated relative dBFS; never transmits raw audio). ok=false: no numeric features are sent.
struct AudioFrame {
    uint32_t seq, ts_ms;
    bool ok;
    uint8_t quality;             // AcousticQuality
    bool clipping;
    float rms;
    float dbfs;
    float peak;
    float crest_factor;
    float dominant_hz;
    float spectral_centroid_hz;
    float band_low_pct;
    float band_mid_pct;
    float band_high_pct;
};

// Edge Neural AI result (optional frame, only emitted by builds with the Edge AI module). Advisory telemetry: the neural anomaly score is an
// unfamiliarity measure relative to the healthy reference of the speed regime, NOT a fault probability. ok=false: no score is sent, only state/quality.
struct EdgeFrame {
    uint32_t seq, ts_ms;
    bool ok;
    uint8_t state, quality, severity, speed_bin;
    float norm_score, mse, threshold, rpm;
    uint32_t feature_us, inference_us, max_total_us, dropped, window_count, window_ts_ms;
    const char* model;           // model version, e.g. "ea-0.1.0"
    const char* feature_version; // e.g. "edge_feat_v1"
};

// Edge model identity and footprint ("edm"), every 10 s while the module runs (the per-window "edge" frame has no room left in a 320-byte line).
// ml: the compiled network passed its structural check (an "edge" frame is never ok=1 otherwise). mh: SHA-256 prefix (16 hex) of the compiled weights,
// scales, standardisation and thresholds. qz: quantization. fb: model constants in flash; rb: fixed pipeline RAM (feature workspace + arena, static/stack,
// no heap); ab: per-inference scratch. fus/ius: latest feature/inference time (us), mx: worst total since boot, n: windows processed. Timing is measured with micros().
struct EdgeModelFrame {
    uint32_t seq, ts_ms;
    bool model_loaded;
    const char* model; const char* feature_version; const char* model_hash; const char* quant;
    uint32_t flash_bytes, ram_bytes, arena_bytes, feature_us, inference_us, max_total_us, window_count;
};
size_t encode_edm(char* buf, size_t n, const EdgeModelFrame& f);

// Acoustic spectrum of the latest valid INMP441 window ("asp"), from the same 1024-point Hann FFT that produces the audio features: kAudioSpecBins groups of
// kAudioSpecGroup FFT bins starting at FFT bin kAudioSpecFirstBin. Group i covers [f1 + i*df, f1 + (i+1)*df) Hz. Each value is that band's RMS level in dB
// relative to digital full scale (integer, -120..0; uncalibrated, never dB SPL). Rate-limited; only built when DeviceConfig.audio_spec_supported.
struct AudioSpecFrame { uint32_t seq, ts_ms; float f1_hz, df_hz; uint32_t fs_hz; uint16_t nfft; int8_t db[40]; };
size_t encode_asp(char* buf, size_t n, const AudioSpecFrame& f);


// ADXL345 vibration features computed on the device from 400 Hz FIFO samples (dynamic, gravity removed). ok=false: only the quality code is sent.
// Shaft-order amplitudes are sent only when o_valid; an order outside the usable band is sent as -1 and shown as unavailable.
struct VibFrame {
    uint32_t seq, ts_ms;
    bool ok;
    uint8_t quality;             // VibQuality
    float fs_hz;                 // measured sampling rate over the window
    uint16_t samples;
    float rms_g, peak_g, crest, dom_hz, dom_g, band_low_pct, band_mid_pct, band_high_pct;
    bool o_valid;
    float shaft_hz, o1_g, o2_g, o3_g;
    uint32_t overruns;
    uint16_t gap_max_ms;
    uint32_t last_overrun_ms;
};

// Five-sensor health states + RFID reader + Wi-Fi + capability mask + nominal RPM boundary.
struct HwStateFrame {
    uint32_t seq, ts_ms;
    uint8_t sensor_states[5];    // [hall, temp, accel, current_ina, mic], 0=unknown, 1=ok, 2=fault
    uint8_t rfid_health;         // 0=unknown, 1=ok, 2=fault
    uint8_t wifi_ok;             // 0/1
    uint16_t caps_mask;          // bitmask of compiled/active v12 peripherals
    float rpm_nominal_max;       // 3000.0
};

// Structured RC522 RFID event (pseudonymized SHA-256 tag_hash, never raw UID).
struct RfidEventFrame {
    uint32_t seq, ts_ms;
    const char* event_kind;      // "TAP" | "READER_STATUS"
    uint8_t reader_health;       // 0=unknown, 1=ok, 2=fault
    uint8_t authorized;          // 0/1
    const char* tag_hash;        // 16 hex chars or ""
    const char* action;          // "STOP" | "START" | "DENIED" | "NONE"
    const char* reason;
    float target_rpm;            // >0 when action is START via closed-loop target speed
};

size_t encode_accel(char* buf, size_t n, const AccelFrame& f);
size_t encode_audio(char* buf, size_t n, const AudioFrame& f);
size_t encode_edge(char* buf, size_t n, const EdgeFrame& f);
// Compact spectrum of the latest valid vibration window: kVibSpecBins groups of 3 FFT bins starting at 2 Hz, RMS amplitude in mg.
struct VibSpecFrame { uint32_t seq, ts_ms; float group_hz; uint16_t first_hz10; uint16_t mg[38]; };
// Registered RFID keys as pseudonymous 16-hex hashes (never raw UIDs), the enrolment window state and the capacity.
struct RfidKeysFrame { uint32_t seq, ts_ms; uint8_t count, max_keys; bool enrolling, save_failed; uint16_t left_s; char keys[8][17]; };
size_t encode_rfid_keys(char* buf, size_t n, const RfidKeysFrame& f);
size_t encode_vsp(char* buf, size_t n, const VibSpecFrame& f);
size_t encode_vib(char* buf, size_t n, const VibFrame& f);
size_t encode_hw(char* buf, size_t n, const HwStateFrame& f);
size_t encode_rfid(char* buf, size_t n, const RfidEventFrame& f);
size_t encode_fast(char* buf, size_t n, const FastFrame& f);
size_t encode_ctl(char* buf, size_t n, const CtlFrame& f);
size_t encode_cfgx(char* buf, size_t n, const CfgxFrame& f);
size_t encode_slow(char* buf, size_t n, const SlowFrame& f);
size_t encode_status(char* buf, size_t n, const StatusFrame& f);

}  // namespace torqva
