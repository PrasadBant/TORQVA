// Hardware constants for the TORQVA firmware. GPIO assignments live ONLY in lib/torqva_core/drivers/pinmap.h (namespace torqva_pins): this file defines no pin.
#pragma once
#include "drivers/pinmap.h"

#define TORQVA_WIRING_ID   "W2-V12-CH343-UNVERIFIED"
#ifndef TORQVA_FW_VERSION                 // a build profile may set it; otherwise production integrated build version
#define TORQVA_FW_VERSION  "3.3.0"
#endif

// Sensor scaling. INA219 library calibrates for a 0.1 ohm shunt; after the shunt swap set this to 0.05.
#ifndef TORQVA_SHUNT_OHM
#define TORQVA_SHUNT_OHM 0.1f
#endif

#define PWM_FREQ_HZ            20000
#define PWM_RES_BITS           10
// Operating-range & Hall timing separation (reconciled from torqva_hardware_v12_contract.h):
//   Nominal operating range: 0 - 3000 RPM (1 pulse/rev -> 20,000 us nominal minimum period at 3000 RPM).
//   20,000 us MUST NOT reject faster pulses: genuine overspeed must remain measurable.
//   HALL_MIN_PERIOD_US = 2500 us (~24,000 RPM) rejects only electrical bounce/glitches.
#define HALL_PULSES_PER_REV    1.0f
#define OPERATING_RPM_MIN      0.0f
#define OPERATING_RPM_MAX      3000.0f
#define HALL_MIN_PERIOD_US     2500
#define HALL_TIMEOUT_MS        2000u
#define HALL_FAULT_MS          3000u
#define MIC_SAMPLE_RATE_HZ     16000u
#define MIC_WINDOW_SAMPLES     1024u
#define SENSOR_FAIL_BEEP_MS    2000u
