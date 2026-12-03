#include "edge_ai/edge_ai.h"
#include "edge_ai/edge_model.h"
#include <math.h>
#include <string.h>

namespace torqva {

namespace {
// Keep in step with backend/torqva/edge_ai/schema.py (the parity test fails when they drift).
constexpr uint8_t ST_UNAVAILABLE = 0, ST_NOT_RUNNING = 1, ST_NORMAL = 2, ST_SUSPECT = 3, ST_ANOMALY = 4;
constexpr int kPersistEnter = 4, kPersistExit = 6;
constexpr float kExitLevel = 0.85f;
constexpr float kMinRunningRpm = 150.0f;
const float kSpeedBins[5] = {150.0f, 900.0f, 1500.0f, 2100.0f, 3001.0f};

uint8_t speed_bin(float rpm) {
    for (int i = 0; i < 4; i++) if (rpm < kSpeedBins[i + 1]) return (uint8_t)i;
    return 3;
}
uint8_t severity_of(float norm) {
    if (!isfinite(norm) || norm < 1.0f) return 0;
    return norm < 2.0f ? 1 : (norm < 4.0f ? 2 : 3);
}
}  // namespace

EdgeAi::EdgeAi() : snap_(), over_(0), under_(0), state_(ST_UNAVAILABLE), micros_(nullptr), t_feat_us_(0), t_inf_us_(0) {
    memset(feats_, 0, sizeof(feats_));
}

void EdgeAi::reset() {
    const uint32_t dropped = snap_.dropped, worst = snap_.max_total_us;
    memset(&snap_, 0, sizeof(snap_));
    snap_.dropped = dropped; snap_.max_total_us = worst;
    over_ = under_ = 0; state_ = ST_UNAVAILABLE;
}

void EdgeAi::finish(uint8_t state, uint8_t quality, float norm, float mse, float thr, uint8_t bin, float rpm, uint32_t now_ms, bool valid) {
    state_ = state;
    snap_.available = true;
    snap_.model = edge::model_version();
    snap_.feature_version = edge::feature_version();
    snap_.model_hash = edge::model_hash();
    snap_.quant = edge::quantization();
    snap_.model_loaded = edge::model_loaded();
    snap_.flash_bytes = (uint32_t)edge::model_flash_bytes();
    snap_.arena_bytes = (uint32_t)edge::inference_arena_bytes();
    snap_.ram_bytes = (uint32_t)(edge::workspace_bytes() + edge::inference_arena_bytes());
    snap_.valid = valid && snap_.model_loaded;     // never a valid score without a usable model
    snap_.state = state;
    snap_.quality = quality;
    snap_.norm_score = norm;
    snap_.mse = mse;
    snap_.threshold = thr;
    snap_.severity = valid ? severity_of(norm) : 0;
    snap_.speed_bin = bin;
    snap_.rpm = rpm;
    snap_.window_ts_ms = now_ms;
    snap_.window_count++;
    snap_.feature_us = t_feat_us_;
    snap_.inference_us = t_inf_us_;
    const uint32_t total = t_feat_us_ + t_inf_us_;
    if (total > snap_.max_total_us) snap_.max_total_us = total;
}

void EdgeAi::submit(const int32_t* words, size_t n, float rpm, bool rpm_valid, uint32_t now_ms) {
    t_feat_us_ = t_inf_us_ = 0;
    const uint32_t t0 = micros_ ? micros_() : 0;
    const uint8_t q = edge::extract_features(words, n, feats_);
    t_feat_us_ = micros_ ? (uint32_t)(micros_() - t0) : 0;
    if (n != edge::kWindow) snap_.dropped++;
    submit_features(feats_, q, rpm, rpm_valid, now_ms);
}

void EdgeAi::submit_features(const float* feats, uint8_t quality, float rpm, bool rpm_valid, uint32_t now_ms) {
    if (feats != feats_) memcpy(feats_, feats, sizeof(feats_));
    if (!edge::model_loaded()) {                     // no usable network compiled in: report the module, never a score
        over_ = under_ = 0;
        finish(ST_UNAVAILABLE, edge::Q_BAD_FEATURES, 0.0f, 0.0f, 0.0f, 0, rpm_valid && isfinite(rpm) ? rpm : 0.0f, now_ms, false);
        return;
    }
    if (!rpm_valid || !isfinite(rpm)) {
        over_ = under_ = 0;
        finish(ST_UNAVAILABLE, edge::Q_NO_SPEED, 0.0f, 0.0f, 0.0f, 0, 0.0f, now_ms, false);
        return;
    }
    if (quality != edge::Q_OK) {
        over_ = under_ = 0;
        finish(ST_UNAVAILABLE, quality, 0.0f, 0.0f, 0.0f, 0, rpm, now_ms, false);
        return;
    }
    if (rpm < kMinRunningRpm) {
        over_ = under_ = 0;
        finish(ST_NOT_RUNNING, edge::Q_STOPPED, 0.0f, 0.0f, 0.0f, 0, rpm, now_ms, false);
        return;
    }
    float x[edge::kModelInputs];
    edge::standardize(feats_, rpm, x);
    const uint32_t t1 = micros_ ? micros_() : 0;
    const float mse = edge::infer(x, nullptr, nullptr);
    t_inf_us_ = micros_ ? (uint32_t)(micros_() - t1) : 0;
    if (!isfinite(mse)) {
        over_ = under_ = 0;
        finish(ST_UNAVAILABLE, edge::Q_BAD_FEATURES, 0.0f, 0.0f, 0.0f, 0, rpm, now_ms, false);
        return;
    }
    const uint8_t bin = speed_bin(rpm);
    const float thr = edge::model_threshold(bin);
    const float norm = mse / thr;
    if (norm >= 1.0f) { over_++; under_ = 0; }
    else if (norm < kExitLevel) { under_++; over_ = 0; }
    else { over_ = 0; }
    uint8_t st;
    if (state_ == ST_ANOMALY) st = (under_ >= kPersistExit) ? ST_NORMAL : ST_ANOMALY;
    else if (over_ >= kPersistEnter) st = ST_ANOMALY;
    else if (norm >= 1.0f) st = ST_SUSPECT;
    else st = ST_NORMAL;
    finish(st, edge::Q_OK, norm, mse, thr, bin, rpm, now_ms, true);
}

}  // namespace torqva
