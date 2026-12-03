#include "sensors/vibration.h"
#include <math.h>
#include <string.h>

namespace torqva {

namespace {
constexpr float kPi = 3.14159265358979323846f;
constexpr size_t N = kVibWindow;

void fft(float* re, float* im) {
    size_t j = 0;
    for (size_t i = 0; i < N; i++) {
        if (i < j) { float t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
        size_t bit = N >> 1;
        while (j & bit) { j ^= bit; bit >>= 1; }
        j |= bit;
    }
    for (size_t len = 2; len <= N; len <<= 1) {
        const size_t half = len >> 1;
        const float ang = -2.0f * kPi / (float)len;
        const float wr0 = cosf(ang), wi0 = sinf(ang);
        for (size_t i = 0; i < N; i += len) {
            float wr = 1.0f, wi = 0.0f;
            for (size_t k = 0; k < half; k++) {
                const size_t a = i + k, b = a + half;
                const float tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
                re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
                const float nwr = wr * wr0 - wi * wi0;
                wi = wr * wi0 + wi * wr0; wr = nwr;
            }
        }
    }
}
}  // namespace

void VibrationAnalyzer::reset() {
    n_ = 0; t_first_ = t_last_ = 0; overrun_ = false; ovr_total_ = 0;
}

void VibrationAnalyzer::add(int16_t x, int16_t y, int16_t z, uint32_t t_ms) {
    if (n_ >= kVibWindow) return;
    if (n_ == 0) t_first_ = t_ms;
    t_last_ = t_ms;
    x_[n_] = x; y_[n_] = y; z_[n_] = z; n_++;
}

VibrationFeatures VibrationAnalyzer::finish(uint32_t now_ms, float rpm_min, float rpm_max) {
    VibrationFeatures f;
    memset(&f, 0, sizeof(f));
    f.ts_ms = now_ms;
    f.samples = (uint16_t)n_;
    f.overruns = ovr_total_;
    f.quality = VIB_NO_DATA;
    for (int i = 0; i < 3; i++) f.order_g[i] = -1.0f;
    const bool had_overrun = overrun_;
    const size_t n = n_;
    const uint32_t span_ms = t_last_ - t_first_;
    n_ = 0; overrun_ = false;
    if (n < N) return f;
    if (had_overrun) { f.quality = VIB_GAP; return f; }
    // Actual sampling rate from the device clock; the FIFO delivers at the ODR, so a large deviation means samples were lost or delayed.
    f.sample_rate_hz = span_ms > 0 ? (float)(n - 1) * 1000.0f / (float)span_ms : 0.0f;
    if (!(f.sample_rate_hz > 0.85f * kVibOdrHz && f.sample_rate_hz < 1.15f * kVibOdrHz)) { f.quality = VIB_RATE_MISMATCH; return f; }
    const float fs = kVibOdrHz;                       // bin spacing uses the nominal ODR; the measured rate only validates it
    const int16_t* ax[3] = {x_, y_, z_};
    float mean[3] = {0, 0, 0}, half1[3] = {0, 0, 0}, half2[3] = {0, 0, 0};
    for (int a = 0; a < 3; a++) {
        for (size_t i = 0; i < n; i++) {
            if (fabsf((float)ax[a][i]) >= kVibSatLsb) f.clipping = true;
            mean[a] += ax[a][i];
            if (i < n / 2) half1[a] += ax[a][i]; else half2[a] += ax[a][i];
        }
        mean[a] /= (float)n; half1[a] /= (float)(n / 2); half2[a] /= (float)(n - n / 2);
    }
    if (f.clipping) { f.quality = VIB_SATURATED; return f; }
    float shift2 = 0;
    for (int a = 0; a < 3; a++) { const float d = (half1[a] - half2[a]) * kVibLsbG; shift2 += d * d; }
    if (sqrtf(shift2) > 0.05f) { f.quality = VIB_ORIENTATION_SHIFT; return f; }   // tilted or knocked during the window: not vibration
    float sum2 = 0, peak2 = 0;
    for (size_t i = 0; i < n; i++) {
        float m2 = 0;
        for (int a = 0; a < 3; a++) { const float d = ((float)ax[a][i] - mean[a]) * kVibLsbG; m2 += d * d; }
        sum2 += m2;
        if (m2 > peak2) peak2 = m2;
    }
    f.rms_g = sqrtf(sum2 / (float)n);
    f.peak_g = sqrtf(peak2);
    f.crest = f.rms_g > 1e-6f ? f.peak_g / f.rms_g : 0.0f;
    // Spectrum: Hann window, power summed over the three axes, normalised so that the sum over bins equals the variance (Parseval).
    static float re[N], im[N], pw[N / 2];
    memset(pw, 0, sizeof(pw));
    float wsum2 = 0;
    for (size_t i = 0; i < N; i++) { const float w = 0.5f - 0.5f * cosf(2.0f * kPi * (float)i / (float)(N - 1)); wsum2 += w * w; }
    for (int a = 0; a < 3; a++) {
        for (size_t i = 0; i < N; i++) {
            const float w = 0.5f - 0.5f * cosf(2.0f * kPi * (float)i / (float)(N - 1));
            re[i] = ((float)ax[a][i] - mean[a]) * kVibLsbG * w; im[i] = 0.0f;
        }
        fft(re, im);
        for (size_t k = 1; k < N / 2; k++) pw[k] += 2.0f * (re[k] * re[k] + im[k] * im[k]) / ((float)N * wsum2);
    }
    const float df = fs / (float)N;
    const size_t kmin = (size_t)ceilf(2.0f / df);
    const size_t kmax = (size_t)floorf(0.9f * (fs / 2.0f) / df);
    float tot = 0, lo = 0, mid = 0, hi = 0, best = 0; size_t kb = 0;
    for (size_t k = kmin; k <= kmax && k < N / 2; k++) {
        const float fk = (float)k * df;
        tot += pw[k];
        if (fk < 25.0f) lo += pw[k]; else if (fk < 80.0f) mid += pw[k]; else hi += pw[k];
        if (pw[k] > best) { best = pw[k]; kb = k; }
    }
    {
        const size_t k0 = (size_t)ceilf(2.0f / df);                       // first bin of the first group
        for (size_t g = 0; g < kVibSpecBins; g++) {
            float p = 0;
            for (size_t k = k0 + 3 * g; k < k0 + 3 * g + 3 && k < N / 2; k++) p += pw[k];
            const float mg = sqrtf(p) * 1000.0f;
            f.spec_mg[g] = (uint16_t)(mg > 60000.0f ? 60000.0f : mg);
        }
    }
    if (tot > 1e-12f && kb > 0) {
        float fk = (float)kb * df;
        if (kb > kmin && kb < kmax) {                                    // parabolic interpolation of the peak
            const float a = pw[kb - 1], b = pw[kb], c = pw[kb + 1];
            const float den = a - 2.0f * b + c;
            if (fabsf(den) > 1e-20f) fk += 0.5f * (a - c) / den * df;
        }
        f.dominant_hz = fk;
        float band = 0;
        for (size_t k = (kb > 2 ? kb - 2 : 1); k <= kb + 2 && k < N / 2; k++) band += pw[k];
        f.dominant_g = sqrtf(band);
        f.band_low_pct = 100.0f * lo / tot; f.band_mid_pct = 100.0f * mid / tot; f.band_high_pct = 100.0f * hi / tot;
    }
    // Shaft orders: only with a valid, steady speed.
    if (rpm_min > 0.0f && rpm_max > 0.0f && (rpm_max - rpm_min) <= 0.05f * (0.5f * (rpm_min + rpm_max))) {
        const float f1 = 0.5f * (rpm_min + rpm_max) / 60.0f;
        if (f1 >= 2.5f * df) {
            f.shaft_hz = f1;
            for (int o = 1; o <= 3; o++) {
                const float fo = f1 * (float)o;
                const size_t k = (size_t)lroundf(fo / df);
                if (fo > 0.9f * (fs / 2.0f) || k + 2 >= N / 2 || k < 3) continue;
                float band = 0;
                for (size_t kk = k - 2; kk <= k + 2; kk++) band += pw[kk];
                f.order_g[o - 1] = sqrtf(band);
                f.order_valid = true;
            }
        }
    }
    f.valid = true;
    f.quality = VIB_OK;
    return f;
}

}  // namespace torqva
