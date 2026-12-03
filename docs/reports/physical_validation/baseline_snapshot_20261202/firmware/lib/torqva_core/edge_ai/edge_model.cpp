#include "edge_ai/edge_model.h"
#include "edge_ai/edge_model_data.h"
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
