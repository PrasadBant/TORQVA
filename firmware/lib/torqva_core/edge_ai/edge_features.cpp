#include "edge_ai/edge_features.h"
#include <math.h>
#include <string.h>

namespace torqva {
namespace edge {

namespace {
constexpr float kFullScale = 8388608.0f;
constexpr int32_t kClipLevel = 8340000;
enum : int { kClipMinSamples = 2 };
constexpr float kSilenceRms = 2.0e-5f;
constexpr float kEps = 1.0e-12f;
constexpr float kBinHz = 16000.0f / 1024.0f;
enum : int { kFirstBin = 4, kLastBin = 512 };      // spectral statistics use bins [4, 512)
constexpr float kRolloff = 0.85f;
const int kBandEdges[kBands + 1] = {2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 288, 512};

float g_re[kWindow], g_im[kWindow], g_win[kWindow], g_cos[kWindow / 2], g_sin[kWindow / 2], g_p[kWindow / 2 + 1];
float g_inv_sumsq = 1.0f;
bool g_init = false;

void init_tables() {
    const double pi = 3.14159265358979323846;
    double sw = 0.0;
    for (size_t i = 0; i < kWindow; i++) {
        const double w = 0.5 * (1.0 - cos(2.0 * pi * (double)i / (double)(kWindow - 1)));    // symmetric Hann
        g_win[i] = (float)w;
        sw += w;
    }
    g_inv_sumsq = (float)(1.0 / (sw * sw));
    for (size_t k = 0; k < kWindow / 2; k++) {
        g_cos[k] = (float)cos(2.0 * pi * (double)k / (double)kWindow);
        g_sin[k] = (float)-sin(2.0 * pi * (double)k / (double)kWindow);
    }
    g_init = true;
}

void fft1024(float* re, float* im) {
    size_t j = 0;
    for (size_t i = 0; i < kWindow; i++) {
        if (i < j) { float t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
        size_t bit = kWindow >> 1;
        while (j & bit) { j ^= bit; bit >>= 1; }
        j |= bit;
    }
    for (size_t len = 2; len <= kWindow; len <<= 1) {
        const size_t half = len >> 1, step = kWindow / len;
        for (size_t i = 0; i < kWindow; i += len) {
            for (size_t k = 0; k < half; k++) {
                const float wr = g_cos[k * step], wi = g_sin[k * step];
                const size_t a = i + k, b = a + half;
                const float tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
                re[b] = re[a] - tr; im[b] = im[a] - ti;
                re[a] += tr; im[a] += ti;
            }
        }
    }
}
}  // namespace

uint8_t extract_features(const int32_t* words, size_t n, float* out) {
    if (!words || !out || n != kWindow) return Q_BAD_FEATURES;
    if (!g_init) init_tables();
    int clipped = 0;
    float sum = 0.0f;
    for (size_t i = 0; i < kWindow; i++) {
        const int32_t r24 = words[i] >> 8;
        if (r24 >= kClipLevel || -r24 >= kClipLevel) clipped++;
        g_re[i] = (float)r24 / kFullScale;
        sum += g_re[i];
    }
    const float mean = sum / (float)kWindow;
    float s2 = 0.0f, s4 = 0.0f, peak = 0.0f;
    int zc = 0;
    bool prev_neg = false;
    for (size_t i = 0; i < kWindow; i++) {
        const float x = g_re[i] - mean;
        g_re[i] = x;
        const float x2 = x * x;
        s2 += x2; s4 += x2 * x2;
        const float ax = fabsf(x);
        if (ax > peak) peak = ax;
        const bool neg = x < 0.0f;                             // sign-bit transitions, zero counted as non-negative (see features.py: a product test misses crossings through an exact 0.0)
        if (i > 0 && neg != prev_neg) zc++;
        prev_neg = neg;
    }
    const float m2 = s2 / (float)kWindow;
    const float rms = sqrtf(m2);
    if (rms < kSilenceRms) return Q_NO_SIGNAL;
    const float rms_floor = rms > 1.0e-6f ? rms : 1.0e-6f;
    float crest = peak / (rms > 1.0e-9f ? rms : 1.0e-9f);
    if (crest > 100.0f) crest = 100.0f;
    const float m2s = m2 > 1.0e-20f ? m2 : 1.0e-20f;
    out[0] = 20.0f * log10f(rms_floor);
    out[1] = crest;
    out[2] = (float)zc / (float)(kWindow - 1);
    out[3] = (s4 / (float)kWindow) / (m2s * m2s) - 3.0f;

    for (size_t i = 0; i < kWindow; i++) { g_re[i] *= g_win[i]; g_im[i] = 0.0f; }
    fft1024(g_re, g_im);
    for (size_t k = 0; k < kWindow / 2 + 1; k++) g_p[k] = (g_re[k] * g_re[k] + g_im[k] * g_im[k]) * g_inv_sumsq;

    for (int b = 0; b < kBands; b++) {
        float e = 0.0f;
        for (int k = kBandEdges[b]; k < kBandEdges[b + 1]; k++) e += g_p[k];
        out[8 + b] = 10.0f * log10f(e + kEps);
    }
    float total = 0.0f, sum_log = 0.0f, sum_p = 0.0f, wsum = 0.0f;
    for (int k = kFirstBin; k < kLastBin; k++) {
        const float p = g_p[k];
        total += p; sum_p += p; sum_log += logf(p + kEps);
        wsum += ((float)k * kBinHz) * p;
    }
    const int nb = kLastBin - kFirstBin;
    total += kEps;
    out[4] = wsum / total;                                              // centroid (Hz)
    out[5] = expf(sum_log / (float)nb) / (sum_p / (float)nb + kEps);    // flatness
    float ent = 0.0f;
    for (int k = kFirstBin; k < kLastBin; k++) { const float q = g_p[k] / total; ent -= q * logf(q + kEps); }
    out[6] = ent / logf((float)nb);                                     // normalised entropy
    const float thr = kRolloff * total;
    float cs = 0.0f;
    int below = 0;
    for (int k = kFirstBin; k < kLastBin; k++) { cs += g_p[k]; if (cs < thr) below++; else break; }
    out[7] = (float)(below + kFirstBin) * kBinHz;                       // roll-off (Hz)
    for (int i = 0; i < kFeatures; i++) if (!isfinite(out[i])) return Q_BAD_FEATURES;
    return clipped >= kClipMinSamples ? Q_CLIPPED : Q_OK;
}

size_t workspace_bytes() { return sizeof(g_re) + sizeof(g_im) + sizeof(g_win) + sizeof(g_cos) + sizeof(g_sin) + sizeof(g_p); }

}  // namespace edge
}  // namespace torqva
