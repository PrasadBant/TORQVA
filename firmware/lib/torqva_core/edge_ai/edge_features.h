// Edge Neural AI feature extraction (edge_feat_v1): the firmware twin of backend/torqva/edge_ai/features.py.
// Same sampling rate, window length, Hann window, FFT scaling, band edges, units and logarithms. Parity is tested against golden vectors.
// Relative dBFS only: never dB SPL. Fixed static workspace (about 17 KB); NOT re-entrant: call from one task.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {
namespace edge {

constexpr size_t kWindow = 1024;
enum : int { kFeatures = 22, kBands = 14, kModelInputs = 23 };   // kModelInputs = kFeatures + speed context

enum Quality : uint8_t { Q_OK = 0, Q_NO_SIGNAL = 1, Q_CLIPPED = 2, Q_NO_SPEED = 3, Q_STOPPED = 4, Q_BAD_FEATURES = 5 };

// Features of one window of INMP441 words (24-bit signed, MSB-aligned in 32 bits). `out` must hold kFeatures floats.
// Returns Q_OK; Q_CLIPPED (features are valid, the caller decides); or Q_NO_SIGNAL / Q_BAD_FEATURES (out is not valid).
uint8_t extract_features(const int32_t* words, size_t n, float* out);
// Bytes of the extractor's static workspace (FFT buffers, window and twiddle tables): the feature stage's fixed RAM cost.
size_t workspace_bytes();

}  // namespace edge
}  // namespace torqva
