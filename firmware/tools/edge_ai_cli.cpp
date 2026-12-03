// Edge AI host harness: runs the REAL firmware feature extractor, INT8 runtime and scoring state machine on the host.
// Used by backend/tests/test_torqva_edge_ai_parity.py to prove the firmware implementation agrees with the Python reference.
// Host execution only: this is NOT ESP32-S3 timing or ESP32-S3 execution.
//
// stdin, one command per line:
//   W <rpm> <rpm_valid 0|1> <1024 decimal int32 words>   run the whole path on a window (stateful)
//   F <22 features> <quality> <rpm> <rpm_valid>          score precomputed features (stateful)
//   M <23 standardised inputs>                           model only: MSE, reconstruction, INT32 accumulators
//   X                                                    reset the state machine
// stdout: one line per command (fields separated by spaces, "|" between groups).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "edge_ai/edge_ai.h"
#include "edge_ai/edge_model.h"
#include "edge_ai/edge_capture.h"

using namespace torqva;

// Raw capture harness: S <cid> <windows> <every> arms; O <rpm> <rv> <1024 words> offers a window; D drains every pending line ("L <line>"); Y cancels; Z <why> aborts.
static edge::EdgeCapture g_cap;
static uint32_t g_cap_now = 1000, g_cap_seq = 1;

static char g_line[1 << 16];

static void print_state(const EdgeAi& ai) {
    const EdgeSnapshot& s = ai.snapshot();
    printf("S %u %u %u %u %.9g %.9g %.9g %u |", (unsigned)s.state, (unsigned)s.quality, (unsigned)s.severity, (unsigned)s.speed_bin,
           (double)s.norm_score, (double)s.mse, (double)s.threshold, (unsigned)s.valid);
    const float* f = ai.last_features();
    for (int i = 0; i < edge::kFeatures; i++) printf(" %.9g", (double)f[i]);
    printf("\n");
}

int main() {
    EdgeAi ai;
    static int32_t words[edge::kWindow];
    while (fgets(g_line, sizeof(g_line), stdin)) {
        char* p = g_line;
        const char cmd = *p;
        if (cmd == 'X') { ai.reset(); printf("OK\n"); fflush(stdout); continue; }
        if (cmd == 'H') {
            printf("H %s %s %s %s %d\n",
                   torqva::edge::model_version(),
                   torqva::edge::feature_version(),
                   torqva::edge::model_hash(),
                   torqva::edge::quantization(),
                   torqva::edge::model_loaded() ? 1 : 0);
            fflush(stdout);
            continue;
        }
        if (cmd == 'W') {
            char* end;
            p++;
            const float rpm = strtof(p, &end); p = end;
            const int rv = (int)strtol(p, &end, 10); p = end;
            size_t n = 0;
            while (n < edge::kWindow) {
                const long v = strtol(p, &end, 10);
                if (end == p) break;
                words[n++] = (int32_t)v; p = end;
            }
            ai.submit(words, n, rpm, rv != 0, 0);
            print_state(ai);
        } else if (cmd == 'F') {
            char* end;
            float f[edge::kFeatures];
            p++;
            for (int i = 0; i < edge::kFeatures; i++) { f[i] = strtof(p, &end); p = end; }
            const int q = (int)strtol(p, &end, 10); p = end;
            const float rpm = strtof(p, &end); p = end;
            const int rv = (int)strtol(p, &end, 10);
            ai.submit_features(f, (uint8_t)q, rpm, rv != 0, 0);
            print_state(ai);
        } else if (cmd == 'M') {
            char* end;
            float x[edge::kModelInputs];
            p++;
            for (int i = 0; i < edge::kModelInputs; i++) { x[i] = strtof(p, &end); p = end; }
            float recon[edge::kFeatures];
            int32_t acc[edge::kAccTotal];
            const float mse = edge::infer(x, recon, acc);
            printf("M %.9g |", (double)mse);
            for (int i = 0; i < edge::kFeatures; i++) printf(" %.9g", (double)recon[i]);
            printf(" |");
            for (int i = 0; i < edge::kAccTotal; i++) printf(" %d", (int)acc[i]);
            printf("\n");
        } else if (cmd == 'S') {
            char cid[40] = ""; unsigned w = 0, e = 0;
            sscanf(p + 1, "%39s %u %u", cid, &w, &e);
            const char* why = g_cap.start(cid, w, e, g_cap_now);
            printf("%s\n", why ? why : "OK");
        } else if (cmd == 'O') {
            char* end;
            p++;
            const float rpm = strtof(p, &end); p = end;
            const int rv = (int)strtol(p, &end, 10); p = end;
            size_t n = 0;
            while (n < edge::kWindow) {
                const long v = strtol(p, &end, 10);
                if (end == p) break;
                words[n++] = (int32_t)v; p = end;
            }
            g_cap_now += 530;
            g_cap.offer_window(words, n, rpm, rv != 0, g_cap_now);
            printf("OK\n");
        } else if (cmd == 'D') {
            char b[320];
            for (;;) {
                const size_t n = g_cap.next_line(b, sizeof(b), g_cap_seq, g_cap_now);
                if (!n) break;
                g_cap_seq++;
                printf("L %s\n", b);
            }
            printf("END\n");
        } else if (cmd == 'Y') {
            g_cap.cancel(g_cap_now);
            printf("OK\n");
        } else if (cmd == 'Z') {
            char why[40] = "";
            sscanf(p + 1, "%39s", why);
            g_cap.abort(why, g_cap_now);
            printf("OK\n");
        } else {
            printf("ERR\n");
        }
        fflush(stdout);
    }
    return 0;
}
