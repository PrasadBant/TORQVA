// Host MODEL of the Hall period ring in firmware/src/main.cpp (hall_timer_isr accepted-pulse branch, read_rpm median). Not the firmware itself:
// main.cpp cannot be linked on the host (Arduino, FreeRTOS, ISR). The ring logic below is copied line for line from main.cpp:242-254 and :268-280, :285-291.
// Purpose: show what the ring holds after a stop and a restart, as evidence for the R-4 procedure. It says nothing about timing on the board.
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint32_t g_last_pulse_us = 0, g_period_us = 0, g_periods[5] = {0, 0, 0, 0, 0};
static uint8_t g_period_idx = 0, g_period_count = 0;
static bool g_have_period = false;
static const uint32_t HALL_MIN_PERIOD_US = 2500;

static void accept_edge(uint32_t now) {   // main.cpp:240-254, with the debounce branch kept
    const uint32_t dt0 = now - g_last_pulse_us;
    if (g_last_pulse_us != 0u && dt0 < 6000u) { return; }
    if (g_last_pulse_us != 0u) {
        g_period_us = dt0;
        g_periods[g_period_idx] = dt0;
        g_period_idx = (uint8_t)((g_period_idx + 1u) % 5u);
        if (g_period_count < 5u) g_period_count++;
        g_have_period = true;
    }
    g_last_pulse_us = now ? now : 1u;
}
static uint32_t median(const uint32_t* p, uint8_t n) {
    uint32_t a[5]; const uint8_t cnt = (n > 5u) ? 5u : n;
    for (uint8_t i = 0; i < cnt; i++) a[i] = p[i];
    for (uint8_t i = 1; i < cnt; i++) { const uint32_t k = a[i]; int j = (int)i - 1; while (j >= 0 && a[j] > k) { a[j + 1] = a[j]; j--; } a[j + 1] = k; }
    return a[cnt / 2u];
}
static double rpm_from_median() {
    uint32_t pbuf[5] = {0}; const uint8_t pcnt = g_period_count; const uint8_t start = (pcnt >= 5u) ? g_period_idx : 0u;
    for (uint8_t i = 0; i < pcnt && i < 5u; i++) pbuf[i] = g_periods[(uint8_t)((start + i) % 5u)];
    const uint32_t mp = median(pbuf, pcnt); return mp ? 60.0e6 / (double)mp : 0.0;   // HALL_PULSES_PER_REV = 1
}
static void run(uint32_t& t, double rpm, int pulses) {
    const uint32_t per = (uint32_t)(60.0e6 / rpm);
    for (int i = 0; i < pulses; i++) { t += per; accept_edge(t); }
}
int main() {
    uint32_t t = 1000000u;
    // 1. steady 1500 RPM, then a stop that lasts `gap_s` seconds, then a restart that spins up to 300 RPM
    const double gaps[] = {3.0, 30.0, 600.0};
    for (double gap_s : gaps) {
        memset(g_periods, 0, sizeof g_periods); g_last_pulse_us = 0; g_period_us = 0; g_period_idx = 0; g_period_count = 0; g_have_period = false;
        run(t, 1500.0, 12);
        printf("\n-- stop for %.0f s after steady 1500 RPM; ring before restart gives %.0f RPM (last pulse is the only thing HALL_TIMEOUT_MS=2000 looks at)\n", gap_s, rpm_from_median());
        t += (uint32_t)(gap_s * 1.0e6);
        const uint32_t per = (uint32_t)(60.0e6 / 300.0);
        for (int i = 1; i <= 6; i++) {
            t += (i == 1 ? 0u : per); accept_edge(t);
            if (i == 1) printf("   restart pulse %d: period pushed = %u us (the stop gap), median RPM shown = %.0f   (true speed 300)\n", i, g_period_us, rpm_from_median());
            else printf("   restart pulse %d: period pushed = %u us, median RPM shown = %.0f\n", i, g_period_us, rpm_from_median());
        }
    }
    // 2. the same with a clear-on-gap rule: if the gap since the previous accepted pulse exceeds HALL_TIMEOUT_MS, drop the ring and do not push the gap as a period
    printf("\n== proposed rule (NOT in the firmware): gap > 2000 ms clears the ring and the first pulse only sets the timestamp ==\n");
    memset(g_periods, 0, sizeof g_periods); g_last_pulse_us = 0; g_period_idx = 0; g_period_count = 0; g_have_period = false;
    run(t, 1500.0, 12); t += 30000000u;
    for (int i = 1; i <= 6; i++) {
        t += (i == 1 ? 0u : 200000u);
        const uint32_t dt0 = t - g_last_pulse_us;
        if (g_last_pulse_us != 0 && dt0 > 2000000u) { memset(g_periods, 0, sizeof g_periods); g_period_idx = 0; g_period_count = 0; g_have_period = false; g_last_pulse_us = t; }
        else accept_edge(t);
        printf("   restart pulse %d: periods held = %u, median RPM shown = %.0f\n", i, g_period_count, rpm_from_median());
    }
    // 3. 32-bit wrap: a gap of exactly 2^32 us + 0.5 s aliases to a 0.5 s period
    printf("\n== wrap aliasing: stop for 71.58 min + 0.5 s ==\n");
    memset(g_periods, 0, sizeof g_periods); g_last_pulse_us = 0; g_period_idx = 0; g_period_count = 0; g_have_period = false;
    uint32_t t2 = 5000000u; run(t2, 1500.0, 12);
    t2 += 500000u; /* uint32 arithmetic: 2^32 us elapsed + 0.5 s is the same as 0.5 s */ accept_edge(t2);
    printf("   period pushed after the long stop = %u us (should be about 4,295,467,296 us); median RPM = %.0f\n", g_period_us, rpm_from_median());
    return 0;
}
