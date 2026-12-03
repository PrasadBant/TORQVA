// Platform glue for the Edge Neural AI module (compiled only with -DTORQVA_EDGE_AI=1).
// Advisory and diagnostic only: this file has no access to the drive, the safety monitor or any command. The mic task submits each
// completed window; the main loop reads a snapshot and the speed context is handed over as plain numbers. It never blocks either task.
// It also hosts the bounded raw-capture engine (edge_ai/edge_capture.h): armed only by an authenticated host request, one line per step, never continuous.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "edge_ai/edge_types.h"

namespace torqva_hw {

void edge_glue_begin();                                                          // creates the locks; safe to call once before the mic task starts
void edge_glue_submit(const int32_t* words, size_t n, uint32_t now_ms);          // from the mic task, once per window (after the existing acoustic features)
void edge_glue_set_context(float rpm, bool rpm_valid);                           // from the main loop: the latest measured speed
void edge_glue_snapshot(torqva::EdgeSnapshot* out);                              // non-blocking copy; zero (unavailable) when the lock is busy

// Raw capture callbacks (DeviceConfig.cap_*). The ctx argument is unused.
const char* edge_glue_capture_start(const char* cid, uint32_t windows, uint32_t every, uint32_t now_ms, void* ctx);
void edge_glue_capture_stop(bool operator_cancel, const char* why, uint32_t now_ms, void* ctx);
size_t edge_glue_capture_next_line(char* buf, size_t cap, uint32_t seq, uint32_t ts_ms, void* ctx);

}  // namespace torqva_hw
