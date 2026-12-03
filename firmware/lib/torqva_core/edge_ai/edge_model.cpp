#include "edge_ai/edge_model.h"
#include "edge_ai/edge_model_data.h"
#include "shared/sha256.h"
#include <math.h>
#include <string.h>

namespace torqva {
namespace edge {

namespace {
namespace md = torqva_edge::model;
struct Layer { const int8_t* w; const int32_t* b; const float* m; int in, out; };
const Layer kNet[4] = {
    {md::kW0, md::kB0, md::kM0, md::kDims[0], md::kDims[1]},
    {md::kW1, md::kB1, md::kM1, md::kDims[1], md::kDims[2]},
    {md::kW2, md::kB2, md::kM2, md::kDims[2], md::kDims[3]},
    {md::kW3, md::kB3, md::kM3, md::kDims[3], md::kDims[4]},
};
constexpr float kClip = 6.0f;
inline float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
}  // namespace

const char* model_version() { return md::kVersion; }
const char* quantization() { return "int8"; }   // INT8 weights and activations, INT32 accumulation, per-channel float requantisation

// Identity of the weights actually compiled into this image: SHA-256 (first 8 bytes, 16 hex) over the dimensions, every weight/bias/scale array, the
// standardisation constants and the thresholds. Two images with the same version string but different weights report different hashes.
const char* model_hash() {
    static char hex[17] = "";
    static bool done = false;
    if (!done) {
        Sha256 c; sha256_init(&c);
        sha256_update(&c, md::kDims, sizeof(md::kDims));
        sha256_update(&c, &md::kInputScale, sizeof(md::kInputScale));
        for (int l = 0; l < 4; l++) {
            const Layer& L = kNet[l];
            sha256_update(&c, L.w, (size_t)L.in * (size_t)L.out * sizeof(int8_t));
            sha256_update(&c, L.b, (size_t)L.out * sizeof(int32_t));
            sha256_update(&c, L.m, (size_t)L.out * sizeof(float));
        }
        sha256_update(&c, md::kMean, sizeof(md::kMean));
        sha256_update(&c, md::kStd, sizeof(md::kStd));
        sha256_update(&c, &md::kRpmMean, sizeof(md::kRpmMean));
        sha256_update(&c, &md::kRpmStd, sizeof(md::kRpmStd));
        sha256_update(&c, md::kThreshold, sizeof(md::kThreshold));
        uint8_t d[32]; sha256_final(&c, d);
        to_hex(d, 8, hex);
        done = true;
    }
    return hex;
}

size_t model_flash_bytes() {
    return sizeof(md::kW0) + sizeof(md::kB0) + sizeof(md::kM0) + sizeof(md::kW1) + sizeof(md::kB1) + sizeof(md::kM1)
         + sizeof(md::kW2) + sizeof(md::kB2) + sizeof(md::kM2) + sizeof(md::kW3) + sizeof(md::kB3) + sizeof(md::kM3)
         + sizeof(md::kMean) + sizeof(md::kStd) + sizeof(md::kThreshold) + sizeof(md::kDims) + 3 * sizeof(float);
}
size_t inference_arena_bytes() { return kModelInputs * sizeof(int8_t) + 32 * sizeof(int8_t) + kFeatures * sizeof(float) + kModelInputs * sizeof(float); }

// The compiled network is structurally usable: the expected topology, finite positive scales and standardisation, finite positive thresholds.
// When this is false no score is ever reported as valid.
bool model_loaded() {
    if (md::kLayers != 4 || md::kDims[0] != kModelInputs || md::kDims[4] != kFeatures) return false;
    for (int l = 0; l < 3; l++) if (md::kDims[l + 1] == 0 || md::kDims[l + 1] > 32) return false;
    if (!(md::kInputScale > 0.0f) || !isfinite(md::kInputScale)) return false;
    for (int l = 0; l < 4; l++) for (int c = 0; c < kNet[l].out; c++) if (!(kNet[l].m[c] > 0.0f) || !isfinite(kNet[l].m[c])) return false;
    for (int i = 0; i < kFeatures; i++) if (!(md::kStd[i] > 0.0f) || !isfinite(md::kStd[i]) || !isfinite(md::kMean[i])) return false;
    if (!(md::kRpmStd > 0.0f) || !isfinite(md::kRpmMean)) return false;
    for (int b = 0; b < 4; b++) if (!(md::kThreshold[b] > 0.0f) || !isfinite(md::kThreshold[b])) return false;
    return true;
}
const char* feature_version() { return md::kFeatureVersion; }
float model_threshold(int b) { return md::kThreshold[b < 0 ? 0 : (b > 3 ? 3 : b)]; }

void standardize(const float* feats, float rpm, float* x) {
    for (int i = 0; i < kFeatures; i++) x[i] = clampf((feats[i] - md::kMean[i]) / md::kStd[i], -kClip, kClip);
    x[kFeatures] = clampf((rpm - md::kRpmMean) / md::kRpmStd, -kClip, kClip);
}

float infer(const float* x, float* recon, int32_t* acc_trace) {
    int8_t a[kModelInputs];
    int8_t nxt[32];
    for (int i = 0; i < kModelInputs; i++) {
        long q = lrintf(x[i] / md::kInputScale);
        a[i] = (int8_t)(q < -127 ? -127 : (q > 127 ? 127 : q));
    }
    float y[kFeatures];
    int tp = 0;
    for (int l = 0; l < 4; l++) {
        const Layer& L = kNet[l];
        const bool last = (l == 3);
        for (int c = 0; c < L.out; c++) {
            int32_t acc = L.b[c];
            const int8_t* wr = L.w + c * L.in;
            for (int i = 0; i < L.in; i++) acc += (int32_t)wr[i] * (int32_t)a[i];
            if (acc_trace) acc_trace[tp++] = acc;
            if (!last) {
                const float v = (float)(acc > 0 ? acc : 0) * L.m[c];
                long q = lrintf(v);
                nxt[c] = (int8_t)(q > 127 ? 127 : q);
            } else {
                y[c] = (float)acc * L.m[c];
            }
        }
        if (!last) memcpy(a, nxt, (size_t)L.out);
    }
    float s = 0.0f;
    for (int i = 0; i < kFeatures; i++) { const float d = y[i] - x[i]; s += d * d; }
    if (recon) memcpy(recon, y, sizeof(y));
    return s / (float)kFeatures;
}

}  // namespace edge
}  // namespace torqva
