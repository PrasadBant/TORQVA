// Edge Neural AI: per-window orchestration on the device (features -> standardise -> INT8 inference -> scoring with persistence).
// ADVISORY AND DIAGNOSTIC ONLY. This class never touches the drive, the safety monitor or any command path; its only output is an EdgeSnapshot that
// the telemetry layer may report. Host-testable (no Arduino dependency). The state machine is the twin of backend/torqva/edge_ai/scoring.py.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "edge_ai/edge_types.h"
#include "edge_ai/edge_features.h"

namespace torqva {

class EdgeAi {
public:
    EdgeAi();
    // Optional microsecond clock for the timing instrumentation (null: durations read 0). Never used for any decision.
    void set_micros(uint32_t (*fn)()) { micros_ = fn; }
    // Process one analysis window. Never blocks, never allocates. rpm_valid=false -> state UNAVAILABLE with quality NO_SPEED_CONTEXT.
    void submit(const int32_t* words, size_t n, float rpm, bool rpm_valid, uint32_t now_ms);
    // Score a feature vector computed elsewhere (tests / parity): same decision path as submit() after feature extraction.
    void submit_features(const float* feats, uint8_t quality, float rpm, bool rpm_valid, uint32_t now_ms);
    void note_dropped() { snap_.dropped++; }
    const EdgeSnapshot& snapshot() const { return snap_; }
    const float* last_features() const { return feats_; }
    void reset();

private:
    void finish(uint8_t state, uint8_t quality, float norm, float mse, float thr, uint8_t bin, float rpm, uint32_t now_ms, bool valid);
    EdgeSnapshot snap_;
    float feats_[edge::kFeatures];
    int over_, under_;
    uint8_t state_;
    uint32_t (*micros_)();
    uint32_t t_feat_us_, t_inf_us_;
};

}  // namespace torqva
