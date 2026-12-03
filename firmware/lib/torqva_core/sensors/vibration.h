// Host-testable ADXL345 vibration feature extraction from a window of RAW 400 Hz samples (FIFO stream).
// Everything here is computed from measured X/Y/Z acceleration: never from RPM, current or sound. Gravity and mounting orientation are removed per axis (mean removal),
// so the features describe the dynamic part of the signal. Frequency features exist only within the sampling band (below 0.9 x Nyquist); shaft-order amplitudes exist
// only when the shaft speed was valid and steady over the window and the order lies inside that band and at least 2.5 bins above DC.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {

enum VibQuality : uint8_t { VIB_UNKNOWN = 0, VIB_OK = 1, VIB_NO_DATA = 2, VIB_GAP = 3, VIB_SATURATED = 4, VIB_FAULT = 5, VIB_ORIENTATION_SHIFT = 6, VIB_RATE_MISMATCH = 7 };

static const size_t kVibWindow = 256;            // samples per window: 0.64 s at 400 Hz, 1.5625 Hz per FFT bin
static const float kVibOdrHz = 400.0f;           // ADXL345 output data rate (BW_RATE 0x0C): 200 Hz filter bandwidth
static const float kVibLsbG = 0.0039f;           // FULL_RES: 3.9 mg per LSB at every range
static const size_t kVibSpecBins = 38;          // 3 FFT bins (4.69 Hz) per group, covering 2 .. 180 Hz
static const float kVibSatLsb = 4000.0f;         // |raw| beyond ~15.6 g counts as saturated

struct VibrationFeatures {
    bool valid;
    VibQuality quality;
    uint32_t ts_ms;
    float sample_rate_hz;        // actual rate measured over the window (samples / elapsed time), not the nominal ODR
    uint16_t samples;
    float rms_g, peak_g, crest;  // dynamic (mean removed) vector RMS, peak of the dynamic vector, peak / rms
    float dominant_hz, dominant_g;   // strongest spectral line in 2 .. 0.9*Nyquist Hz and its RMS amplitude
    float band_low_pct, band_mid_pct, band_high_pct;   // 2-25 / 25-80 / 80-180 Hz share of the dynamic power
    bool order_valid;            // shaft-order amplitudes below are meaningful
    float shaft_hz;
    float order_g[3];            // RMS amplitude near 1x, 2x, 3x shaft frequency; negative = that order is outside the usable band
    uint16_t spec_mg[kVibSpecBins];   // RMS amplitude per group in mg (dynamic acceleration spectrum, 4.69 Hz resolution); only meaningful when valid
    uint16_t gap_max_ms;         // longest interval between two FIFO drains while this window was collected (the FIFO holds 80 ms)
    uint32_t last_overrun_ms;    // device uptime of the most recent FIFO overrun (0 = none since boot)
    uint32_t overruns;           // FIFO overruns seen so far (a window that contained one is rejected)
    bool clipping;
};

class VibrationAnalyzer {
public:
    VibrationAnalyzer() { reset(); }
    void reset();
    void add(int16_t x, int16_t y, int16_t z, uint32_t t_ms);
    void note_overrun() { overrun_ = true; ovr_total_++; }
    bool window_ready() const { return n_ >= kVibWindow; }
    size_t count() const { return n_; }
    // Compute the features of the collected window and start the next one. rpm_min/rpm_max: shaft speed range over the window (<= 0 when invalid).
    VibrationFeatures finish(uint32_t now_ms, float rpm_min, float rpm_max);
private:
    int16_t x_[kVibWindow], y_[kVibWindow], z_[kVibWindow];
    size_t n_;
    uint32_t t_first_, t_last_;
    bool overrun_;
    uint32_t ovr_total_;
};

}  // namespace torqva
