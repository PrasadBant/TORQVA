#include "sensors/acoustic.h"
#include <math.h>
#include <string.h>

namespace torqva {

namespace {
constexpr float kFullScale24 = 8388608.0f;
constexpr float kPi = 3.14159265358979323846f;
constexpr size_t kFftN = 1024;
constexpr int32_t kClipThreshold24 = 8300000;  // ~98.95% FS

void fft_radix2_1024(float* re, float* im) {
    // Bit-reversal permutation
    size_t j = 0;
    for (size_t i = 0; i < kFftN; i++) {
        if (i < j) {
            float tr = re[i]; re[i] = re[j]; re[j] = tr;
            float ti = im[i]; im[i] = im[j]; im[j] = ti;
        }
        size_t bit = kFftN >> 1;
        while (j & bit) {
            j ^= bit;
            bit >>= 1;
        }
        j |= bit;
    }
    // Iterative Cooley-Tukey butterflies
    for (size_t len = 2; len <= kFftN; len <<= 1) {
        const size_t half = len >> 1;
        const float ang = -2.0f * kPi / (float)len;
        const float wlen_r = cosf(ang);
        const float wlen_i = sinf(ang);
        for (size_t i = 0; i < kFftN; i += len) {
            float wr = 1.0f;
            float wi = 0.0f;
            for (size_t k = 0; k < half; k++) {
                const size_t idx_even = i + k;
                const size_t idx_odd = idx_even + half;
                const float ur = re[idx_even];
                const float ui = im[idx_even];
                const float vr = re[idx_odd] * wr - im[idx_odd] * wi;
                const float vi = re[idx_odd] * wi + im[idx_odd] * wr;
                re[idx_even] = ur + vr;
                im[idx_even] = ui + vi;
                re[idx_odd] = ur - vr;
                im[idx_odd] = ui - vi;
                const float next_wr = wr * wlen_r - wi * wlen_i;
                wi = wr * wlen_i + wi * wlen_r;
                wr = next_wr;
            }
        }
    }
}
}  // namespace

AcousticFeatures analyze_acoustic_i2s32(const int32_t* raw_words, size_t count, uint32_t sample_rate_hz, uint32_t now_ms) {
    AcousticFeatures out;
    memset(&out, 0, sizeof(out));
    out.ts_ms = now_ms;
    out.sample_rate_hz = sample_rate_hz;
    out.sample_count = (uint16_t)(count > 65535u ? 65535u : count);
    out.dbfs = -120.0f;

    if (!raw_words || count < 64 || sample_rate_hz == 0) {
        out.quality = ACOUSTIC_NO_DATA;
        out.valid = false;
        return out;
    }

    double mean = 0.0;
    int32_t max_abs = 0;
    for (size_t i = 0; i < count; i++) {
        const int32_t v = raw_words[i] >> 8;
        const int32_t av = (v < 0) ? -v : v;
        if (av > max_abs) max_abs = av;
        mean += (double)v;
    }
    mean /= (double)count;

    if (max_abs == 0) {
        out.quality = ACOUSTIC_ALL_ZERO;
        out.valid = false;
        return out;
    }

    double sum_sq = 0.0;
    for (size_t i = 0; i < count; i++) {
        const double x = ((double)(raw_words[i] >> 8) - mean) / (double)kFullScale24;
        sum_sq += x * x;
    }

    const float rms = (float)sqrt(sum_sq / (double)count);
    const float peak = (float)max_abs / kFullScale24;
    out.rms = rms;
    out.peak = peak;
    out.clipping = (max_abs >= kClipThreshold24);
    out.crest_factor = (rms > 1e-7f) ? (peak / rms) : 0.0f;
    out.dbfs = (rms > 1e-6f) ? (20.0f * log10f(rms)) : -120.0f;
    if (out.dbfs < -120.0f) out.dbfs = -120.0f;
    if (out.dbfs > 0.0f) out.dbfs = 0.0f;
    out.valid = true;
    out.quality = out.clipping ? ACOUSTIC_CLIPPED : ACOUSTIC_OK;

    if (count == kFftN) {
        static float re[kFftN];
        static float im[kFftN];
        for (size_t i = 0; i < kFftN; i++) {
            const float x = (float)(((double)(raw_words[i] >> 8) - mean) / (double)kFullScale24);
            const float w = 0.5f * (1.0f - cosf((2.0f * kPi * (float)i) / (float)(kFftN - 1)));
            re[i] = x * w;
            im[i] = 0.0f;
        }
        fft_radix2_1024(re, im);

        const float bin_hz = (float)sample_rate_hz / (float)kFftN;
        double total_p = 0.0;
        double weighted_f = 0.0;
        double p_low = 0.0, p_mid = 0.0, p_high = 0.0;
        size_t max_k = 0;
        float max_p = -1.0f;

        // Ignore DC/sub-45 Hz bins (k <= 2 at 16 kHz / 1024)
        for (size_t k = 3; k < (kFftN / 2); k++) {
            const float p = re[k] * re[k] + im[k] * im[k];
            const float freq = (float)k * bin_hz;
            total_p += (double)p;
            weighted_f += (double)freq * (double)p;
            if (p > max_p) {
                max_p = p;
                max_k = k;
            }
            if (freq >= 50.0f && freq < 400.0f) p_low += (double)p;
            else if (freq >= 400.0f && freq < 2000.0f) p_mid += (double)p;
            else if (freq >= 2000.0f) p_high += (double)p;
        }
        if (total_p > 1e-18 && max_k >= 3) {
            out.fft_ok = true;
            // Quadratic peak interpolation when interior bin
            float peak_bin = (float)max_k;
            if (max_k > 3 && max_k + 1 < (kFftN / 2)) {
                const float pL = re[max_k - 1] * re[max_k - 1] + im[max_k - 1] * im[max_k - 1];
                const float pC = max_p;
                const float pR = re[max_k + 1] * re[max_k + 1] + im[max_k + 1] * im[max_k + 1];
                const float denom = pL - 2.0f * pC + pR;
                if (fabsf(denom) > 1e-12f) {
                    float delta = 0.5f * (pL - pR) / denom;
                    if (delta > -0.5f && delta < 0.5f) peak_bin += delta;
                }
            }
            out.dominant_hz = peak_bin * bin_hz;
            // Band levels for the compact spectrum. Parseval for a Hann window (sum w^2 = 3N/8): the mean-square signal in a one-sided bin k is
            // 2|X_k|^2 / (N * 3N/8) = 16|X_k|^2 / (3 N^2). Summing a group and taking 10 log10 gives that band's RMS in dB re full scale, so the
            // groups add up (in power) to the window's own dBFS figure. Same FFT, no extra transform.
            const double kMsPerP = 16.0 / (3.0 * (double)kFftN * (double)kFftN);
            for (size_t g = 0; g < kAcousticSpecBins; g++) {
                double ps = 0.0;
                const size_t k0 = kAcousticSpecFirstBin + g * kAcousticSpecGroup;
                for (size_t k = k0; k < k0 + kAcousticSpecGroup && k < kFftN / 2; k++) ps += (double)re[k] * re[k] + (double)im[k] * im[k];
                const double ms = ps * kMsPerP;
                double db = (ms > 1e-12) ? 10.0 * log10(ms) : -120.0;
                if (!(db >= -120.0)) db = -120.0;
                if (db > 0.0) db = 0.0;
                out.spec_db[g] = (int8_t)(db < 0.0 ? db - 0.5 : db + 0.5);
            }
            out.spec_ok = true;
            out.spectral_centroid_hz = (float)(weighted_f / total_p);
            const double p_band = p_low + p_mid + p_high;
            if (p_band > 1e-18) {
                out.band_low_pct = (float)(100.0 * p_low / p_band);
                out.band_mid_pct = (float)(100.0 * p_mid / p_band);
                out.band_high_pct = (float)(100.0 * p_high / p_band);
            }
        }
    }

    return out;
}

}  // namespace torqva
