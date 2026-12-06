#include "control/commands.h"

namespace torqva {

Ack CommandValidator::remember(const Ack& a) {
    cache_[cache_head_].ack = a;
    cache_[cache_head_].used = true;
    cache_head_ = (cache_head_ + 1) % kCache;
    if (cache_n_ < kCache) cache_n_++;
    return a;
}

void CommandValidator::update_cached(uint32_t id, AckStatus s, const char* reason) {
    for (int i = 0; i < cache_n_; i++)
        if (cache_[i].used && cache_[i].ack.id == id) { cache_[i].ack.status = s; cache_[i].ack.reason = reason; }
}

Ack CommandValidator::validate(const Command& c, const CommandContext& ctx) {
    duplicate_ = false;
    for (int i = 0; i < cache_n_; i++)
        if (cache_[i].used && cache_[i].ack.id == c.id) { duplicate_ = true; return cache_[i].ack; }

    auto rej = [&](const char* why) { Ack a = {c.id, AckStatus::REJECTED, why}; return remember(a); };
    Ack ok = {c.id, AckStatus::ACCEPTED, "OK"};

    if (c.type == CmdType::UNKNOWN) return rej("UNKNOWN_TYPE");

    // STOP is always honoured immediately.
    if (c.type == CmdType::STOP) return remember(ok);

    (void)ctx;
    if (!ctx.hardware_control_mode && (c.type == CmdType::SET_SPEED || c.type == CmdType::SET_RAMP || c.type == CmdType::SET_PWM || c.type == CmdType::START || c.type == CmdType::RUN_TEST)) {
        return rej("NOT_IN_HARDWARE_CONTROL");
    }

    switch (c.type) {
        case CmdType::HEARTBEAT:
        case CmdType::REQUEST_RAW_BURST:
            break;
        case CmdType::SET_SPEED:
            if (!(c.param >= 0.0f && c.param <= 3.0e38f)) return rej("RPM_OUT_OF_RANGE");
            break;
        case CmdType::SET_OPMODE:
            if (!(c.param == 0.0f || c.param == 1.0f)) return rej("BAD_MODE");
            break;
        case CmdType::SET_RAMP:
            if (!(c.param >= 0.001f && c.param <= 3.0e38f &&
                  c.param2 >= 0.001f && c.param2 <= 3.0e38f))
                return rej("RAMP_OUT_OF_RANGE");
            break;
        case CmdType::SET_PWM:
            if (!(c.param >= 0.0f && c.param <= 100.0f)) return rej("DUTY_OUT_OF_RANGE");
            break;
        case CmdType::START:
            if (!(c.param > 0.0f && c.param <= 100.0f)) return rej("DUTY_OUT_OF_RANGE");
            break;
        case CmdType::RUN_TEST:
            if (ctx.test_active) return rej("TEST_ACTIVE");
            if (!(c.param == 1.0f || c.param == 3.0f || c.param == 4.0f)) return rej("UNKNOWN_TEST");
            break;
        case CmdType::ABORT_TEST:
            break;
        case CmdType::RFID_ENROLL:                      // p = window seconds (0 = cancel); never moves the motor
            if (!(c.param == 0.0f || (c.param >= 3.0f && c.param <= 60.0f))) return rej("BAD_WINDOW");
            break;
        case CmdType::RFID_REMOVE:                      // p = 1-based slot, 0 = every key
            if (!(c.param >= 0.0f && c.param <= 8.0f)) return rej("BAD_SLOT");
            break;
        case CmdType::RESET_ESTOP:
            break;
        default:
            return rej("UNKNOWN_TYPE");
    }

    seq_seen_ = true;
    last_seq_ = c.seq;
    return remember(ok);
}

}  // namespace torqva
