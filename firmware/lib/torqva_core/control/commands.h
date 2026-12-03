// Command validation + idempotency. Pure logic. Validation only: execution is the dispatcher's job.
#pragma once
#include <stdint.h>
#include "safety/torqva_limits.h"
#include "safety/safety.h"

namespace torqva {

enum class CmdType : uint8_t {
    HEARTBEAT = 0, SET_SPEED, STOP, START, RUN_TEST, ABORT_TEST, REQUEST_RAW_BURST, RESET_ESTOP, SET_PWM, SET_RAMP, RFID_ENROLL, RFID_REMOVE, SET_OPMODE, UNKNOWN
};

enum class AckStatus : uint8_t { ACCEPTED = 0, REJECTED, COMPLETED, ABORTED };

struct Command {
    uint32_t id;
    CmdType type;
    float param;          // SET_OPMODE: 0 = REGULAR, 1 = EXTENDED | SET_SPEED: rpm | START: duty % | RUN_TEST: test id (1,3,4)
    float param2;         // RUN_TEST: T1 target fraction | T3 duration_ms
    float param3;         // RUN_TEST: T1 hold_ms
    uint32_t ttl_ms;
    uint32_t age_ms;      // time already spent in queue/transit, stamped by the bridge
    uint32_t seq;
    bool authorized;      // set by the comms layer after auth check (token/HMAC: Phase 2)
};

struct Ack {
    uint32_t id;
    AckStatus status;
    const char* reason;   // static string
};

struct CommandContext {
    SafetyState safety_state;
    bool hardware_control_mode;
    bool test_active;
    bool extended_mode;   // operating mode: false = REGULAR (0-2400 rpm), true = EXTENDED (up to the approved max_rpm). RAM only, REGULAR at every boot
};

class CommandValidator {
public:
    explicit CommandValidator(const Limits& l) : lim_(l), last_seq_(0), seq_seen_(false), cache_n_(0), cache_head_(0), duplicate_(false) {}
    void set_limits(const Limits& l) { lim_ = l; }
    // Duplicate id -> the ORIGINAL ack (idempotent). STOP bypasses seq/TTL checks: it is never refused for staleness.
    Ack validate(const Command& c, const CommandContext& ctx);
    // Record the final result of a command (e.g. COMPLETED/ABORTED) so duplicates return it.
    // True if the most recent validate() call was a replay of an already-seen id (must NOT be re-executed).
    bool last_was_duplicate() const { return duplicate_; }
    void update_cached(uint32_t id, AckStatus s, const char* reason);

private:
    static const int kCache = 16;
    struct Entry { Ack ack; bool used; };
    Ack remember(const Ack& a);
    Limits lim_;
    uint32_t last_seq_; bool seq_seen_;
    Entry cache_[kCache];
    int cache_n_, cache_head_;
    bool duplicate_;
};

}  // namespace torqva
