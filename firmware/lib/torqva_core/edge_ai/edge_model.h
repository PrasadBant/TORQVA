// Edge Neural AI model runtime: a fully connected INT8 network (INT8 weights, INT32 accumulation, per-channel float requantisation, ReLU).
// Deliberately the only two operators the exported model uses (Gemm + ReLU), so it needs no inference library and no dynamic memory.
// Weights live in the generated edge_model_data.h (flash). Bit-exact twin of backend/torqva/edge_ai/model.py Int8Model.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "edge_ai/edge_features.h"

namespace torqva {
namespace edge {

constexpr int kAccTotal = 8 + 3 + 8 + 22;   // INT32 accumulators across the four layers (parity trace)

const char* model_version();
const char* feature_version();
const char* quantization();   // "int8"
const char* model_hash();     // 16 hex: SHA-256 prefix over the compiled weights, scales, standardisation and thresholds
bool model_loaded();
size_t model_flash_bytes();       // bytes of the compiled model constants (weights, biases, scales, standardisation, thresholds) in flash
size_t inference_arena_bytes();   // scratch the INT8 forward pass uses per call (stack, no heap): activations, output and the standardised input          // the compiled network is structurally usable; false -> no valid score is ever reported
float model_threshold(int speed_bin);
// Standardise features + speed context into the model input (+-6 sigma clip).
void standardize(const float* feats, float rpm, float* x);
// Run the network on a standardised input (kModelInputs floats). Returns the reconstruction MSE over the kFeatures outputs.
// `recon` (kFeatures floats) and `acc_trace` (kAccTotal int32) are optional.
float infer(const float* x, float* recon, int32_t* acc_trace);

}  // namespace edge
}  // namespace torqva
