#include "sensors/edge_ai_glue.h"

#if defined(TORQVA_EDGE_AI) && TORQVA_EDGE_AI
#include <Arduino.h>
#include <string.h>
#include "edge_ai/edge_ai.h"
#include "edge_ai/edge_capture.h"

namespace torqva_hw {

namespace {
torqva::EdgeAi g_edge;
torqva::EdgeSnapshot g_snap = {};
SemaphoreHandle_t g_lock = nullptr;
torqva::edge::EdgeCapture g_cap;
SemaphoreHandle_t g_cap_lock = nullptr;
volatile float g_rpm = 0.0f;
volatile bool g_rpm_valid = false;
uint32_t micros_fn() { return (uint32_t)micros(); }
}  // namespace

void edge_glue_begin() {
    if (g_lock) return;
    g_lock = xSemaphoreCreateMutex();
    g_cap_lock = xSemaphoreCreateMutex();
    g_edge.set_micros(micros_fn);
}

void edge_glue_set_context(float rpm, bool rpm_valid) {
    g_rpm = rpm;
    g_rpm_valid = rpm_valid;
}

void edge_glue_submit(const int32_t* words, size_t n, uint32_t now_ms) {
    if (!g_lock) return;
    // Heavy work happens outside the lock: only the mic task touches g_edge, the main loop only reads the copied snapshot.
    g_edge.submit(words, n, g_rpm, g_rpm_valid, now_ms);
    if (xSemaphoreTake(g_lock, pdMS_TO_TICKS(5)) == pdTRUE) {
        g_snap = g_edge.snapshot();
        xSemaphoreGive(g_lock);
    } else {
        g_edge.note_dropped();                                                   // the main loop was reading; the result is kept for the next window
    }
    // Raw capture: a plain copy of this window into the capture buffer, only while a capture the operator armed is running. Never waits: a busy lock means this
    // window is simply not offered (the capture counts what it skips).
    if (g_cap_lock && g_cap.active() && xSemaphoreTake(g_cap_lock, 0) == pdTRUE) {
        g_cap.offer_window(words, n, g_rpm, g_rpm_valid, now_ms);
        xSemaphoreGive(g_cap_lock);
    }
}

void edge_glue_snapshot(torqva::EdgeSnapshot* out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    if (!g_lock) return;
    if (xSemaphoreTake(g_lock, 0) == pdTRUE) {
        *out = g_snap;
        xSemaphoreGive(g_lock);
    }
}

const char* edge_glue_capture_start(const char* cid, uint32_t windows, uint32_t every, uint32_t now_ms, void*) {
    if (!g_cap_lock || xSemaphoreTake(g_cap_lock, pdMS_TO_TICKS(5)) != pdTRUE) return "CAPTURE_BUSY";
    const char* why = g_cap.start(cid, windows, every, now_ms);
    xSemaphoreGive(g_cap_lock);
    return why;
}

void edge_glue_capture_stop(bool operator_cancel, const char* why, uint32_t now_ms, void*) {
    if (!g_cap_lock || xSemaphoreTake(g_cap_lock, pdMS_TO_TICKS(5)) != pdTRUE) return;
    if (operator_cancel) g_cap.cancel(now_ms); else g_cap.abort(why, now_ms);
    xSemaphoreGive(g_cap_lock);
}

size_t edge_glue_capture_next_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms, void*) {
    if (!g_cap_lock || !g_cap.active() || xSemaphoreTake(g_cap_lock, 0) != pdTRUE) return 0;
    const size_t n = g_cap.next_line(buf, cap, seq, ts_ms);
    xSemaphoreGive(g_cap_lock);
    return n;
}

}  // namespace torqva_hw
#endif  // TORQVA_EDGE_AI
