#include "shared/device.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace torqva {

static const uint32_t kResetWindowMs = 10000;
// A sensor snapshot older than this is stale for start purposes. ASSUMPTION: the control loop runs at >= 100 Hz, so 250 ms is 25 missed cycles. Review during commissioning.
static const uint32_t kFreshMs = 250;

Device::Device(const Limits& l, const DeviceConfig& c)
    : cfg_(c), lim_(l), safety_(l), drive_(l, c.kp, c.ki), validator_(l), tests_(l), auth_(), cfg_runtime_valid_(false), cfg_ver_(0),
      last_in_(), have_in_(false), watchdog_active_(false), session_active_(false), session_sid_(), last_step_ms_(0), stepped_(false), last_hb_ms_(0), hb_seen_(false), rfid_drive_(false), seq_(0),
      last_fast_ms_(0), last_slow_ms_(0), last_status_ms_(0), last_accel_ms_(0), last_audio_ms_(0), last_hw_ms_(0), last_vib_ms_(0),
      last_state_(SafetyState::OK), last_reason_(TripReason::NONE),
      test_cmd_id_(0), test_cmd_valid_(false), reset_cmd_id_(0), reset_pending_(false),
      reset_deadline_ms_(0), last_out_(), last_dt_s_(0.01f),
      ota_active_(false), ota_has_req_(false), ota_pending_verify_(false), ota_req_(), ota_running_("?"), ota_psz_(0), ota_last_(""), ota_last_ver_(""), last_ota_info_ms_(0),
      last_wifi_state_ms_(0), wifi_trial_(false), wifi_left_s_(0), wifi_act_(),
      q_head_(0), q_tail_(0), q_count_(0), dropped_(0) {
    memset(q_, 0, sizeof(q_));
    AuthConfig ac = {}; ac.enabled = c.auth_enabled && c.rand32 != nullptr; memcpy(ac.key, c.auth_key, 32); ac.device_id = c.device_id; ac.rand32 = c.rand32;
    ac.max_ttl_ms = c.auth_max_ttl_ms ? c.auth_max_ttl_ms : 600000u; ac.pending_ms = 5000u;
    auth_ = SessionAuth(ac);
    drive_.set_closed_loop_config(c.closed_loop);
    last_out_.driver_enable = false; last_out_.duty_pct = 0; last_out_.relay_on = false;
}

void Device::set_limits(const Limits& in_l) {
    // The duty ceiling follows the operating mode: REGULAR never exceeds the validated 70 % effective limit (a stored/host configuration may lower it); EXTENDED (an explicit operator
    // choice, 3000 rpm range) allows the full 0-100 % duty. Overcurrent, over-temperature, overspeed, power-loss and feedback protections are independent of the duty and stay active.
    Limits l = in_l;
    if (extended_mode_) l.max_duty_pct = 100.0f;
    else if (l.max_duty_pct > kRegularDutyCapPct) l.max_duty_pct = kRegularDutyCapPct;
    lim_ = l;
    safety_.set_limits(l);
    drive_.set_limits(l);
    validator_.set_limits(l);
    tests_.set_limits(l);
}

void Device::queue_line(const char* s, size_t len) {
    if (len == 0) return;
    if (q_count_ >= kQ) { dropped_++; return; }     // telemetry may be dropped; safety never depends on the queue
    if (len >= (size_t)kLine) len = kLine - 1;
    memcpy(q_[q_tail_], s, len);
    q_[q_tail_][len] = 0;
    q_tail_ = (q_tail_ + 1) % kQ;
    q_count_++;
}

void Device::queue_ack(const Ack& a) {
    char b[kLine];
    queue_line(b, encode_ack(b, sizeof(b), a, cfg_.device_id, session_sid_));
}

bool Device::pop_line(char* buf, size_t n) {
    if (q_count_ == 0 || n == 0) return false;
    strncpy(buf, q_[q_head_], n - 1);
    buf[n - 1] = 0;
    q_head_ = (q_head_ + 1) % kQ;
    q_count_--;
    return true;
}

CommandContext Device::ctx() const {
    CommandContext c;
    c.safety_state = safety_.state();
    c.hardware_control_mode = cfg_.control_enabled || cfg_.direct_mode;
    c.test_active = tests_.active();
    c.extended_mode = extended_mode_;
    return c;
}

void Device::restore_runtime_limits(const RuntimeLimits& r) {
    if (runtime_limits_validate(r)) return;
    nvs_restored_ = true;
    Limits l = runtime_limits_to_limits(r, lim_);
    // A stored configuration can never raise the speed ceiling above the build's verified operating range (an older backend once persisted 20000-30000 here, which also
    // moved the overspeed trip to 1.2x that value). It may lower it.
    const float ceil_rpm = cfg_.nominal_max_rpm > 0.0f ? cfg_.nominal_max_rpm : 3000.0f;
    if (l.max_rpm > ceil_rpm) l.max_rpm = ceil_rpm;
    // Likewise the duty cap: a stored configuration may lower the build's cap (70 % effective PWM limit) but never raise it at boot.
    if (l.max_duty_pct > lim_.max_duty_pct) l.max_duty_pct = lim_.max_duty_pct;
    set_limits(l);             // motion is NOT approved by this; the version is not remembered either (an old configuration cannot be replayed: it is bound to its session)
}

void Device::handle_cfg(const char* line, uint32_t now_ms) {
    char b[96];
    CfgMsg m;
    const char* why = parse_cfg(line, &m);
    uint16_t ver = 0;
    if (!why) {
        ver = m.lim.version;
        char canon[200];
        cfg_canonical(m, canon, sizeof(canon));
        why = auth_.enabled() ? auth_.verify_message(canon, m.sid, m.seq, m.mac, now_ms) : "NO_SECURE_SESSION";     // only an authenticated session may configure limits
        if (!why) why = runtime_limits_validate(m.lim);
        if (!why && m.lim.max_rpm > (cfg_.nominal_max_rpm > 0.0f ? cfg_.nominal_max_rpm : 3000.0f)) why = "RPM_ABOVE_OPERATING_RANGE";
        if (!why && m.lim.version <= cfg_ver_) why = "VERSION_NOT_NEWER";                                              // no rollback or silent re-apply of an old configuration
        if (!why) {
            set_limits(runtime_limits_to_limits(m.lim, lim_));
            cfg_runtime_valid_ = true; cfg_ver_ = m.lim.version;
            if (cfg_.persist_cfg) cfg_.persist_cfg(m.lim);
        }
    }
    queue_line(b, encode_cfg_ack(b, sizeof(b), ver, why == nullptr, why ? why : "OK"));
}

static bool extract_json_str(const char* s, const char* key, char* out, size_t cap) {
    char pat[24];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char* p = strstr(s, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ') p++;
    if (*p != '"') return false;
    p++;
    size_t n = 0;
    while (*p && *p != '"') {
        if (*p == '\\' || (unsigned char)*p < 0x20 || n + 1 >= cap) return false;
        out[n++] = *p++;
    }
    if (*p != '"') return false;
    out[n] = 0;
    return true;
}

static bool extract_json_u32(const char* s, const char* key, uint32_t* out) {
    char pat[24];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char* p = strstr(s, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ') p++;
    char* end = nullptr;
    unsigned long v = strtoul(p, &end, 10);
    if (end == p) return false;
    *out = (uint32_t)v;
    return true;
}

// Wi-Fi frames that carry a passphrase (wifi_cfg, wifi_stage) are authenticated with MAC version 2: the HMAC covers EVERY field the frame acts on, in a canonical
// string whose fields are length-prefixed (byte lengths), so no value can shift into a neighbouring field whatever characters it holds:
//   <tag>|<id>|<seq>|<sid>|<len>:<ssid>|<len>:<pass>|<len>:<base>[|<trial seconds>]      tag = "wifi2" (wifi_cfg) or "wstage2" (wifi_stage)
// Version 1 (no passphrase, "|"-joined fields) let anyone able to alter a frame in transit swap the passphrase and keep a valid MAC, and let an SSID containing "|"
// collide with a different SSID/URL pair. A frame without "v":2 is therefore refused (WIFI_MAC_V2_REQUIRED) and never verified; there is no fallback. The host learns
// this from the "wm" field of ota_info and, for a device that does not report it, refuses to send a passphrase unless an administrator explicitly allows the legacy format.
static bool wifi_canon_v2(char* out, size_t n, const char* tag, uint32_t id, uint32_t seq, const char* sid, const char* ssid, const char* pass, const char* base,
                          bool with_trial, uint32_t trial_s) {
    const int w = snprintf(out, n, "%s|%lu|%lu|%s|%u:%s|%u:%s|%u:%s", tag, (unsigned long)id, (unsigned long)seq, sid, (unsigned)strlen(ssid), ssid, (unsigned)strlen(pass), pass,
                           (unsigned)strlen(base), base);
    if (w < 0 || (size_t)w >= n) return false;
    if (!with_trial) return true;
    const int x = snprintf(out + w, n - (size_t)w, "|%lu", (unsigned long)trial_s);
    return x >= 0 && (size_t)x < n - (size_t)w;
}

static const char* wifi_mac_version_reason(const char* line) {
    uint32_t v = 0;
    if (!extract_json_u32(line, "v", &v)) return "WIFI_MAC_V2_REQUIRED";                  // absent: a version 1 frame
    return v == 2 ? nullptr : (v == 1 ? "WIFI_MAC_V2_REQUIRED" : "BAD_WIFI_MSG");
}

// Staged Wi-Fi network frames: wifi_stage (try a new network), wifi_commit (make it permanent), wifi_scan (list nearby networks). Same authentication as every other
// host request: authenticated session, matching session id, fresh sequence number and an HMAC over a canonical string. Staging also needs a stopped drive because it
// drops the link (losing the session stops a running motor anyway); commit and scan never interrupt the link.
void Device::handle_wifi_frame(const char* ty, const char* line, uint32_t now_ms) {
    uint32_t id = 0, seq = 0, tr = 0;
    char sid[33] = "", mac[33] = "", ssid[34] = "", pass[66] = "", base[130] = "", canon[400];
    const bool stage = strcmp(ty, "wifi_stage") == 0, commit = strcmp(ty, "wifi_commit") == 0;
    const char* why = (!extract_json_u32(line, "id", &id) || !extract_json_u32(line, "seq", &seq)
                       || !extract_json_str(line, "sid", sid, sizeof(sid)) || !extract_json_str(line, "m", mac, sizeof(mac))) ? "BAD_WIFI_MSG" : nullptr;
    if (!why && !cfg_.wifi_stage_supported) why = "WIFI_STAGE_UNSUPPORTED";
    if (!why && !auth_.enabled()) why = "NO_SECURE_SESSION";
    if (!why && (!session_active_ || (session_sid_[0] && strcmp(sid, session_sid_) != 0))) why = "WRONG_SESSION";
    if (stage) {
        if (!why && (!extract_json_str(line, "ssid", ssid, sizeof(ssid)) || !extract_json_str(line, "pass", pass, sizeof(pass)) || !extract_json_str(line, "base", base, sizeof(base)))) why = "BAD_WIFI_MSG";
        extract_json_u32(line, "tr", &tr);                                              // optional trial length in seconds (0 / absent = default)
        if (!why) why = wifi_mac_version_reason(line);
        if (!why && !wifi_canon_v2(canon, sizeof(canon), "wstage2", id, seq, sid, ssid, pass, base, true, tr)) why = "BAD_WIFI_MSG";
    } else {
        snprintf(canon, sizeof(canon), "%s|%lu|%lu|%s", commit ? "wcommit" : "wscan", (unsigned long)id, (unsigned long)seq, sid);
    }
    if (!why) why = auth_.verify_message(canon, sid, seq, mac, now_ms);
    if (!why && stage) why = drive_.mode() != DriveMode::IDLE ? "MOTOR_NOT_STOPPED" : wifi_stage_check(ssid, pass, base, tr);
    if (!why) {
        if (stage) { if (!cfg_.on_wifi_stage || !cfg_.on_wifi_stage(ssid, pass, base, tr, cfg_.sys_ctx)) why = "WIFI_STAGE_FAILED"; }
        else if (commit) { if (!cfg_.on_wifi_commit || !cfg_.on_wifi_commit(cfg_.sys_ctx)) why = "NO_TRIAL"; }
        else { if (!cfg_.on_wifi_scan || !cfg_.on_wifi_scan(cfg_.sys_ctx)) why = "SCAN_BUSY"; }
    }
    Ack a = {id, why ? AckStatus::REJECTED : AckStatus::ACCEPTED, why ? why : "OK"};
    queue_ack(a);
}

// Raw acoustic capture control frames: cap_start (arm a bounded capture) and cap_stop (cancel it). Same authentication as every other host request (authenticated session,
// matching session id, fresh sequence number, HMAC over a canonical string). They need NO motor state: capturing while the motor runs at speed is the point, and nothing
// here reads or changes the drive. The capture itself is produced by the platform through the cap_* callbacks.
void Device::handle_capture_frame(const char* ty, const char* line, uint32_t now_ms) {
    uint32_t id = 0, seq = 0, n = 0, ev = 0;
    char sid[33] = "", mac[33] = "", cid[16] = "", canon[160];
    const bool start = strcmp(ty, "cap_start") == 0;
    const char* why = (!extract_json_u32(line, "id", &id) || !extract_json_u32(line, "seq", &seq)
                       || !extract_json_str(line, "sid", sid, sizeof(sid)) || !extract_json_str(line, "m", mac, sizeof(mac))) ? "BAD_CAP_MSG" : nullptr;
    if (!why && !cfg_.capture_supported) why = "CAPTURE_UNSUPPORTED";
    if (!why && !auth_.enabled()) why = "NO_SECURE_SESSION";
    if (!why && (!session_active_ || (session_sid_[0] && strcmp(sid, session_sid_) != 0))) why = "WRONG_SESSION";
    if (start) {
        if (!why && (!extract_json_str(line, "cid", cid, sizeof(cid)) || !extract_json_u32(line, "n", &n) || !extract_json_u32(line, "ev", &ev))) why = "BAD_CAP_MSG";
        snprintf(canon, sizeof(canon), "capstart|%lu|%lu|%s|%lu|%lu|%s", (unsigned long)id, (unsigned long)seq, sid, (unsigned long)n, (unsigned long)ev, cid);
    } else {
        snprintf(canon, sizeof(canon), "capstop|%lu|%lu|%s", (unsigned long)id, (unsigned long)seq, sid);
    }
    if (!why) why = auth_.verify_message(canon, sid, seq, mac, now_ms);
    if (!why) {
        if (start) why = cfg_.cap_start ? cfg_.cap_start(cid, n, ev, now_ms, cfg_.sys_ctx) : "CAPTURE_UNSUPPORTED";
        else if (cfg_.cap_stop) cfg_.cap_stop(true, "OPERATOR_CANCEL", now_ms, cfg_.sys_ctx);
    }
    Ack a = {id, why ? AckStatus::REJECTED : AckStatus::ACCEPTED, why ? why : "OK"};
    queue_ack(a);
}

// Session renewal ("renew"): extends the live authenticated session in place. MAC = HMAC(sk, "renew|id|seq|sid|ttl")[:32 hex], same counter and sid rules as every
// other authenticated message. It never ends, replaces or restarts the session, so a running drive keeps running. A rejected renew leaves the session untouched.
void Device::handle_renew(const char* line, uint32_t now_ms) {
    uint32_t id = 0, seq = 0, ttl = 0;
    char sid[33] = "", mac[33] = "", canon[96];
    const char* why = (!extract_json_u32(line, "id", &id) || !extract_json_u32(line, "seq", &seq) || !extract_json_u32(line, "ttl", &ttl)
                       || !extract_json_str(line, "sid", sid, sizeof(sid)) || !extract_json_str(line, "m", mac, sizeof(mac))) ? "BAD_RENEW_MSG" : nullptr;
    if (!why && !auth_.enabled()) why = "NO_SECURE_SESSION";
    if (!why && (!session_active_ || (session_sid_[0] && strcmp(sid, session_sid_) != 0))) why = "WRONG_SESSION";
    if (!why && ttl < 1000u) why = "BAD_TTL";
    snprintf(canon, sizeof(canon), "renew|%lu|%lu|%s|%lu", (unsigned long)id, (unsigned long)seq, sid, (unsigned long)ttl);
    if (!why) why = auth_.verify_message(canon, sid, seq, mac, now_ms);
    if (!why) auth_.renew(ttl, now_ms);
    Ack a = {id, why ? AckStatus::REJECTED : AckStatus::ACCEPTED, why ? why : "OK"};
    queue_ack(a);
}

void Device::set_wifi_state(bool trial, uint32_t left_s, const char* active_ssid) {
    wifi_trial_ = trial; wifi_left_s_ = left_s;
    strncpy(wifi_act_, active_ssid ? active_ssid : "", sizeof(wifi_act_) - 1);
    wifi_act_[sizeof(wifi_act_) - 1] = 0;
}

void Device::on_line(const char* line, uint32_t now_ms) {
    if (is_cfg_line(line)) { handle_cfg(line, now_ms); return; }
    if (is_ota_line(line)) { handle_ota(line, now_ms); return; }
    {
        char ty2[16] = "";
        if (extract_json_str(line, "t", ty2, sizeof(ty2)) && (strcmp(ty2, "wifi_stage") == 0 || strcmp(ty2, "wifi_commit") == 0 || strcmp(ty2, "wifi_scan") == 0)) {
            handle_wifi_frame(ty2, line, now_ms);
            return;
        }
        if (strcmp(ty2, "renew") == 0) { handle_renew(line, now_ms); return; }
        if (ty2[0] == 'c' && (strcmp(ty2, "cap_start") == 0 || strcmp(ty2, "cap_stop") == 0)) {
            handle_capture_frame(ty2, line, now_ms);
            return;
        }
    }
    {
        char ty[16] = "";
        if (extract_json_str(line, "t", ty, sizeof(ty)) && (strcmp(ty, "sys") == 0 || strcmp(ty, "wifi_cfg") == 0)) {
            uint32_t id = 0, seq = 0;
            char sid[33] = "", mac[33] = "";
            const char* why = (!extract_json_u32(line, "id", &id) || !extract_json_u32(line, "seq", &seq)
                               || !extract_json_str(line, "sid", sid, sizeof(sid)) || !extract_json_str(line, "m", mac, sizeof(mac)))
                                  ? "BAD_SYS_MSG" : nullptr;
            if (!why && !auth_.enabled()) why = "NO_SECURE_SESSION";
            if (!why && (!session_active_ || (session_sid_[0] && strcmp(sid, session_sid_) != 0))) why = "WRONG_SESSION";
            if (strcmp(ty, "sys") == 0) {
                char cmd[24] = "";
                if (!why && !extract_json_str(line, "cmd", cmd, sizeof(cmd))) why = "BAD_CMD";
                char canon[160];
                snprintf(canon, sizeof(canon), "sys|%lu|%lu|%s|%s", (unsigned long)id, (unsigned long)seq, sid, cmd);
                if (!why) why = auth_.verify_message(canon, sid, seq, mac, now_ms);
                if (!why && drive_.mode() != DriveMode::IDLE) why = "MOTOR_NOT_STOPPED";
                // Selecting the other image slot changes what the next boot runs, so it needs the same machine state as an update (measured standstill, no motor
                // supply, no latched trip) and cannot interrupt a running update. It stays possible while the new image is still unconfirmed: that is its purpose.
                if (!why && strcmp(cmd, "ota_rollback") == 0) why = ota_active_ ? "OTA_BUSY" : maintenance_block_reason(now_ms);
                Ack a = {id, why ? AckStatus::REJECTED : AckStatus::ACCEPTED, why ? why : "OK"};
                queue_ack(a);
                if (!why && cfg_.on_sys_cmd) cfg_.on_sys_cmd(cmd, cfg_.sys_ctx);
            } else {
                char ssid[34] = "", pass[66] = "", base[130] = "";
                if (!why && (!extract_json_str(line, "ssid", ssid, sizeof(ssid))
                             || !extract_json_str(line, "pass", pass, sizeof(pass))
                             || !extract_json_str(line, "base", base, sizeof(base)))) why = "BAD_WIFI_MSG";
                char canon[400];
                if (!why) why = wifi_mac_version_reason(line);
                if (!why && !wifi_canon_v2(canon, sizeof(canon), "wifi2", id, seq, sid, ssid, pass, base, false, 0)) why = "BAD_WIFI_MSG";
                if (!why) why = auth_.verify_message(canon, sid, seq, mac, now_ms);
                // Saving the credentials writes flash while the main mutex is held, and the control task only waits 5 ms for that mutex before it forces the outputs off: during a run
                // that is a motor outage. Same standstill rule as wifi_stage and the sys frames.
                if (!why && drive_.mode() != DriveMode::IDLE) why = "MOTOR_NOT_STOPPED";
                Ack a = {id, why ? AckStatus::REJECTED : AckStatus::ACCEPTED, why ? why : "OK"};
                queue_ack(a);
                if (!why && cfg_.on_wifi_cfg) cfg_.on_wifi_cfg(ssid, pass, base, cfg_.sys_ctx);
            }
            return;
        }
    }
    {   // authenticated-session handshake lines (hello / auth) never reach the command parser
        char out[kLine], sid[33];
        const int r = auth_.handle(line, now_ms, out, sizeof(out), sid);
        if (r) {
            queue_line(out, strlen(out));
            if (r == 2 && !begin_session(sid)) auth_.end();
            return;
        }
    }
    ParsedCommand pc;
    const char* err = parse_command(line, &pc);
    if (err) {
        // Unparseable: we have no id to ack against; report as an id-0 rejection.
        Ack a = {0, AckStatus::REJECTED, err};
        queue_ack(a);
        return;
    }
    pc.cmd.authorized = (pc.key[0] != 0) && (strncmp(pc.key, cfg_.key, sizeof(cfg_.key)) == 0);
    if (cfg_.relaxed_interlocks && pc.key[0] != 0 && strncmp(pc.key, "wrong", 5) != 0) {
        pc.cmd.authorized = true;
    }
    if (cfg_.direct_mode && !auth_.enabled() && pc.cmd.type != CmdType::STOP) {
        Ack a = {pc.cmd.id, AckStatus::REJECTED, "NO_SECURE_SESSION"};
        queue_ack(a);
        return;
    }
    if (auth_.enabled()) {
        // Authenticated mode: the plaintext key is ignored. Every non-STOP command must carry a valid MAC of the live session and a fresh counter. STOP is never refused.
        const char* bad = auth_.verify_command(pc.cmd.id, cmd_type_name(pc.cmd.type), pc.cmd.param, pc.cmd.param2, pc.cmd.param3, pc.cmd.ttl_ms, pc.cmd.seq, pc.cmd.age_ms, pc.sid, pc.mac, now_ms);
        pc.cmd.authorized = (bad == nullptr);
        if (bad && pc.cmd.type != CmdType::STOP) { Ack a = {pc.cmd.id, AckStatus::REJECTED, bad}; queue_ack(a); return; }
    }

    // Session binding (strict mode): every command except STOP must belong to the live authenticated session. A command captured in an earlier session, or sent
    // before a session exists (for example right after a reboot), is rejected before it reaches the validator. STOP is never refused.
    if ((!cfg_.relaxed_interlocks || cfg_.direct_mode || auth_.enabled()) && pc.cmd.type != CmdType::STOP) {
        const char* why = nullptr;
        if (!session_active_) why = "NO_SECURE_SESSION";
        else if (session_sid_[0] && strcmp(pc.sid, session_sid_) != 0) why = "WRONG_SESSION";
        if (why) { Ack a = {pc.cmd.id, AckStatus::REJECTED, why}; queue_ack(a); return; }
    }

    Ack ack = validator_.validate(pc.cmd, ctx());
    if (pc.cmd.type == CmdType::STOP && validator_.last_was_duplicate()) {
        // STOP always works: an id that collides with ANY cached acknowledgement (a retried STOP, or a host that restarted its id counter) still stops the drive.
        // Stopping is idempotent; the acknowledgements say what happened now, not what the cached id once meant.
        execute(pc.cmd, now_ms);
        Ack a = {pc.cmd.id, AckStatus::ACCEPTED, "OK"};
        queue_ack(a);
        Ack done = {pc.cmd.id, AckStatus::COMPLETED, "STOPPED"};
        queue_ack(done);
        return;
    }
    if (ack.status == AckStatus::ACCEPTED && !validator_.last_was_duplicate()) {
        // Execution may still refuse (e.g. test envelope). Then the ONLY ack sent is the final REJECTED one.
        const char* why = execute(pc.cmd, now_ms);
        if (why) {
            ack.status = AckStatus::REJECTED;
            ack.reason = why;
            validator_.update_cached(ack.id, ack.status, ack.reason);
        }
    }
    queue_ack(ack);
    if (ack.status == AckStatus::ACCEPTED && (pc.cmd.type == CmdType::STOP || pc.cmd.type == CmdType::SET_RAMP || pc.cmd.type == CmdType::SET_PWM || pc.cmd.type == CmdType::SET_OPMODE) && !validator_.last_was_duplicate()) {
        Ack done = {pc.cmd.id, AckStatus::COMPLETED, pc.cmd.type == CmdType::STOP ? "STOPPED" : (pc.cmd.type == CmdType::SET_OPMODE ? "OPMODE_APPLIED" : "SETPOINT_APPLIED")};
        validator_.update_cached(done.id, done.status, done.reason);
        queue_ack(done);
    }
}

void Device::display_info(DisplayInfo* d, uint32_t now_ms) const {
    (void)now_ms;
    d->have_data = have_in_;
    d->rpm = last_in_.rpm; d->rpm_valid = have_in_ && last_in_.rpm_valid && finite_f(last_in_.rpm);
    d->current_a = last_in_.current_a; d->current_valid = have_in_ && last_in_.current_valid && finite_f(last_in_.current_a);
    d->voltage_v = last_in_.voltage_v; d->voltage_valid = have_in_ && last_in_.voltage_valid && finite_f(last_in_.voltage_v);
    d->housing_c = last_in_.housing_c; d->housing_valid = have_in_ && last_in_.housing_valid && finite_f(last_in_.housing_c);
    d->acc_mag_g = last_in_.acc_mag_g; d->acc_valid = have_in_ && last_in_.acc_valid && finite_f(last_in_.acc_mag_g);
    d->dbfs = last_in_.audio.dbfs;
    d->audio_valid = have_in_ && last_in_.audio.valid && finite_f(last_in_.audio.dbfs);
    d->duty_pct = last_out_.duty_pct;
    for (int i = 0; i < 5; i++) d->sensor_states[i] = have_in_ ? last_in_.sensor_states[i] : 0;
    d->rfid_health = have_in_ ? last_in_.rfid_health : 0;
    d->wifi_ok = have_in_ ? last_in_.wifi_ok : false;
    d->state = safety_.state(); d->reason = safety_.reason();
    const char* blk = (cfg_.relaxed_interlocks && !cfg_.direct_mode) ? "" : start_blocked_reason(now_ms);
    d->start_block = blk ? blk : "";
    const DriveMode m = drive_.mode();
    d->drive = m == DriveMode::IDLE ? "IDLE" : (m == DriveMode::OPEN_LOOP ? "OPEN_LOOP" : "CLOSED_LOOP");
}

void Device::submit_rfid_tap(const RfidEvent& ev, float target_rpm) {
    if (!ev.emitted) return;
    RfidEvent copy = ev;
    float applied_target_rpm = 0.0f;
    if (copy.request_stop) {
        if (drive_.mode() != DriveMode::IDLE) stop_reason_ = "LOCAL_RFID_STOP";
        rfid_drive_ = false;
        drive_.stop();
        cancel_test_for_manual_command();
    } else if (copy.request_start) {
        const bool latched = (safety_.state() == SafetyState::EMERGENCY_STOP);
        // Same gate as a host START (essential feedback valid, supply present, no latched trip); only the host session / heartbeat is not required for a local tap in direct mode.
        const char* blk = (!cfg_.relaxed_interlocks || cfg_.direct_mode) ? start_gate_reason(copy.ts_ms, !cfg_.direct_mode) : nullptr;
        const float eff_max_rpm = lim_.max_rpm > 0.0f ? lim_.max_rpm : (cfg_.direct_mode ? (cfg_.nominal_max_rpm > 0.0f ? cfg_.nominal_max_rpm : 3000.0f) : 0.0f);
        const float req_rpm = (target_rpm > 0.0f) ? target_rpm : (copy.target_rpm > 0.0f ? copy.target_rpm : RFID_DEFAULT_TARGET_RPM);
        if (ota_active_ || ota_pending_verify_) {
            copy.action_name = "DENIED"; copy.reason = "OTA_ACTIVE"; copy.request_start = false;
        } else if (latched) {
            copy.action_name = "DENIED"; copy.reason = "PROTECTIVE_TRIP_LATCHED"; copy.request_start = false;
        } else if (!cfg_.control_enabled) {
            copy.action_name = "DENIED"; copy.reason = "CONTROL_DISABLED"; copy.request_start = false;
        } else if (blk) {
            copy.action_name = "DENIED"; copy.reason = blk; copy.request_start = false;
        } else if (eff_max_rpm <= 0.0f) {
            copy.action_name = "DENIED"; copy.reason = "NOT_COMMISSIONED"; copy.request_start = false;
        } else if (!extended_mode_ && req_rpm > lim_.regular_max_rpm) {
            copy.action_name = "DENIED"; copy.reason = "EXTENDED_MODE_REQUIRED"; copy.request_start = false;
        } else if (!(req_rpm > 0.0f && req_rpm <= eff_max_rpm)) {
            copy.action_name = "DENIED"; copy.reason = "RPM_OUT_OF_RANGE"; copy.request_start = false;
        } else {
            if (cfg_.direct_mode && lim_.max_rpm <= 0.0f) {
                Limits eff = lim_;
                eff.max_rpm = eff_max_rpm;
                set_limits(eff);
            }
            if (!drive_.set_speed(req_rpm)) {
                copy.action_name = "DENIED"; copy.reason = "RPM_OUT_OF_RANGE"; copy.request_start = false;
            } else {
                cancel_test_for_manual_command();
                stop_reason_ = "NONE";
                rfid_drive_ = true;
                applied_target_rpm = req_rpm;
                safety_.heartbeat(copy.ts_ms);
                last_hb_ms_ = copy.ts_ms;
                hb_seen_ = true;
            }
        }
    }
    char b[kLine];
    RfidEventFrame rf = {seq_++, copy.ts_ms, "TAP", (uint8_t)copy.reader_health,
                         (uint8_t)(copy.decision == RFID_DEC_START_AUTHORIZED || copy.decision == RFID_DEC_STOP_REQUESTED ? 1u : 0u),
                         copy.tag_hash, copy.action_name, copy.reason, applied_target_rpm};
    queue_line(b, encode_rfid(b, sizeof(b), rf));
}

void Device::report_rfid_health(uint8_t rfid_health, uint32_t now_ms) {
    char b[kLine];
    RfidEventFrame rf = {seq_++, now_ms, "READER_STATUS", rfid_health, 0u, "", "NONE",
                         rfid_health == 1 ? "RFID_READER_OK" : "RFID_READER_UNAVAILABLE", 0.0f};
    queue_line(b, encode_rfid(b, sizeof(b), rf));
}

void Device::set_secure_session(bool v) {
    if (session_active_ && !v && cfg_.capture_supported && cfg_.cap_stop) cfg_.cap_stop(false, "SESSION_LOST", last_step_ms_, cfg_.sys_ctx);     // a capture never outlives the session that started it
    if (session_active_ && !v) { if (drive_.mode() != DriveMode::IDLE) stop_reason_ = "SESSION_LOST"; rfid_drive_ = false; drive_.stop(); tests_.abort("SESSION_LOST"); session_sid_[0] = 0; hb_seen_ = false; safety_.forget_heartbeat(); }      // fail safe: no session, no motion; the dead-man restarts with the next session
    session_active_ = v;
}

bool Device::begin_session(const char* sid) {
    if (!sid || !sid[0] || strlen(sid) > 32) return false;
    if (session_active_ && cfg_.capture_supported && cfg_.cap_stop) cfg_.cap_stop(false, "SESSION_REPLACED", last_step_ms_, cfg_.sys_ctx);
    if (session_active_) { if (drive_.mode() != DriveMode::IDLE) stop_reason_ = "SESSION_REPLACED"; rfid_drive_ = false; drive_.stop(); tests_.abort("SESSION_REPLACED"); hb_seen_ = false; safety_.forget_heartbeat(); }       // a new session never inherits motion or a heartbeat from the old one
    strncpy(session_sid_, sid, sizeof(session_sid_) - 1); session_sid_[sizeof(session_sid_) - 1] = 0;
    session_active_ = true;
    return true;
}

const char* Device::start_blocked_reason(uint32_t now_ms) const { return start_gate_reason(now_ms, true); }

const char* Device::start_gate_reason(uint32_t now_ms, bool host_required) const {
    StartInterlockInputs s;
    const bool rpm_ok = have_in_ && last_in_.rpm_valid && finite_f(last_in_.rpm);
    const bool cur_ok = have_in_ && last_in_.current_valid && finite_f(last_in_.current_a);
    const bool vol_ok = have_in_ && last_in_.voltage_valid && finite_f(last_in_.voltage_v);
    s.initialized = have_in_;
    s.transport_secured = cfg_.transport_secured;
    s.session_active = host_required ? session_active_ : true;
    s.watchdog_active = watchdog_active_;
    s.safety_state = safety_.state();
    s.rpm_valid = rpm_ok; s.current_valid = cur_ok; s.voltage_valid = vol_ok;      // essential feedback ONLY: housing temperature and every optional sensor never gate a start
    s.supply_present = vol_ok && last_in_.voltage_v >= kSupplyPresentV;
    s.telemetry_fresh = have_in_ && (int32_t)(now_ms - last_in_.now_ms) <= (int32_t)kFreshMs;
    s.link_ok = host_required ? (hb_seen_ && (int32_t)(now_ms - last_hb_ms_) < (int32_t)lim_.heartbeat_timeout_ms) : true;
    return start_interlock_reason(s);
}

bool Device::protective_fault_clear(uint32_t now_ms) const {
    // EVERY latched cause must be clear, not only the first one (reset_trip() clears the whole fault mask). The first cause is always in the mask; it is checked
    // explicitly as well so a latch recorded without a mask bit (none today) can never slip through.
    if (!cause_clear(safety_.reason(), now_ms)) return false;
    const uint32_t mask = safety_.fault_mask();
    for (uint8_t r = 1; r < 32; r++)
        if ((mask & (1u << r)) && !cause_clear((TripReason)r, now_ms)) return false;
    return true;
}

bool Device::cause_clear(TripReason reason, uint32_t now_ms) const {
    if (!have_in_ || (uint32_t)(now_ms - last_in_.now_ms) > kFreshMs) return false;
    const bool current_ok = last_in_.current_valid && finite_f(last_in_.current_a);
    const bool voltage_ok = last_in_.voltage_valid && finite_f(last_in_.voltage_v);
    const bool housing_ok = last_in_.housing_valid && finite_f(last_in_.housing_c);
    // An unconfirmed Hall speed (fewer than 3 consistent periods) only matters while pulses arrive; at standstill there is nothing to confirm.
    const bool rpm_ok = last_in_.rpm_valid && finite_f(last_in_.rpm);
    switch (reason) {
        case TripReason::OVER_CURRENT_INSTANT:
        case TripReason::OVER_CURRENT_SUSTAINED:
            return current_ok && last_in_.current_a <= lim_.current_stop_a;
        case TripReason::TEMP_STOP:
            return housing_ok && last_in_.housing_c <= lim_.temp_stop_c;
        case TripReason::VIBRATION:
            // The ADXL345 is a diagnostic (warning-only) sensor: a failed accelerometer must not make a vibration latch impossible to clear.
            if (!(last_in_.vib_valid && finite_f(last_in_.vib_rms_g))) return true;
            return last_in_.vib_rms_g <= lim_.vib_rms_stop_g;
        case TripReason::RPM_LOSS:
        case TripReason::SENSOR_INVALID:
            return current_ok && voltage_ok && rpm_ok;               // essential feedback only (the housing probe is a warning, not a latch cause)
        case TripReason::TEMP_SENSOR_LOST:
            return housing_ok && last_in_.housing_c <= lim_.temp_stop_c;
        case TripReason::MOTOR_POWER_LOST:
            return voltage_ok && last_in_.voltage_v >= kSupplyPresentV;   // power is back; the latch still needs an explicit RESET and a deliberate START afterwards
        case TripReason::VOLTAGE_LOW:
            return voltage_ok && last_in_.voltage_v >= lim_.volt_min_v && last_in_.voltage_v <= lim_.volt_max_v;
        case TripReason::VOLTAGE_HIGH:
            return voltage_ok && last_in_.voltage_v <= lim_.volt_max_v && last_in_.voltage_v >= lim_.volt_min_v;
        case TripReason::HEARTBEAT_LOST:
            // The restored link must be proven by a fresh authenticated heartbeat (hb_seen_ is cleared whenever a session ends).
            return hb_seen_ && (int32_t)(now_ms - last_hb_ms_) < (int32_t)lim_.heartbeat_timeout_ms;   // hb_seen_ is cleared whenever a session ends
        case TripReason::OVERSPEED: {
            const float base = lim_.max_rpm > 0.0f ? lim_.max_rpm : kOverspeedFallbackRpm;
            return rpm_ok && last_in_.rpm <= base * kOverspeedFactor;
        }
        case TripReason::RESET_FAULT:
        case TripReason::OUTPUT_INIT_FAULT:
            return true;   // still needs the existing explicit authenticated reset (and local button outside direct mode)
        case TripReason::NONE:
            return true;
    }
    return false;
}

void Device::cancel_test_for_manual_command() {
    if (!tests_.active()) return;
    tests_.cancel();
    if (test_cmd_valid_) {
        Ack a = {test_cmd_id_, AckStatus::ABORTED, "MANUAL_COMMAND"};
        validator_.update_cached(a.id, a.status, a.reason);
        queue_ack(a);
        test_cmd_valid_ = false;
    }
}

const char* Device::execute(const Command& c, uint32_t now_ms) {
    // An update in progress refuses every motion command in every build (relaxed simulation included), and is reported first. STOP and the rest are never blocked here.
    if (ota_active_ && (c.type == CmdType::START || c.type == CmdType::SET_PWM || c.type == CmdType::SET_SPEED || c.type == CmdType::RUN_TEST)) return "OTA_IN_PROGRESS";
    // A new image that has not passed its first-boot self-test never drives the motor.
    if (ota_pending_verify_ && (c.type == CmdType::START || c.type == CmdType::SET_PWM || c.type == CmdType::SET_SPEED || c.type == CmdType::RUN_TEST)) return "OTA_PENDING_VERIFY";
    // Motor-energising commands need every interlock verified. STOP, HEARTBEAT, ABORT_TEST and RESET_ESTOP are never blocked here.
    if ((!cfg_.relaxed_interlocks || cfg_.direct_mode) &&
        (c.type == CmdType::START || c.type == CmdType::SET_PWM || c.type == CmdType::SET_SPEED || c.type == CmdType::RUN_TEST)) {
        if (const char* why = start_blocked_reason(now_ms)) return why;
    }
    switch (c.type) {
        case CmdType::HEARTBEAT:
            if (c.authorized) {
                safety_.heartbeat(now_ms);
                last_hb_ms_ = now_ms;
                hb_seen_ = true;
            }
            break;
        case CmdType::STOP: {
            if (drive_.mode() != DriveMode::IDLE) stop_reason_ = "OPERATOR_STOP";
            rfid_drive_ = false;
            drive_.stop();
            cancel_test_for_manual_command();
            break;
        }
        case CmdType::SET_SPEED:
            if (!drive_.set_speed(c.param)) return "RPM_OUT_OF_RANGE";
            rfid_drive_ = false;
            cancel_test_for_manual_command();
            stop_reason_ = c.param == 0.0f ? "ZERO_SPEED_REQUEST" : "NONE";
            if (c.authorized) {
                safety_.heartbeat(now_ms);
                last_hb_ms_ = now_ms;
                hb_seen_ = true;
            }
            break;
        case CmdType::SET_RAMP:
            drive_.set_ramp(c.param, c.param2);
            break;
        case CmdType::SET_PWM:
            if (drive_.mode() == DriveMode::IDLE) return "MOTOR_NOT_STARTED";
            rfid_drive_ = false;
            cancel_test_for_manual_command();
            // Keep the controller engaged until zero duty is reached via the configured down-ramp.
            drive_.start_open_loop(c.param);
            break;
        case CmdType::START:
            rfid_drive_ = false;
            cancel_test_for_manual_command();
            drive_.start_open_loop(c.param);
            stop_reason_ = "NONE";
            if (c.authorized) {
                safety_.heartbeat(now_ms);
                last_hb_ms_ = now_ms;
                hb_seen_ = true;
            }
            break;
        case CmdType::RUN_TEST: {
            TestParams p;
            p.target_fraction = c.param2;
            p.hold_ms = (uint32_t)c.param3;
            p.duration_ms = (uint32_t)c.param2;
            const float sp = drive_.target_rpm();
            const bool running = drive_.mode() == DriveMode::CLOSED_LOOP;
            const char* why = tests_.start((TestId)(uint8_t)c.param, p, sp, running, now_ms);
            if (why) return why;
            test_cmd_id_ = c.id; test_cmd_valid_ = true;
            break;
        }
        case CmdType::ABORT_TEST:
            tests_.abort("COMMAND");
            break;
        case CmdType::SET_OPMODE:
            // Changes the permitted range only: never starts, accelerates or retargets the drive. Back to REGULAR is refused (nothing changes) while the commanded target is above the REGULAR ceiling.
            if (c.param == 0.0f) {
                if (drive_.mode() != DriveMode::IDLE && (drive_.target_rpm() > lim_.regular_max_rpm || drive_.duty() > kRegularDutyCapPct)) return "RPM_ABOVE_REGULAR";
                extended_mode_ = false;
            } else {
                extended_mode_ = true;
            }
            { Limits cur = lim_; cur.max_duty_pct = extended_mode_ ? 100.0f : kRegularDutyCapPct; set_limits(cur); }   // the duty ceiling follows the mode; the drive itself is untouched
            break;
        case CmdType::RESET_ESTOP:
            if (!protective_fault_clear(now_ms)) return "FAULT_ACTIVE";
            reset_cmd_id_ = c.id; reset_pending_ = true; reset_deadline_ms_ = now_ms + kResetWindowMs;
            break;
        case CmdType::RFID_ENROLL:
            if (c.param > 0.0f && drive_.mode() != DriveMode::IDLE) return "MOTOR_RUNNING";     // a tap must be able to STOP a running motor: enrolment is only armed while stopped
            rfid_req_kind_ = c.param > 0.0f ? 1 : 2; rfid_req_arg_ = c.param;
            break;
        case CmdType::RFID_REMOVE:
            rfid_req_kind_ = 3; rfid_req_arg_ = c.param;
            break;
        case CmdType::REQUEST_RAW_BURST:
            break;   // raw bursts are produced by the vibration task (not implemented in this layer)
        default:
            break;
    }
    return nullptr;
}

HalOut Device::step(const HalIn& in) {
    float dt = stepped_ ? (float)(uint32_t)(in.now_ms - last_step_ms_) / 1000.0f : 0.01f;
    if (dt < 0.001f) dt = 0.001f;
    if (dt > 0.1f) dt = 0.1f;
    stepped_ = true;
    last_in_ = in; have_in_ = true;
    last_step_ms_ = in.now_ms;
    last_dt_s_ = dt;
    if (auth_.enabled() && auth_.expired(in.now_ms)) { auth_.end(); set_secure_session(false); }      // expiry stops motion in direct mode too; a new authenticated handshake is needed

    // Reset of a latched trip requested by an authorized RESET_ESTOP command: in direct mode the command alone clears it once every cause is gone; elsewhere the local button must also be pressed.
    if (reset_pending_) {
        if ((int32_t)(in.now_ms - reset_deadline_ms_) > 0) {
            reset_pending_ = false;
            Ack a = {reset_cmd_id_, AckStatus::ABORTED, "RESET_TIMEOUT"};
            validator_.update_cached(a.id, a.status, a.reason);
            queue_ack(a);
        } else if (safety_.state() == SafetyState::EMERGENCY_STOP && protective_fault_clear(in.now_ms) && (in.button_pressed || cfg_.direct_mode) &&
                   safety_.reset_trip(true, true)) {     // direct mode: the authorised RESET_ESTOP command alone clears the latch (no local button is wired); the drive stays stopped, nothing restarts
            reset_pending_ = false;
            rfid_drive_ = false;
            drive_.stop();
            Ack a = {reset_cmd_id_, AckStatus::COMPLETED, "RESET"};
            validator_.update_cached(a.id, a.status, a.reason);
            queue_ack(a);
        }
    }

    // Direct operation: a protective stop is not a lock-out. The drive is already stopped by the trip; once EVERY cause has been gone for a full second the trip clears by itself so the
    // operator can simply START again. Nothing restarts on its own: the drive stays IDLE until a new START / SET_SPEED / RFID tap, and a persisting cause keeps the stop in place.
    if (safety_.state() == SafetyState::EMERGENCY_STOP && safety_.reason() != TripReason::OUTPUT_INIT_FAULT && protective_fault_clear(in.now_ms)) {
        if (!auto_clear_armed_) { auto_clear_armed_ = true; auto_clear_since_ms_ = in.now_ms; }
        else if ((uint32_t)(in.now_ms - auto_clear_since_ms_) >= 1000u && safety_.reset_trip(true, true)) {
            auto_clear_armed_ = false; reset_pending_ = false; rfid_drive_ = false; drive_.stop();
        }
    } else {
        auto_clear_armed_ = false;
    }

    SafetyInputs si;
    si.now_ms = in.now_ms;
    si.current_a = in.current_a;   si.current_valid = in.current_valid;
    si.voltage_v = in.voltage_v;   si.voltage_valid = in.voltage_valid;
    si.housing_c = in.housing_c;   si.housing_valid = in.housing_valid;
    si.rpm = in.hall_unconfirmed ? 0.0f : in.rpm;               si.rpm_valid = in.rpm_valid;
    si.rpm_pulse_seen_recently = in.pulse_recent;
    si.vib_rms_g = in.vib_rms_g;   si.vib_valid = in.vib_valid;
    si.duty_pct = drive_.duty();
    // The host dead-man applies in every mode, direct mode included: the backend sends a heartbeat every 0.5 s (always MAC-authenticated inside the session; direct mode refuses
    // any non-STOP command, heartbeat included, without an authenticated session), and when every
    // control link is lost the drive stops and HEARTBEAT_LOST latches. Every electrical, thermal, sensor, rpm-loss and overspeed trip stays enforced and latched in every mode.
    si.hardware_control_mode = cfg_.control_enabled && !(cfg_.direct_mode && rfid_drive_ && !session_active_);
    si.drive_active = drive_.mode() != DriveMode::IDLE;
    SafetyOutput so = safety_.update(si);
    if (so.state == SafetyState::EMERGENCY_STOP) { rfid_drive_ = false; drive_.stop(); }
    // A protective trip stops the drive at once and is held until every latched cause is demonstrably gone (protective_fault_clear). It then clears by itself after 1 s (the
    // auto-clear block above; an OUTPUT_INIT_FAULT never does), or earlier through an authenticated RESET_ESTOP once the causes are gone. Neither restarts the drive: it stays
    // IDLE until a new START.

    // Diagnostic test executor: setpoint override, runs on-device.
    const bool link_ok = (hb_seen_ && (int32_t)(in.now_ms - last_hb_ms_) < (int32_t)lim_.heartbeat_timeout_ms);
    if (tests_.active()) {
        TestTickInput ti = {in.now_ms, so.drive_allowed, link_ok, in.rpm};
        TestTickOutput to = tests_.tick(ti);
        if (to.driver_enable) drive_.set_speed((!extended_mode_ && to.setpoint_rpm > lim_.regular_max_rpm) ? lim_.regular_max_rpm : to.setpoint_rpm); else drive_.stop();
        if (to.event != TestEvent::NONE && test_cmd_valid_) {
            AckStatus s = to.event == TestEvent::COMPLETED ? AckStatus::COMPLETED : AckStatus::ABORTED;
            const char* why = to.event == TestEvent::COMPLETED ? "TEST_DONE" : to.abort_reason;
            Ack a = {test_cmd_id_, s, why};
            validator_.update_cached(a.id, a.status, a.reason);
            queue_ack(a);
            test_cmd_valid_ = false;
        }
    }

    if (ota_active_ && drive_.mode() != DriveMode::IDLE) drive_.stop();          // never reachable through a command (refused above); kept so no path can drive during an update
    DriveOutput d = drive_.update(dt, in.rpm, so.drive_allowed && !ota_active_, in.rpm_valid,
                                  in.rpm_new_pulse, in.voltage_v, in.voltage_valid);

    HalOut out;
    out.driver_enable = so.drive_allowed && !ota_active_ && d.driver_enable;
    out.duty_pct = out.driver_enable ? d.duty_pct : 0.0f;
    out.relay_on = so.drive_allowed && drive_.mode() != DriveMode::IDLE;
    last_out_ = out;

    emit_frames(in);
    return out;
}

// ---------------------------------------------------------------------------------------------------- over-the-air update
// The part of the update gate that is about the machine: fresh measurements, no latched trip, nothing running, the drive stopped and the motor supply absent.
// Shared by an image update and by a slot rollback (both change the image the next boot runs), so neither can run while the motor could move.
const char* Device::maintenance_block_reason(uint32_t now_ms) const {
    if (cfg_.ota_led_bench && cfg_.control_enabled) return "BENCH_PROFILE_INVALID";     // a bench profile with motor control is a build error, never an update path
    if (!have_in_ || (uint32_t)(now_ms - last_in_.now_ms) > kFreshMs) return "TELEMETRY_STALE";
    if (safety_.state() == SafetyState::EMERGENCY_STOP) return "SAFETY_TRIP_LATCHED";  // a restart must never be the way a latched trip is cleared
    if (tests_.active()) return "TEST_ACTIVE";
    if (drive_.mode() != DriveMode::IDLE || drive_.duty() > 0.0f || last_out_.driver_enable || last_out_.relay_on) return "MOTOR_NOT_STOPPED";
    // LED bench profile: no motor, no Hall sensor, no motor supply exist and motion is compiled out, so standstill is a property of the build, not a
    // measurement. Nothing is read or assumed here: the speed and supply checks below do not apply, and no sensor value is invented for them.
    if (cfg_.ota_led_bench) return nullptr;
    if (!last_in_.rpm_valid || !finite_f(last_in_.rpm)) return "SPEED_UNVERIFIED";     // an unavailable speed is never taken as zero
    if (last_in_.pulse_recent || last_in_.rpm > 0.0f) return "MOTOR_TURNING";
    if (!last_in_.voltage_valid || !finite_f(last_in_.voltage_v)) return "SUPPLY_UNVERIFIED";
    if (last_in_.voltage_v >= kSupplyPresentV) return "MOTOR_POWER_CONNECTED";         // bench updates need the motor power stage disconnected
    return nullptr;
}

const char* Device::ota_block_reason(uint32_t now_ms) const {
    if (!cfg_.ota_capable) return "OTA_NOT_CONFIGURED";
    if (ota_active_) return "OTA_BUSY";
    if (ota_pending_verify_) return "PENDING_VERIFY";                                  // this image is not confirmed yet: no second update on top of it
    return maintenance_block_reason(now_ms);
}

void Device::handle_ota(const char* line, uint32_t now_ms) {
    char b[kLine];
    OtaRequest r;
    const char* why = parse_ota(line, &r);
    if (!why) {
        // An update request is authenticated and gated on the machine's state in EVERY build. Neither check reads relaxed_interlocks or direct_mode: those are
        // application settings about the motion start gate and must never decide who may replace the firmware.
        char canon[200];
        ota_canonical(r, canon, sizeof(canon));
        why = auth_.enabled() ? auth_.verify_message(canon, r.sid, r.seq, r.mac, now_ms) : "NO_SECURE_SESSION";     // only the authenticated backend may request an update
        if (!why && (!session_active_ || (session_sid_[0] && strcmp(r.sid, session_sid_) != 0))) why = "WRONG_SESSION";
        if (!why) why = ota_block_reason(now_ms);
    }
    OtaProgress p = {why ? OtaState::REFUSED : OtaState::AUTHORIZED, why ? why : "", 0, 0};
    if (!why) {
        drive_.stop(); tests_.abort("OTA");                                             // already idle (checked above); explicit so the update starts from a stopped drive
        ota_req_ = r; ota_has_req_ = true; ota_active_ = true;
    }
    queue_line(b, encode_ota_status(b, sizeof(b), p, r.rel, r.ver, r.id, seq_++, now_ms));
}

bool Device::take_ota_request(OtaRequest* out) {
    if (!ota_has_req_ || !out) return false;
    *out = ota_req_; ota_has_req_ = false;
    return true;
}

void Device::ota_progress(const OtaProgress& p) {
    char b[kLine];
    queue_line(b, encode_ota_status(b, sizeof(b), p, ota_req_.rel, ota_req_.ver, ota_req_.id, seq_++, have_in_ ? last_in_.now_ms : last_step_ms_));
    if (p.state == OtaState::FAILED) { ota_active_ = false; ota_last_ = "FAILED"; ota_last_ver_ = ota_req_.ver; }   // the running image stays; motion stays refused only by the usual interlocks
}

void Device::set_ota_boot(const char* running, uint32_t inactive_size, bool pending_verify, const char* last_result, const char* last_ver) {
    ota_running_ = running ? running : "?"; ota_psz_ = inactive_size; ota_pending_verify_ = pending_verify;
    ota_last_ = last_result ? last_result : ""; ota_last_ver_ = last_ver ? last_ver : "";
}

void Device::ota_boot_result(OtaState s, const char* why) {
    char b[kLine];
    OtaProgress p = {s, why ? why : "", 0, 0};
    queue_line(b, encode_ota_status(b, sizeof(b), p, "", cfg_.fw_version, 0, seq_++, have_in_ ? last_in_.now_ms : last_step_ms_));
    if (s == OtaState::CONFIRMED) { ota_pending_verify_ = false; ota_last_ = "CONFIRMED"; ota_last_ver_ = cfg_.fw_version; }
}

}  // namespace torqva
