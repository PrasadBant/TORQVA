// ADXL345 high-rate acquisition (FIFO stream, 400 Hz ODR) on its own I2C bus, in its own FreeRTOS task. The main loop never touches this bus.
#pragma once
#include <stdint.h>
#include "sensors/vibration.h"
#include "drivers/adxl345.h"

namespace torqva_hw {

// Configure the sensor and start the task. Returns false if the sensor did not answer (the task still retries). bus: I2C port already begun by the caller.
bool vib_start(int sda_pin, int scl_pin);
// Latest raw acceleration sample (for the 5 Hz accel frame) and latest completed vibration window; never blocks.
void vib_get(torqva::AccelSample* last_sample, uint32_t* sample_ms, torqva::VibrationFeatures* window);
// Shaft speed for order analysis (written by the main loop).
void vib_set_rpm(float rpm, bool valid);
bool vib_sensor_ok();

}  // namespace torqva_hw
