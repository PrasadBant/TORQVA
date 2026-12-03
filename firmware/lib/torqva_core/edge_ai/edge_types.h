// Edge Neural AI: plain data shared between the inference module, the device telemetry and the platform glue. No dependencies.
// This module is advisory and diagnostic only. Nothing in it can command the motor, and no motor path reads it.
#pragma once
#include <stdint.h>

namespace torqva {

// Latest result of the on-device acoustic neural anomaly detector (zero-initialised = no Edge AI in this build / no window yet).
struct EdgeSnapshot {
    bool     available;      // an Edge AI module is compiled in and has processed at least one window
    bool     valid;          // the latest window produced a usable neural score
    uint8_t  state;          // 0 UNAVAILABLE, 1 NOT_RUNNING, 2 NORMAL, 3 SUSPECT, 4 ANOMALY
    uint8_t  quality;        // 0 OK, 1 NO_SIGNAL, 2 CLIPPED, 3 NO_SPEED_CONTEXT, 4 MOTOR_STOPPED, 5 BAD_FEATURES
    uint8_t  severity;       // 0 none, 1 mild (1-2x threshold), 2 moderate (2-4x), 3 strong (>=4x)
    uint8_t  speed_bin;      // speed regime whose threshold applied
    float    norm_score;     // reconstruction error / healthy reference of the speed regime (>= 1.0: unfamiliar sound). NOT a fault probability
    float    mse;            // raw reconstruction error in standardised feature space
    float    threshold;      // raw threshold of the regime
    float    rpm;            // speed context used
    uint32_t window_ts_ms;   // device time when the window completed
    uint32_t window_count;   // windows processed since boot
    uint32_t dropped;        // windows lost (wrong length or unavailable)
    uint32_t feature_us;     // feature extraction time of the latest window (0 when no microsecond clock was provided)
    uint32_t inference_us;   // neural inference time of the latest window
    uint32_t max_total_us;   // worst-case total processing time since boot
    const char* model;           // model version string (static storage), null until the first window
    const char* feature_version; // feature schema version (static storage)
    const char* model_hash;      // 16 hex: SHA-256 prefix of the compiled weights (static storage), null until the first window
    const char* quant;           // quantization of the compiled model, "int8" (static storage)
    bool     model_loaded;       // the compiled network passed its structural check; false -> valid is always false
    uint32_t flash_bytes;        // model constants compiled into flash
    uint32_t ram_bytes;          // fixed RAM of the pipeline: feature workspace + inference arena (static/stack; no heap)
    uint32_t arena_bytes;        // per-inference scratch (stack)
};

}  // namespace torqva
