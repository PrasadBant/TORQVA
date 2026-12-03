// Host-testable INMP441 acoustic feature extraction & 1024-pt Hann-windowed FFT DSP.
// Reports uncalibrated dBFS relative to 24-bit digital full scale (never fabricated SPL).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace torqva {

// Compact acoustic spectrum (telemetry frame "asp"): kAcousticSpecBins groups of kAcousticSpecGroup FFT bins from bin kAcousticSpecFirstBin.
// At 16 kHz / 1024 points: first group starts at 62.5 Hz, each group is 187.5 Hz wide, the last ends at 7562.5 Hz.
static const size_t kAcousticSpecBins = 40;
static const size_t kAcousticSpecFirstBin = 4;
static const size_t kAcousticSpecGroup = 12;

enum AcousticQuality : uint8_t {
    ACOUSTIC_UNKNOWN = 0,
    ACOUSTIC_OK = 1,
    ACOUSTIC_NO_DATA = 2,
    ACOUSTIC_ALL_ZERO = 3,
    ACOUSTIC_CLIPPED = 4,
    ACOUSTIC_FAULT = 5
};

struct AcousticFeatures {
    bool valid;
    bool clipping;
    bool fft_ok;
    AcousticQuality quality;
    uint32_t ts_ms;
    uint32_t sample_rate_hz;
    uint16_t sample_count;
    float rms;                   // normalized [0, 1] relative to 24-bit FS (8388608)
    float dbfs;                  // 20*log10(rms), floored at -120.0 dBFS (uncalibrated relative)
    float peak;                  // normalized [0, 1]
    float crest_factor;          // peak / rms
    float dominant_hz;           // FFT peak frequency in [46..8000] Hz
    float spectral_centroid_hz;  // power-weighted mean frequency
    float band_low_pct;          // 50 - 400 Hz energy %
    float band_mid_pct;          // 400 - 2000 Hz energy %
    float band_high_pct;         // 2000 - 8000 Hz energy %
    bool spec_ok;                // spec_db holds the spectrum of THIS window (needs a full 1024-sample window and a usable FFT)
    int8_t spec_db[kAcousticSpecBins];   // band RMS level per group, dB re digital full scale (integer, -120..0); uncalibrated relative level, never dB SPL
};

// Analyze a block of 32-bit I2S samples (INMP441: 24-bit signed MSB-aligned, shifted right by 8).
// Uses fixed static FFT workspace (not re-entrant across concurrent threads, call from one task/test thread).
AcousticFeatures analyze_acoustic_i2s32(const int32_t* raw_words, size_t count, uint32_t sample_rate_hz, uint32_t now_ms);

}  // namespace torqva
