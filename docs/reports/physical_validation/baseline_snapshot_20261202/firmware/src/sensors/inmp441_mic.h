// Non-blocking INMP441 I2S digital microphone driver for ESP32-S3 (Arduino-ESP32 2.0.17 IDF 4.4 + 3.x compatible).
#pragma once
#include <stdint.h>
#include "sensors/acoustic.h"

namespace torqva_hw {

void mic_start_task(int bclk_pin, int ws_pin, int din_pin, uint32_t sample_rate_hz, uint16_t window_samples);
// Copy latest acoustic snapshot without blocking; marks faulted if retries exhausted or stalled.
void mic_get_snapshot(torqva::AcousticFeatures* out, uint8_t* st_mic_out, uint32_t now_ms);

}  // namespace torqva_hw
