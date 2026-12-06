#include "communication/protocol.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace torqva {

// Finds `"name":` and returns a pointer to the first char of the value (after optional spaces).
static const char* find_value(const char* line, const char* name) {
    char pat[24];
    int n = snprintf(pat, sizeof(pat), "\"%s\"", name);
    if (n <= 0 || n >= (int)sizeof(pat)) return nullptr;
    const char* p = line;
    while ((p = strstr(p, pat)) != nullptr) {
        const char* q = p + n;
        while (*q == ' ') q++;
        if (*q == ':') {
            q++;
            while (*q == ' ') q++;
            return q;
        }
        p += n;
    }
    return nullptr;
}

static bool get_num(const char* line, const char* name, double* out) {
    const char* v = find_value(line, name);
    if (!v) return false;
    char* end = nullptr;
    double d = strtod(v, &end);
    if (end == v) return false;
    *out = d;
    return true;
}

static bool get_str(const char* line, const char* name, char* out, size_t cap) {
    const char* v = find_value(line, name);
    if (!v || *v != '"') return false;
    v++;
    size_t i = 0;
    while (*v && *v != '"') {
        if (i + 1 >= cap) return false;        // too long
        out[i++] = *v++;
    }
    if (*v != '"') return false;
    out[i] = 0;
    return true;
}

const char* cmd_type_name(CmdType t) {
    switch (t) {
        case CmdType::HEARTBEAT: return "HEARTBEAT";
        case CmdType::SET_SPEED: return "SET_SPEED";
        case CmdType::STOP: return "STOP";
        case CmdType::START: return "START";
        case CmdType::SET_PWM: return "SET_PWM";
        case CmdType::SET_RAMP: return "SET_RAMP";
        case CmdType::RUN_TEST: return "RUN_TEST";
        case CmdType::ABORT_TEST: return "ABORT_TEST";
        case CmdType::REQUEST_RAW_BURST: return "REQUEST_RAW_BURST";
        case CmdType::RESET_ESTOP: return "RESET_ESTOP";
        case CmdType::RFID_ENROLL: return "RFID_ENROLL";
        case CmdType::RFID_REMOVE: return "RFID_REMOVE";
        case CmdType::SET_OPMODE: return "SET_OPMODE";
        default: return "UNKNOWN";
    }
}

const char* ack_status_name(AckStatus s) {
    switch (s) {
        case AckStatus::ACCEPTED: return "ACCEPTED";
        case AckStatus::REJECTED: return "REJECTED";
        case AckStatus::COMPLETED: return "COMPLETED";
        case AckStatus::ABORTED: return "ABORTED";
    }
    return "REJECTED";
}

static CmdType type_from_name(const char* s) {
    static const CmdType all[] = {CmdType::HEARTBEAT, CmdType::SET_SPEED, CmdType::SET_PWM, CmdType::SET_RAMP, CmdType::STOP, CmdType::START,
                                  CmdType::RUN_TEST, CmdType::ABORT_TEST, CmdType::REQUEST_RAW_BURST,
                                  CmdType::RESET_ESTOP, CmdType::RFID_ENROLL, CmdType::RFID_REMOVE, CmdType::SET_OPMODE};
    for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++)
        if (strcmp(s, cmd_type_name(all[i])) == 0) return all[i];
    return CmdType::UNKNOWN;
}

const char* parse_command(const char* line, ParsedCommand* out) {
    if (!line || !out) return "NULL";
    memset(out, 0, sizeof(*out));
    const char* s = line;
    while (*s == ' ') s++;
    if (*s != '{') return "NOT_JSON_OBJECT";
    const size_t slen = strlen(s);
    if (slen > 256) return "LINE_TOO_LONG";
    size_t end = slen;
    while (end > 0 && (s[end - 1] == ' ' || s[end - 1] == '\r' || s[end - 1] == '\n')) end--;
    if (end < 2 || s[end - 1] != '}') return "NOT_JSON_OBJECT";

    double id, ttl, seq;
    char tname[24];
    if (!get_num(s, "id", &id) || id < 0 || id > 4294967295.0) return "BAD_ID";
    if (!get_str(s, "type", tname, sizeof(tname))) return "BAD_TYPE";
    if (!get_num(s, "ttl", &ttl) || ttl < 0 || ttl > 4294967295.0) return "BAD_TTL";
    if (!get_num(s, "seq", &seq) || seq < 0 || seq > 4294967295.0) return "BAD_SEQ";

    out->cmd.id = (uint32_t)id;
    out->cmd.type = type_from_name(tname);
    out->cmd.ttl_ms = (uint32_t)ttl;
    out->cmd.seq = (uint32_t)seq;

    double d;
    out->cmd.param = get_num(s, "p", &d) ? (float)d : 0.0f;
    out->cmd.param2 = get_num(s, "p2", &d) ? (float)d : 0.0f;
    out->cmd.param3 = get_num(s, "p3", &d) ? (float)d : 0.0f;
    if (out->cmd.type == CmdType::SET_OPMODE) {
        // {"type":"SET_OPMODE","mode":"REGULAR"|"EXTENDED"}: the mode maps to p = 0 / 1, and p is what the command MAC covers. If p is also sent it must agree.
        char mode[12];
        if (!get_str(s, "mode", mode, sizeof(mode))) return "BAD_MODE";
        float mp;
        if (strcmp(mode, "REGULAR") == 0) mp = 0.0f; else if (strcmp(mode, "EXTENDED") == 0) mp = 1.0f; else return "BAD_MODE";
        if (get_num(s, "p", &d) && (float)d != mp) return "BAD_MODE";
        out->cmd.param = mp;
    }
    out->cmd.age_ms = (get_num(s, "age", &d) && d >= 0 && d < 4294967295.0) ? (uint32_t)d : 0;
    if (!get_str(s, "k", out->key, sizeof(out->key))) out->key[0] = 0;
    if (!get_str(s, "sid", out->sid, sizeof(out->sid))) out->sid[0] = 0;
    if (!get_str(s, "m", out->mac, sizeof(out->mac))) out->mac[0] = 0;
    out->cmd.authorized = false;   // set by the device after key comparison, never by the sender
    return nullptr;
}

size_t encode_ack(char* buf, size_t n, const Ack& a, const char* dev, const char* sid) {
    int w = snprintf(buf, n, "{\"t\":\"ack\",\"id\":%lu,\"status\":\"%s\",\"reason\":\"%s\"",
                     (unsigned long)a.id, ack_status_name(a.status), a.reason ? a.reason : "");
    if (w <= 0 || (size_t)w >= n) return 0;
    size_t used = (size_t)w;
    if (dev && dev[0]) {                      // device identity and session id, when known, bind the acknowledgement to ONE device and ONE session
        w = snprintf(buf + used, n - used, ",\"dev\":\"%s\"", dev);
        if (w <= 0 || (size_t)w >= n - used) return 0;
        used += (size_t)w;
    }
    if (sid && sid[0]) {
        w = snprintf(buf + used, n - used, ",\"sid\":\"%s\"", sid);
        if (w <= 0 || (size_t)w >= n - used) return 0;
        used += (size_t)w;
    }
    w = snprintf(buf + used, n - used, "}");
    return (w > 0 && (size_t)w < n - used) ? used + (size_t)w : 0;
}

size_t encode_accel(char* buf, size_t n, const AccelFrame& f) {
    int w;
    if (f.ok)
        w = snprintf(buf, n, "{\"t\":\"accel\",\"seq\":%lu,\"ts\":%lu,\"ok\":1,\"ax\":%.3f,\"ay\":%.3f,\"az\":%.3f,\"mag\":%.3f}",
                     (unsigned long)f.seq, (unsigned long)f.ts_ms, f.x_g, f.y_g, f.z_g, f.mag_g);
    else
        w = snprintf(buf, n, "{\"t\":\"accel\",\"seq\":%lu,\"ts\":%lu,\"ok\":0}", (unsigned long)f.seq, (unsigned long)f.ts_ms);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_audio(char* buf, size_t n, const AudioFrame& f) {
    int w;
    if (f.ok)
        w = snprintf(buf, n,
            "{\"t\":\"audio\",\"seq\":%lu,\"ts\":%lu,\"ok\":1,\"rms\":%.5f,\"dbfs\":%.2f,\"pk\":%.4f,"
            "\"cf\":%.2f,\"f0\":%.1f,\"fc\":%.1f,\"bl\":%.1f,\"bm\":%.1f,\"bh\":%.1f,\"clip\":%u,\"q\":%u,\"cal\":0}",
            (unsigned long)f.seq, (unsigned long)f.ts_ms, f.rms, f.dbfs, f.peak, f.crest_factor,
            f.dominant_hz, f.spectral_centroid_hz, f.band_low_pct, f.band_mid_pct, f.band_high_pct,
            f.clipping ? 1u : 0u, (unsigned)f.quality);
    else
        w = snprintf(buf, n, "{\"t\":\"audio\",\"seq\":%lu,\"ts\":%lu,\"ok\":0,\"q\":%u}",
                     (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.quality);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_edge(char* buf, size_t n, const EdgeFrame& f) {
    int w;
    const char* mv = f.model ? f.model : "";
    const char* fv = f.feature_version ? f.feature_version : "";
    if (f.ok)
        w = snprintf(buf, n,
            "{\"t\":\"edge\",\"seq\":%lu,\"ts\":%lu,\"ok\":1,\"st\":%u,\"q\":%u,\"sev\":%u,\"bin\":%u,\"sc\":%.4f,\"mse\":%.6f,\"th\":%.6f,\"rpm\":%.1f,"
            "\"fus\":%lu,\"ius\":%lu,\"mx\":%lu,\"drop\":%lu,\"n\":%lu,\"wts\":%lu,\"mv\":\"%s\",\"fv\":\"%s\"}",
            (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.state, (unsigned)f.quality, (unsigned)f.severity, (unsigned)f.speed_bin,
            f.norm_score, f.mse, f.threshold, f.rpm, (unsigned long)f.feature_us, (unsigned long)f.inference_us, (unsigned long)f.max_total_us,
            (unsigned long)f.dropped, (unsigned long)f.window_count, (unsigned long)f.window_ts_ms, mv, fv);
    else
        w = snprintf(buf, n,
            "{\"t\":\"edge\",\"seq\":%lu,\"ts\":%lu,\"ok\":0,\"st\":%u,\"q\":%u,\"drop\":%lu,\"n\":%lu,\"wts\":%lu,\"mv\":\"%s\",\"fv\":\"%s\"}",
            (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.state, (unsigned)f.quality, (unsigned long)f.dropped, (unsigned long)f.window_count,
            (unsigned long)f.window_ts_ms, mv, fv);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_edm(char* buf, size_t n, const EdgeModelFrame& f) {
    const int w = snprintf(buf, n,
        "{\"t\":\"edm\",\"seq\":%lu,\"ts\":%lu,\"ml\":%u,\"mv\":\"%s\",\"fv\":\"%s\",\"mh\":\"%s\",\"qz\":\"%s\",\"fb\":%lu,\"rb\":%lu,\"ab\":%lu,\"fus\":%lu,\"ius\":%lu,\"mx\":%lu,\"n\":%lu}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms, f.model_loaded ? 1u : 0u, f.model ? f.model : "", f.feature_version ? f.feature_version : "",
        f.model_hash ? f.model_hash : "", f.quant ? f.quant : "", (unsigned long)f.flash_bytes, (unsigned long)f.ram_bytes, (unsigned long)f.arena_bytes,
        (unsigned long)f.feature_us, (unsigned long)f.inference_us, (unsigned long)f.max_total_us, (unsigned long)f.window_count);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_asp(char* buf, size_t n, const AudioSpecFrame& f) {
    if (!isfinite(f.f1_hz) || !isfinite(f.df_hz) || f.f1_hz < 0.0f || f.f1_hz > 48000.0f || f.df_hz < 0.01f || f.df_hz > 24000.0f) return 0;
    if (f.fs_hz > 192000u) return 0;
    int w = snprintf(buf, n, "{\"t\":\"asp\",\"seq\":%lu,\"ts\":%lu,\"f1\":%.2f,\"df\":%.2f,\"fs\":%lu,\"nfft\":%u,\"db\":[",
                     (unsigned long)f.seq, (unsigned long)f.ts_ms, f.f1_hz, f.df_hz, (unsigned long)f.fs_hz, (unsigned)f.nfft);
    if (w <= 0 || (size_t)w >= n) return 0;
    size_t used = (size_t)w;
    for (int i = 0; i < 40; i++) {
        int db = (int)f.db[i];
        if (db < -120) db = -120;
        if (db > 0) db = 0;
        w = snprintf(buf + used, n - used, i ? ",%d" : "%d", db);
        if (w <= 0 || (size_t)w >= n - used) return 0;
        used += (size_t)w;
    }
    w = snprintf(buf + used, n - used, "]}");
    return (w > 0 && (size_t)w < n - used) ? used + (size_t)w : 0;
}

size_t encode_vsp(char* buf, size_t n, const VibSpecFrame& f) {
    int w = snprintf(buf, n, "{\"t\":\"vsp\",\"seq\":%lu,\"ts\":%lu,\"f1\":%.1f,\"df\":%.2f,\"mg\":[", (unsigned long)f.seq, (unsigned long)f.ts_ms, f.first_hz10 / 10.0f, f.group_hz);
    if (w <= 0 || (size_t)w >= n) return 0;
    size_t used = (size_t)w;
    for (int i = 0; i < 38; i++) {
        w = snprintf(buf + used, n - used, i ? ",%u" : "%u", (unsigned)f.mg[i]);
        if (w <= 0 || (size_t)w >= n - used) return 0;
        used += (size_t)w;
    }
    w = snprintf(buf + used, n - used, "]}");
    return (w > 0 && (size_t)w < n - used) ? used + (size_t)w : 0;
}

size_t encode_vib(char* buf, size_t n, const VibFrame& f) {
    int w;
    if (f.ok) {
        w = snprintf(buf, n,
            "{\"t\":\"vib\",\"seq\":%lu,\"ts\":%lu,\"ok\":1,\"q\":%u,\"fs\":%.1f,\"n\":%u,\"rms\":%.4f,\"pk\":%.4f,\"cf\":%.2f,\"f0\":%.1f,\"a0\":%.4f,"
            "\"bl\":%.1f,\"bm\":%.1f,\"bh\":%.1f,\"ovr\":%lu,\"dg\":%u,\"lo\":%lu",
            (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.quality, f.fs_hz, (unsigned)f.samples, f.rms_g, f.peak_g, f.crest, f.dom_hz, f.dom_g,
            f.band_low_pct, f.band_mid_pct, f.band_high_pct, (unsigned long)f.overruns, (unsigned)f.gap_max_ms, (unsigned long)f.last_overrun_ms);
        if (w > 0 && (size_t)w < n && f.o_valid) {
            const int w2 = snprintf(buf + w, n - (size_t)w, ",\"sh\":%.2f,\"o1\":%.4f,\"o2\":%.4f,\"o3\":%.4f", f.shaft_hz, f.o1_g, f.o2_g, f.o3_g);
            if (w2 > 0) w += w2;
        }
        if (w > 0 && (size_t)w < n) { const int w3 = snprintf(buf + w, n - (size_t)w, "}"); if (w3 > 0) w += w3; }
    } else {
        w = snprintf(buf, n, "{\"t\":\"vib\",\"seq\":%lu,\"ts\":%lu,\"ok\":0,\"q\":%u,\"ovr\":%lu}", (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.quality, (unsigned long)f.overruns);
    }
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_rfid_keys(char* buf, size_t n, const RfidKeysFrame& f) {
    int w = snprintf(buf, n, "{\"t\":\"rfid_keys\",\"seq\":%lu,\"ts\":%lu,\"n\":%u,\"max\":%u,\"enr\":%u,\"left\":%u,\"sv\":%u,\"keys\":[",
                     (unsigned long)f.seq, (unsigned long)f.ts_ms, (unsigned)f.count, (unsigned)f.max_keys, (unsigned)(f.enrolling ? 1u : 0u), (unsigned)f.left_s, (unsigned)(f.save_failed ? 0u : 1u));
    if (w <= 0 || (size_t)w >= n) return 0;
    size_t used = (size_t)w;
    for (unsigned i = 0; i < f.count && i < 8; i++) {
        w = snprintf(buf + used, n - used, i ? ",\"%s\"" : "\"%s\"", f.keys[i]);
        if (w <= 0 || (size_t)w >= n - used) return 0;
        used += (size_t)w;
    }
    w = snprintf(buf + used, n - used, "]}");
    return (w > 0 && (size_t)w < n - used) ? used + (size_t)w : 0;
}

size_t encode_hw(char* buf, size_t n, const HwStateFrame& f) {
    int w = snprintf(buf, n,
        "{\"t\":\"hw\",\"seq\":%lu,\"ts\":%lu,\"sens\":[%u,%u,%u,%u,%u],\"rfid\":%u,\"wifi\":%u,\"caps\":%u,\"rpm_nom\":%.0f}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms,
        (unsigned)f.sensor_states[0], (unsigned)f.sensor_states[1], (unsigned)f.sensor_states[2],
        (unsigned)f.sensor_states[3], (unsigned)f.sensor_states[4],
        (unsigned)f.rfid_health, (unsigned)(f.wifi_ok ? 1u : 0u), (unsigned)f.caps_mask, f.rpm_nominal_max);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_rfid(char* buf, size_t n, const RfidEventFrame& f) {
    int w;
    if (f.target_rpm > 0.0f) {
        w = snprintf(buf, n,
            "{\"t\":\"rfid\",\"seq\":%lu,\"ts\":%lu,\"ev\":\"%s\",\"rdr\":%u,\"auth\":%u,\"tag\":\"%s\",\"act\":\"%s\",\"rsn\":\"%s\",\"sp\":%.1f}",
            (unsigned long)f.seq, (unsigned long)f.ts_ms,
            f.event_kind ? f.event_kind : "TAP", (unsigned)f.reader_health, (unsigned)(f.authorized ? 1u : 0u),
            f.tag_hash ? f.tag_hash : "", f.action ? f.action : "NONE", f.reason ? f.reason : "OK", f.target_rpm);
    } else {
        w = snprintf(buf, n,
            "{\"t\":\"rfid\",\"seq\":%lu,\"ts\":%lu,\"ev\":\"%s\",\"rdr\":%u,\"auth\":%u,\"tag\":\"%s\",\"act\":\"%s\",\"rsn\":\"%s\"}",
            (unsigned long)f.seq, (unsigned long)f.ts_ms,
            f.event_kind ? f.event_kind : "TAP", (unsigned)f.reader_health, (unsigned)(f.authorized ? 1u : 0u),
            f.tag_hash ? f.tag_hash : "", f.action ? f.action : "NONE", f.reason ? f.reason : "OK");
    }
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_fast(char* buf, size_t n, const FastFrame& f) {
    int w = snprintf(buf, n,
        "{\"t\":\"fast\",\"seq\":%lu,\"ts\":%lu,\"rpm\":%.1f,\"sp\":%.1f,\"duty\":%.1f,"
        "\"v\":%.2f,\"i\":%.3f,\"p\":%.2f,\"q\":%u,\"pwm_req\":%.3f,\"ramp_up\":%.3f,\"ramp_down\":%.3f,\"stop_reason\":\"%s\"}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms, f.rpm, f.setpoint_rpm, f.duty_pct,
        f.bus_v, f.current_a, f.power_w, (unsigned)f.quality,
        f.target_duty_pct, f.ramp_up, f.ramp_down, f.stop_reason ? f.stop_reason : "NONE");
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_ctl(char* buf, size_t n, const CtlFrame& f) {
    int w = snprintf(buf, n,
        "{\"t\":\"ctl\",\"seq\":%lu,\"ts\":%lu,\"p\":[%lu,%lu,%lu],\"acc\":%lu,\"rej\":%lu,\"rc\":%lu,\"ag\":%lu,"
        "\"rr\":%.0f,\"rw\":%.0f,\"rf\":%.0f,\"ff\":%.1f,\"kp\":%.2f,\"ki\":%.2f,"
        "\"rq\":%.1f,\"ap\":%.1f,\"vc\":%.2f,\"fl\":%u,\"ps\":%lu,\"pf\":%lu,\"lx\":%lu,\"lp\":%lu,\"mn\":%.0f,\"mx\":%.0f}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms,
        (unsigned long)f.per_us[0], (unsigned long)f.per_us[1], (unsigned long)f.per_us[2],
        (unsigned long)f.hall_acc, (unsigned long)f.hall_rej, (unsigned long)f.hall_rej_recheck, (unsigned long)f.hall_age_ms,
        f.rpm_raw, f.rpm_win, f.rpm_filt, f.ff_pct, f.p_pct, f.i_pct,
        f.req_pct, f.applied_pct, f.vcomp, (unsigned)f.flags, (unsigned long)f.pi_steps, (unsigned long)f.pulse_flags,
        (unsigned long)f.loop_exec_us_max, (unsigned long)f.loop_period_us_max, f.rpm_min, f.rpm_max);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_cfgx(char* buf, size_t n, const CfgxFrame& f) {
    int w = snprintf(buf, n,
        "{\"t\":\"cfgx\",\"seq\":%lu,\"ts\":%lu,\"elf\":\"%s\",\"build\":\"%s\",\"src\":\"%s\","
        "\"kp\":%.5f,\"ki\":%.5f,\"max_rpm\":%.0f,\"max_duty\":%.1f,\"vmin\":%.2f,\"vmax\":%.2f,\"ru\":%.0f,\"rd\":%.0f,"
        "\"db\":%.0f,\"dbh\":%.0f,\"vnom\":%.0f,\"trim\":%.0f,\"ff\":%u,\"pg\":%u,\"ffn\":%u,\"nvs\":%u,\"nl\":%u,"
        "\"ff20\":%u,\"vprof\":%u}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms, f.elf_sha ? f.elf_sha : "", f.build ? f.build : "", f.src_hash ? f.src_hash : "",
        f.kp, f.ki, f.max_rpm, f.max_duty, f.volt_min, f.volt_max, f.ramp_up, f.ramp_down,
        f.deadband, f.deadband_hyst, f.v_nom, f.trim, (unsigned)f.ff_enabled, (unsigned)f.pulse_gated, (unsigned)f.ff_count,
        (unsigned)f.nvs_restored, (unsigned)f.non_latching, (unsigned)f.ff_20v_enabled,
        (unsigned)(f.active_vprof ? f.active_vprof : 12u));
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_slow(char* buf, size_t n, const SlowFrame& f) {
    int w = snprintf(buf, n,
        "{\"t\":\"slow\",\"seq\":%lu,\"ts\":%lu,\"housing\":%.2f,\"q\":%u}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms, f.housing_c, (unsigned)f.quality);
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

size_t encode_status(char* buf, size_t n, const StatusFrame& f) {
    const char* st = f.state == SafetyState::OK ? "OK" : (f.state == SafetyState::WARN ? "WARN" : "EMERGENCY_STOP");
    int w = snprintf(buf, n,
        "{\"t\":\"status\",\"seq\":%lu,\"ts\":%lu,\"fw\":\"%s\",\"wiring\":\"%s\",\"limits_v\":%u,"
        "\"state\":\"%s\",\"reason\":\"%s\",\"mode\":\"%s\",\"drive\":\"%s\",\"ctl\":%u,"
        "\"hb_age\":%lu,\"test\":%u,\"proto\":%u,\"dev\":\"%s\",\"blk\":\"%s\",\"fm\":%lu,\"cfg\":%u,\"es\":%u,\"opm\":\"%s\"}",
        (unsigned long)f.seq, (unsigned long)f.ts_ms, f.fw_version, f.wiring_id, (unsigned)f.limits_version,
        st, trip_reason_name(f.reason), f.mode, f.drive, f.control_enabled ? 1u : 0u,
        (unsigned long)f.heartbeat_age_ms, (unsigned)f.test_id, kWireProtocol, f.device_id ? f.device_id : "", f.start_block ? f.start_block : "",
        (unsigned long)f.fault_mask, (unsigned)f.cfg_version, (unsigned)f.estop_state, f.extended_mode ? "EXTENDED" : "REGULAR");
    return (w > 0 && (size_t)w < n) ? (size_t)w : 0;
}

}  // namespace torqva
