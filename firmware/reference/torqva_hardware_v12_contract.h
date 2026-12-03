#pragma once
/* TORQVA updated hardware integration contract.
 * Based on the user's Arduino v12 reference sketch and 0-3000 RPM requirement.
 * Integration reference only: reconcile with the existing canonical firmware config.
 * This header neither operates the motor nor defines protective limits.
 * Pin assignments, PPR, board conflicts and component ratings require verification.
 */
#include <stdint.h>
namespace torqva_v12_contract {
constexpr int OLED_SDA = 4;
constexpr int OLED_SCL = 5;
constexpr int ADXL_SDA = 16;
constexpr int ADXL_SCL = 17;
constexpr uint8_t ADXL_ADDR = 0x53;
constexpr int INA_SDA = 7;
constexpr int INA_SCL = 8;
constexpr uint8_t INA_ADDR = 0x40;
constexpr int DS18_PIN = 6;
constexpr int HALL_PIN = 9;
constexpr int LED_HALL = 10;
constexpr int LED_TEMP = 11;
constexpr int LED_ACCEL = 12;
constexpr int LED_CURRENT = 13;
constexpr int LED_MIC = 42;
constexpr int BUZZER = 14;
constexpr int BTS_REN = 18;
constexpr int BTS_LEN = 21;
constexpr int BTS_RPWM = 38;
constexpr int BTS_LPWM = 39;
constexpr int RFID_SS = 1;
constexpr int RFID_SCK = 2;
constexpr int RFID_MOSI = 3;
constexpr int RFID_MISO = 40;
constexpr int RFID_RST = 41;
constexpr int MIC_BCLK = 47;
constexpr int MIC_WS = 48;
constexpr int MIC_DIN = 46;
constexpr int UNUSED_GPIO = 15;
constexpr int RGB_PIN = -1;
constexpr unsigned HALL_PULSES_PER_REV_NOMINAL = 1;
constexpr float OPERATING_RPM_MIN = 0.0f;
constexpr float OPERATING_RPM_MAX = 3000.0f;
constexpr unsigned PWM_FREQ_REFERENCE_HZ = 20000;
constexpr unsigned MIC_SAMPLE_RATE_REFERENCE_HZ = 16000;
constexpr unsigned MIC_WINDOW_REFERENCE_SAMPLES = 1024;
constexpr unsigned USB_BAUD_REFERENCE = 115200;
constexpr unsigned SENSOR_FAILURE_BEEP_REFERENCE_MS = 2000;
// At nominal maximum and one pulse/revolution, period is 20 ms.
// This is NOT a pulse rejection threshold. Measurement range must include
// overspeed, and independent protection policy must be separately verified.
constexpr float NOMINAL_MAX_SPEED_PULSE_PERIOD_US =
    60000000.0f / (OPERATING_RPM_MAX * HALL_PULSES_PER_REV_NOMINAL);
}
