#include "shared/device.h"

#include <string.h>

namespace torqva {

static const uint32_t kFastPeriodMs = 100;
static const uint32_t kCtlPeriodMs = 200;     // diagnostics at 5 Hz keeps the serial load small
static const uint32_t kCfgxPeriodMs = 5000;
static const uint32_t kSlowPeriodMs = 1000;
static const uint32_t kAccelPeriodMs = 200;
static const uint32_t kAudioPeriodMs = 500;
static const uint32_t kVibPeriodMs = 1000;
static const uint32_t kVspPeriodMs = 5000;
static const uint32_t kEdmPeriodMs = 10000;  // edge model identity / footprint
static const uint32_t kAspPeriodMs = 2000;   // acoustic spectrum: at most one per 2 s, ~280 bytes
static const uint32_t kHwPeriodMs = 2000;
static const uint32_t kStatusPeriodMs = 1000;

void Device::emit_frames(const HalIn& in) {
    char b[kLine];
    uint8_t q = 0;
    if (in.current_valid) q |= Q_CURRENT;
    if (in.voltage_valid) q |= Q_VOLTAGE;
    if (in.housing_valid) q |= Q_HOUSING;
    if (in.rpm_valid) q |= Q_RPM;
    if (in.vib_valid) q |= Q_VIB;

    // Diagnostics window: min/max of the RPM the controller consumed and worst loop timing since the last "ctl" frame. Observation only.
    {
        if (!diag_win_open_) { diag_rmin_ = diag_rmax_ = in.rpm; diag_lx_max_ = diag_lp_max_ = 0; diag_win_open_ = true; }
        if (in.rpm < diag_rmin_) diag_rmin_ = in.rpm;
        if (in.rpm > diag_rmax_) diag_rmax_ = in.rpm;
        if (in.loop_exec_us > diag_lx_max_) diag_lx_max_ = in.loop_exec_us;
        if (in.loop_period_us > diag_lp_max_) diag_lp_max_ = in.loop_period_us;
    }
    if (stepped_ && (uint32_t)(in.now_ms - last_ctl_ms_) >= kCtlPeriodMs) {
        last_ctl_ms_ = in.now_ms;
        const ControlDiag& g = drive_.diag();
        CtlFrame cf = {};
        cf.seq = seq_++; cf.ts_ms = in.now_ms;
        for (int i = 0; i < 3; i++) cf.per_us[i] = in.hall_per_us[i];
        cf.hall_acc = in.hall_acc; cf.hall_rej = in.hall_rej; cf.hall_rej_recheck = in.hall_rej_recheck; cf.hall_age_ms = in.hall_age_ms;
        cf.rpm_raw = in.rpm_raw; cf.rpm_win = in.rpm_win; cf.rpm_filt = g.meas_rpm; cf.target_rpm = g.target_rpm;
        cf.ff_pct = g.ff_pct; cf.p_pct = g.p_pct; cf.i_pct = g.i_pct; cf.pi_dt_s = g.pi_dt_s;
        cf.req_pct = g.demand_pct; cf.applied_pct = g.applied_pct; cf.vcomp = g.vcomp_scale;
        cf.flags = g.flags; cf.pi_steps = g.pi_steps; cf.pulse_flags = g.pulse_flags_seen;
        cf.loop_exec_us_max = diag_lx_max_; cf.loop_period_us_max = diag_lp_max_; cf.rpm_min = diag_rmin_; cf.rpm_max = diag_rmax_;
        diag_win_open_ = false;
        queue_line(b, encode_ctl(b, sizeof(b), cf));
    }
    if (stepped_ && (uint32_t)(in.now_ms - last_cfgx_ms_) >= kCfgxPeriodMs) {
        last_cfgx_ms_ = in.now_ms;
        const ClosedLoopConfig& cl = drive_.closed_loop_config();
        CfgxFrame x = {};
        x.seq = seq_++; x.ts_ms = in.now_ms; x.elf_sha = cfg_.build_elf_sha; x.build = cfg_.build_stamp; x.src_hash = cfg_.src_hash;
        x.kp = drive_.kp(); x.ki = drive_.ki(); x.max_rpm = lim_.max_rpm; x.max_duty = lim_.max_duty_pct;
        x.volt_min = lim_.volt_min_v; x.volt_max = lim_.volt_max_v; x.ramp_up = drive_.ramp_up(); x.ramp_down = drive_.ramp_down();
        x.deadband = (cl.deadband_pct > 0.0f && drive_.target_rpm() > 0.0f) ? (drive_.target_rpm() * cl.deadband_pct) : cl.deadband_rpm;
        if (cl.deadband_pct > 0.0f && drive_.target_rpm() > 0.0f) {
            if (cl.deadband_min_rpm > 0.0f && x.deadband < cl.deadband_min_rpm) x.deadband = cl.deadband_min_rpm;
            if (cl.deadband_max_rpm > 0.0f && x.deadband > cl.deadband_max_rpm) x.deadband = cl.deadband_max_rpm;
            x.deadband_hyst = (cl.deadband_hyst_frac > 0.0f) ? (x.deadband * cl.deadband_hyst_frac) : cl.deadband_hyst_rpm;
        } else {
            x.deadband_hyst = cl.deadband_hyst_rpm;
        }
        const bool prof20 = cl.ff_20v_enabled && cl.ff_20v_count > 0 && in.voltage_valid &&
                            ((drive_.mode() == DriveMode::CLOSED_LOOP) ? drive_.using_20v_profile() : (in.voltage_v >= cl.v_profile_switch_v));
        x.v_nom = prof20 ? cl.v_nom_20v : cl.v_nom_v;
        x.trim = cl.max_pi_trim_pct;
        x.ff_enabled = cl.ff_enabled; x.pulse_gated = cl.pulse_gated_pi; x.ff_count = cl.ff_count; x.nvs_restored = nvs_restored_;
        x.non_latching = 0;    // wire field kept for compatibility; trips are never non-latching
        x.ff_20v_enabled = cl.ff_20v_enabled ? 1u : 0u;
        x.active_vprof = prof20 ? 20u : 12u;
        queue_line(b, encode_cfgx(b, sizeof(b), x));
    }
    const bool changed = safety_.state() != last_state_ || safety_.reason() != last_reason_;
    if (stepped_ && ((uint32_t)(in.now_ms - last_fast_ms_) >= kFastPeriodMs || seq_ == 0)) {
        last_fast_ms_ = in.now_ms;
        FastFrame f = {seq_++, in.now_ms, in.rpm, drive_.target_rpm(), last_out_.duty_pct,
                       in.voltage_v, in.current_a, in.voltage_v * in.current_a, q, drive_.target_duty(), drive_.ramp_up(), drive_.ramp_down(), stop_reason_};
        queue_line(b, encode_fast(b, sizeof(b), f));
    }
    if (cfg_.accel_supported && (uint32_t)(in.now_ms - last_accel_ms_) >= kAccelPeriodMs) {
        last_accel_ms_ = in.now_ms;
        const bool ok = in.acc_valid && finite_f(in.acc_x_g) && finite_f(in.acc_y_g) && finite_f(in.acc_z_g) && finite_f(in.acc_mag_g);
        AccelFrame f = {seq_++, in.now_ms, ok, ok ? in.acc_x_g : 0.0f, ok ? in.acc_y_g : 0.0f, ok ? in.acc_z_g : 0.0f, ok ? in.acc_mag_g : 0.0f};
        queue_line(b, encode_accel(b, sizeof(b), f));
    }
    if (cfg_.vib_supported && (uint32_t)(in.now_ms - last_vib_ms_) >= kVibPeriodMs) {
        // One frame per second: the newest completed window if it is new, otherwise ok=0 with its quality (never a repeated old window).
        last_vib_ms_ = in.now_ms;
        const bool fresh_window = in.vib.valid && in.vib.ts_ms != last_vib_ts_ && finite_f(in.vib.rms_g) && finite_f(in.vib.peak_g) && finite_f(in.vib.dominant_hz);
        VibFrame vf = {};
        vf.seq = seq_++; vf.ts_ms = in.now_ms; vf.ok = fresh_window; vf.quality = (uint8_t)(fresh_window ? VIB_OK : (in.vib.valid ? VIB_NO_DATA : in.vib.quality));
        vf.overruns = in.vib.overruns; vf.gap_max_ms = in.vib.gap_max_ms; vf.last_overrun_ms = in.vib.last_overrun_ms;
        if (fresh_window) {
            last_vib_ts_ = in.vib.ts_ms;
            vf.fs_hz = in.vib.sample_rate_hz; vf.samples = in.vib.samples; vf.rms_g = in.vib.rms_g; vf.peak_g = in.vib.peak_g; vf.crest = in.vib.crest;
            vf.dom_hz = in.vib.dominant_hz; vf.dom_g = in.vib.dominant_g;
            vf.band_low_pct = in.vib.band_low_pct; vf.band_mid_pct = in.vib.band_mid_pct; vf.band_high_pct = in.vib.band_high_pct;
            vf.o_valid = in.vib.order_valid; vf.shaft_hz = in.vib.shaft_hz; vf.o1_g = in.vib.order_g[0]; vf.o2_g = in.vib.order_g[1]; vf.o3_g = in.vib.order_g[2];
        }
        queue_line(b, encode_vib(b, sizeof(b), vf));
        if (fresh_window && (uint32_t)(in.now_ms - last_vsp_ms_) >= kVspPeriodMs) {        // the spectrum goes out every 5 s with the newest valid window
            last_vsp_ms_ = in.now_ms;
            VibSpecFrame sf = {};
            sf.seq = seq_++; sf.ts_ms = in.now_ms; sf.group_hz = 3.0f * kVibOdrHz / (float)kVibWindow; sf.first_hz10 = (uint16_t)(2.0f * 10.0f + 0.5f);
            for (size_t i = 0; i < kVibSpecBins; i++) sf.mg[i] = in.vib.spec_mg[i];
            queue_line(b, encode_vsp(b, sizeof(b), sf));
        }
    }
    if (cfg_.audio_supported && (uint32_t)(in.now_ms - last_audio_ms_) >= kAudioPeriodMs) {
        last_audio_ms_ = in.now_ms;
        const bool ok = in.audio.valid && finite_f(in.audio.rms) && finite_f(in.audio.dbfs) && finite_f(in.audio.peak);
        AudioFrame af = {};
        af.seq = seq_++; af.ts_ms = in.now_ms; af.ok = ok;
        af.quality = (uint8_t)in.audio.quality;
        if (ok) {
            af.clipping = in.audio.clipping;
            af.rms = in.audio.rms; af.dbfs = in.audio.dbfs; af.peak = in.audio.peak;
            af.crest_factor = finite_f(in.audio.crest_factor) ? in.audio.crest_factor : 0.0f;
            af.dominant_hz = finite_f(in.audio.dominant_hz) ? in.audio.dominant_hz : 0.0f;
            af.spectral_centroid_hz = finite_f(in.audio.spectral_centroid_hz) ? in.audio.spectral_centroid_hz : 0.0f;
            af.band_low_pct = finite_f(in.audio.band_low_pct) ? in.audio.band_low_pct : 0.0f;
            af.band_mid_pct = finite_f(in.audio.band_mid_pct) ? in.audio.band_mid_pct : 0.0f;
            af.band_high_pct = finite_f(in.audio.band_high_pct) ? in.audio.band_high_pct : 0.0f;
        }
        queue_line(b, encode_audio(b, sizeof(b), af));
        // Compact acoustic spectrum: only a NEW valid window with a usable FFT, at most every kAspPeriodMs; never a repeated or invented spectrum.
        if (cfg_.audio_spec_supported && ok && in.audio.spec_ok && in.audio.ts_ms != last_asp_ts_ && (uint32_t)(in.now_ms - last_asp_ms_) >= kAspPeriodMs
            && in.audio.sample_count == 1024 && in.audio.sample_rate_hz > 0) {
            last_asp_ms_ = in.now_ms; last_asp_ts_ = in.audio.ts_ms;
            AudioSpecFrame sf = {};
            const float bin_hz = (float)in.audio.sample_rate_hz / 1024.0f;
            sf.seq = seq_++; sf.ts_ms = in.now_ms; sf.f1_hz = bin_hz * (float)kAcousticSpecFirstBin; sf.df_hz = bin_hz * (float)kAcousticSpecGroup;
            sf.fs_hz = in.audio.sample_rate_hz; sf.nfft = 1024;
            for (size_t i = 0; i < kAcousticSpecBins && i < 40; i++) sf.db[i] = in.audio.spec_db[i];
            queue_line(b, encode_asp(b, sizeof(b), sf));
        }
    }
    // Edge Neural AI: one optional frame per newly completed window, at most every 500 ms. Never emitted unless the build declares the module.
    if (cfg_.edge_supported && in.edge.available && in.edge.window_count != last_edge_n_ && (uint32_t)(in.now_ms - last_edge_ms_) >= 500u) {
        last_edge_ms_ = in.now_ms;
        last_edge_n_ = in.edge.window_count;
        EdgeFrame ef = {};
        ef.seq = seq_++; ef.ts_ms = in.now_ms; ef.ok = in.edge.valid && finite_f(in.edge.norm_score) && finite_f(in.edge.mse);
        ef.state = in.edge.state; ef.quality = in.edge.quality; ef.dropped = in.edge.dropped; ef.window_count = in.edge.window_count;
        ef.window_ts_ms = in.edge.window_ts_ms; ef.model = in.edge.model; ef.feature_version = in.edge.feature_version;
        ef.ok = ef.ok && in.edge.model_loaded;          // a score is never reported as valid without a usable model
        if (ef.ok) {
            ef.severity = in.edge.severity; ef.speed_bin = in.edge.speed_bin; ef.norm_score = in.edge.norm_score; ef.mse = in.edge.mse;
            ef.threshold = in.edge.threshold; ef.rpm = in.edge.rpm; ef.feature_us = in.edge.feature_us; ef.inference_us = in.edge.inference_us;
            ef.max_total_us = in.edge.max_total_us;
        }
        queue_line(b, encode_edge(b, sizeof(b), ef));
    }
    if (cfg_.edge_supported && in.edge.available && (last_edm_ms_ == 0 || (uint32_t)(in.now_ms - last_edm_ms_) >= kEdmPeriodMs)) {
        last_edm_ms_ = in.now_ms ? in.now_ms : 1;
        EdgeModelFrame mf = {};
        mf.seq = seq_++; mf.ts_ms = in.now_ms; mf.model_loaded = in.edge.model_loaded;
        mf.model = in.edge.model; mf.feature_version = in.edge.feature_version; mf.model_hash = in.edge.model_hash; mf.quant = in.edge.quant;
        mf.flash_bytes = in.edge.flash_bytes; mf.ram_bytes = in.edge.ram_bytes; mf.arena_bytes = in.edge.arena_bytes;
        mf.feature_us = in.edge.feature_us; mf.inference_us = in.edge.inference_us; mf.max_total_us = in.edge.max_total_us; mf.window_count = in.edge.window_count;
        queue_line(b, encode_edm(b, sizeof(b), mf));
    }
    if (cfg_.ext_hw_supported) {
        // Registered keys: on every change and every 5 s (and each second while an enrolment window is open so the countdown is live).
        uint32_t sig = (in.rfid_keys.enrolling ? 7u : 3u) + (in.rfid_keys.save_failed ? 1000u : 0u);
        for (unsigned i = 0; i < in.rfid_keys.n && i < 8; i++) for (const char* p = in.rfid_keys.hash[i]; *p; p++) sig = sig * 31u + (uint8_t)*p;
        const uint32_t every = in.rfid_keys.enrolling ? 1000u : 5000u;
        if (sig != last_keys_sig_ || (uint32_t)(in.now_ms - last_keys_ms_) >= every) {
            last_keys_sig_ = sig; last_keys_ms_ = in.now_ms;
            RfidKeysFrame kf = {};
            kf.seq = seq_++; kf.ts_ms = in.now_ms; kf.count = in.rfid_keys.n > 8 ? 8 : in.rfid_keys.n; kf.max_keys = 8; kf.enrolling = in.rfid_keys.enrolling; kf.save_failed = in.rfid_keys.save_failed; kf.left_s = in.rfid_keys.left_s;
            for (unsigned i = 0; i < kf.count; i++) memcpy(kf.keys[i], in.rfid_keys.hash[i], 17);
            queue_line(b, encode_rfid_keys(b, sizeof(b), kf));
        }
    }
    if (cfg_.ext_hw_supported && (uint32_t)(in.now_ms - last_hw_ms_) >= kHwPeriodMs) {
        last_hw_ms_ = in.now_ms;
        HwStateFrame hf = {};
        hf.seq = seq_++; hf.ts_ms = in.now_ms;
        for (int i = 0; i < 5; i++) hf.sensor_states[i] = in.sensor_states[i];
        hf.rfid_health = in.rfid_health;
        hf.wifi_ok = in.wifi_ok ? 1u : 0u;
        hf.caps_mask = cfg_.hw_caps_mask;
        hf.rpm_nominal_max = cfg_.nominal_max_rpm > 0.0f ? cfg_.nominal_max_rpm : 3000.0f;
        queue_line(b, encode_hw(b, sizeof(b), hf));
    }
    if ((uint32_t)(in.now_ms - last_slow_ms_) >= kSlowPeriodMs) {
        last_slow_ms_ = in.now_ms;
        SlowFrame f = {seq_++, in.now_ms, in.housing_c, q};
        queue_line(b, encode_slow(b, sizeof(b), f));
    }
    if (changed || (uint32_t)(in.now_ms - last_status_ms_) >= kStatusPeriodMs) {
        last_status_ms_ = in.now_ms;
        last_state_ = safety_.state(); last_reason_ = safety_.reason();
        const DriveMode m = drive_.mode();
        const SafetyState st_out = safety_.state();
        const TripReason rsn_out = safety_.reason();
        const char* blk_out = (cfg_.relaxed_interlocks || cfg_.direct_mode) ? "" : (start_blocked_reason(in.now_ms) ? start_blocked_reason(in.now_ms) : "");
        StatusFrame f = {seq_++, in.now_ms, cfg_.fw_version, cfg_.wiring_id, lim_.version,
                         st_out, rsn_out, cfg_.mode,
                         m == DriveMode::IDLE ? "IDLE" : (m == DriveMode::OPEN_LOOP ? "OPEN_LOOP" : "CLOSED_LOOP"),
                         cfg_.control_enabled, hb_seen_ ? ((int32_t)(in.now_ms - last_hb_ms_) > 0 ? (uint32_t)(in.now_ms - last_hb_ms_) : 0u) : 0xFFFFFFFFu,
                         tests_.active() ? (uint8_t)tests_.id() : (uint8_t)0,
                         cfg_.device_id, blk_out, safety_.fault_mask(),
                         cfg_version(), (uint8_t)0, extended_mode_};   // "estop": no E-stop input exists; constant 0 = not monitored (wire field kept)
        queue_line(b, encode_status(b, sizeof(b), f));
    }
    if (cfg_.wifi_stage_supported && (uint32_t)(in.now_ms - last_wifi_state_ms_) >= 2000) {
        last_wifi_state_ms_ = in.now_ms;
        const size_t w = encode_wifi_state(b, sizeof(b), seq_++, in.now_ms, true, wifi_trial_, wifi_left_s_, wifi_act_);
        if (w) queue_line(b, w);
    }
    if ((uint32_t)(in.now_ms - last_ota_info_ms_) >= kStatusPeriodMs) {
        last_ota_info_ms_ = in.now_ms;
        const char* blk = ota_block_reason(in.now_ms);
        OtaInfo oi = {cfg_.ota_capable, cfg_.ota_capable ? "" : (cfg_.ota_why ? cfg_.ota_why : "OTA_NOT_CONFIGURED"), ota_running_, ota_psz_, ota_pending_verify_,
                      ota_last_, ota_last_ver_, blk ? blk : "", ota_active_, cfg_.ota_led_bench ? "ota_led_bench" : "",
                      (uint8_t)((cfg_.on_wifi_cfg || cfg_.wifi_stage_supported) ? 2 : 0)};
        queue_line(b, encode_ota_info(b, sizeof(b), oi, seq_++, in.now_ms));
    }
    // Raw acoustic capture (lowest priority, last in the step): at most ONE line per step, and only while the output queue is at most a third full, so acknowledgements,
    // status, safety-relevant telemetry and every other frame always find room first. Never emitted unless a capture was started over the authenticated session.
    if (cfg_.capture_supported && cfg_.cap_next_line && q_count_ <= kCapQueueMax) {
        const size_t n = cfg_.cap_next_line(b, sizeof(b), seq_, in.now_ms, cfg_.sys_ctx);
        if (n) { seq_++; queue_line(b, n); }
    }
}

}  // namespace torqva
