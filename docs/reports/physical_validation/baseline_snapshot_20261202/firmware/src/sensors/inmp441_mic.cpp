#include "sensors/inmp441_mic.h"
#include <Arduino.h>
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
#include "sensors/edge_ai_glue.h"
#endif
#include <string.h>

#if ESP_ARDUINO_VERSION_MAJOR >= 3
#include <ESP_I2S.h>
#else
#include <driver/i2s.h>
#endif

namespace torqva_hw {

namespace {
int g_bclk = -1, g_ws = -1, g_din = -1;
uint32_t g_sr = 16000;
uint16_t g_nsamp = 1024;
SemaphoreHandle_t g_mic_mu = nullptr;
torqva::AcousticFeatures g_latest = {};
uint8_t g_st_mic = 0;  // 0=unknown, 1=ok, 2=fault
uint32_t g_last_update_ms = 0;

#if ESP_ARDUINO_VERSION_MAJOR >= 3
static I2SClass g_i2s;
static bool i2s_hw_init() {
    g_i2s.end();
    g_i2s.setPins(g_bclk, g_ws, -1, g_din);
    return g_i2s.begin(I2S_MODE_STD, g_sr, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
}
static size_t i2s_hw_read(int32_t* dst, size_t max_words) {
    size_t bytes = max_words * sizeof(int32_t);
    size_t got = g_i2s.readBytes((char*)dst, bytes);
    return got / sizeof(int32_t);
}
#else
static bool g_i2s_installed = false;
static bool i2s_hw_init() {
    if (g_i2s_installed) {
        i2s_driver_uninstall(I2S_NUM_0);
        g_i2s_installed = false;
    }
    i2s_config_t cfg = {};
    cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
    cfg.sample_rate = (int)g_sr;
    cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
    cfg.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;  // INMP441 L/R tied to GND
    cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
    cfg.dma_buf_count = 4;
    cfg.dma_buf_len = 512;
    cfg.use_apll = false;
    cfg.tx_desc_auto_clear = false;
    cfg.fixed_mclk = 0;
    if (i2s_driver_install(I2S_NUM_0, &cfg, 0, nullptr) != ESP_OK) return false;
    i2s_pin_config_t pins = {};
    pins.bck_io_num = g_bclk;
    pins.ws_io_num = g_ws;
    pins.data_out_num = I2S_PIN_NO_CHANGE;
    pins.data_in_num = g_din;
    if (i2s_set_pin(I2S_NUM_0, &pins) != ESP_OK) {
        i2s_driver_uninstall(I2S_NUM_0);
        return false;
    }
    i2s_zero_dma_buffer(I2S_NUM_0);
    g_i2s_installed = true;
    return true;
}
static size_t i2s_hw_read(int32_t* dst, size_t max_words) {
    size_t bytes_read = 0;
    esp_err_t r = i2s_read(I2S_NUM_0, dst, max_words * sizeof(int32_t), &bytes_read, pdMS_TO_TICKS(150));
    if (r != ESP_OK) return 0;
    return bytes_read / sizeof(int32_t);
}
#endif

static void mic_task_fn(void*) {
    static int32_t buf[1024];
    bool ok = i2s_hw_init();
    int no_data = 0;
    for (;;) {
        const uint32_t now = millis();
        if (!ok) {
            if (xSemaphoreTake(g_mic_mu, pdMS_TO_TICKS(5)) == pdTRUE) {
                memset(&g_latest, 0, sizeof(g_latest));
                g_latest.quality = torqva::ACOUSTIC_FAULT;
                g_latest.dbfs = -120.0f;
                g_latest.ts_ms = now;
                g_st_mic = 2;
                g_last_update_ms = now;
                xSemaphoreGive(g_mic_mu);
            }
            vTaskDelay(pdMS_TO_TICKS(1500));
            ok = i2s_hw_init();
            continue;
        }
        const size_t want = g_nsamp <= 1024 ? g_nsamp : 1024;
        // Flush stale DMA frame, then acquire fresh window
        (void)i2s_hw_read(buf, want);
        const size_t got = i2s_hw_read(buf, want);
        torqva::AcousticFeatures f = torqva::analyze_acoustic_i2s32(buf, got, g_sr, millis());
#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
        edge_glue_submit(buf, got, millis());     // Edge Neural AI (advisory): same window, same task; failure here cannot affect the acoustic summary below
#endif
        uint8_t st = 1;
        if (!f.valid) {
            no_data++;
            st = (no_data >= 2) ? 2 : 0;
        } else {
            no_data = 0;
            st = 1;
        }
        if (xSemaphoreTake(g_mic_mu, pdMS_TO_TICKS(5)) == pdTRUE) {
            g_latest = f;
            g_st_mic = st;
            g_last_update_ms = f.ts_ms;
            xSemaphoreGive(g_mic_mu);
        }
        if (no_data >= 2) {
            ok = i2s_hw_init();
            no_data = 0;
        }
        vTaskDelay(pdMS_TO_TICKS(400));
    }
}
}  // namespace

void mic_start_task(int bclk_pin, int ws_pin, int din_pin, uint32_t sample_rate_hz, uint16_t window_samples) {
    g_bclk = bclk_pin;
    g_ws = ws_pin;
    g_din = din_pin;
    g_sr = sample_rate_hz ? sample_rate_hz : 16000u;
    g_nsamp = (window_samples >= 64 && window_samples <= 1024) ? window_samples : 1024u;
    if (!g_mic_mu) g_mic_mu = xSemaphoreCreateMutex();
    memset(&g_latest, 0, sizeof(g_latest));
    g_latest.dbfs = -120.0f;
    g_st_mic = 0;
    if (bclk_pin < 0 || ws_pin < 0 || din_pin < 0) return;
    xTaskCreatePinnedToCore(mic_task_fn, "mic_i2s", 6144, nullptr, 1, nullptr, 0);
}

void mic_get_snapshot(torqva::AcousticFeatures* out, uint8_t* st_mic_out, uint32_t now_ms) {
    if (!out || !st_mic_out) return;
    memset(out, 0, sizeof(*out));
    out->dbfs = -120.0f;
    *st_mic_out = 0;
    if (!g_mic_mu) return;
    if (xSemaphoreTake(g_mic_mu, 0) == pdTRUE) {
        *out = g_latest;
        *st_mic_out = g_st_mic;
        const bool stale = (g_last_update_ms == 0) || ((uint32_t)(now_ms - g_last_update_ms) > 5000u);
        if (stale && *st_mic_out == 1) {
            out->valid = false;
            out->quality = torqva::ACOUSTIC_NO_DATA;
        }
        xSemaphoreGive(g_mic_mu);
    }
}

}  // namespace torqva_hw
