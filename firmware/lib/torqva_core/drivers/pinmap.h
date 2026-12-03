// THE authoritative GPIO map for the TORQVA firmware. Pure constants (no Arduino dependency) so the firmware (src/main.cpp) and the native tests use the SAME table.
//
// Source: reconciled against the operator's Arduino v12 testing reference (firmware/reference/torqva_arduino_v12.ino,
// firmware/reference/torqva_hardware_v12_contract.h) for the ESP32-S3 N16R8 board (16 MB flash, 8 MB octal PSRAM).
// Boot-strapping verification on N16R8:
//   * GPIO 3 (RFID_MOSI): ESP32-S3 JTAG signal-source strap; unused with default eFuses (STRAP_JTAG_SEL=0) and driven as SPI MOSI output after boot.
//   * GPIO 46 (MIC_DIN / INMP441 SD): ROM/boot strapping input (weak internal pull-down ~45 kOhm); electrically safe because INMP441 SD tri-states when BCLK/WS are idle at reset and must not be externally pulled HIGH during GPIO0=0 download boot.
//   * GPIO 15 is intentionally UNUSED on v12 hardware (ESTOP_INPUT = UNCONFIGURED unless an external hardware circuit is wired and declared).
//   * RGB NeoPixel is disabled (-1) because GPIO 48 is assigned to INMP441 MIC_WS.
#pragma once

namespace torqva_pins {

constexpr int UNCONFIGURED = -1;

// OLED SH1106, software I2C (annunciation only; never a decision input)
constexpr int OLED_SCL = 5;
constexpr int OLED_SDA = 4;
// ADXL345 accelerometer, I2C bus 0 (0x53 when SDO=GND)
constexpr int ADXL_SDA = 16;
constexpr int ADXL_SCL = 17;
// INA219 current/voltage sensor, separate I2C bus (TwoWire 1, 0x40)
constexpr int INA_SDA = 7;
constexpr int INA_SCL = 8;
// DS18B20 one-wire data (housing)
constexpr int TEMP_DATA = 6;
// Hall-effect RPM input (interrupt, 1 pulse/rev nominal)
constexpr int HALL_INPUT = 9;
// Five individual sensor-health LEDs + buzzer (annunciators only)
constexpr int LED_MOTOR = 10;   // LED1: Hall RPM sensor
constexpr int LED_TEMP = 11;    // LED2: DS18B20 temperature sensor
constexpr int LED_ACCEL = 12;   // LED3: ADXL345 accelerometer
constexpr int LED_INA = 13;     // LED4: INA219 voltage/current sensor
constexpr int LED_MIC = 42;     // LED5: INMP441 acoustic microphone
constexpr int BUZZER = 14;
// Forward-drive H-bridge motor driver pins (LPWM kept LOW)
constexpr int R_EN = 18;
constexpr int L_EN = 21;
constexpr int RPWM = 38;
constexpr int LPWM = 39;
// RC522 RFID reader (SPI)
constexpr int RFID_SS = 1;
constexpr int RFID_SCK = 2;
constexpr int RFID_MOSI = 3;
constexpr int RFID_MISO = 40;
constexpr int RFID_RST = 41;
// INMP441 I2S digital microphone (3.3 V, L/R=GND)
constexpr int MIC_BCLK = 47;
constexpr int MIC_WS = 48;
constexpr int MIC_DIN = 46;
// Disabled / intentionally unused interfaces
constexpr int RGB_PIN = UNCONFIGURED;
constexpr int UNUSED_GPIO_INTENTIONAL = 15;
constexpr int MOTOR_RELAY = UNCONFIGURED;
constexpr int LOCAL_RESET_BUTTON = UNCONFIGURED;
constexpr int ESTOP_INPUT = UNCONFIGURED;

struct PinEntry {
    const char* name;
    int gpio;            // UNCONFIGURED (-1) = no documented pin
    const char* group;   // peripheral or bus the pin belongs to
    bool required;       // must be assigned for the documented hardware
};

static const PinEntry kPins[] = {
    {"OLED_SCL", OLED_SCL, "oled_i2c_sw", true},           {"OLED_SDA", OLED_SDA, "oled_i2c_sw", true},
    {"ADXL_SDA", ADXL_SDA, "adxl_i2c0", true},             {"ADXL_SCL", ADXL_SCL, "adxl_i2c0", true},
    {"INA_SDA", INA_SDA, "ina_i2c1", true},                {"INA_SCL", INA_SCL, "ina_i2c1", true},
    {"TEMP_DATA", TEMP_DATA, "onewire", true},             {"HALL_INPUT", HALL_INPUT, "hall", true},
    {"LED_MOTOR", LED_MOTOR, "annunciator", true},         {"LED_TEMP", LED_TEMP, "annunciator", true},
    {"LED_ACCEL", LED_ACCEL, "annunciator", true},         {"LED_INA", LED_INA, "annunciator", true},
    {"LED_MIC", LED_MIC, "annunciator", true},             {"BUZZER", BUZZER, "annunciator", true},
    {"R_EN", R_EN, "bts7960", true},                       {"L_EN", L_EN, "bts7960", true},
    {"RPWM", RPWM, "bts7960", true},                       {"LPWM", LPWM, "bts7960", true},
    {"RFID_SS", RFID_SS, "rfid_spi", true},                {"RFID_SCK", RFID_SCK, "rfid_spi", true},
    {"RFID_MOSI", RFID_MOSI, "rfid_spi", true},            {"RFID_MISO", RFID_MISO, "rfid_spi", true},
    {"RFID_RST", RFID_RST, "rfid_spi", true},
    {"MIC_BCLK", MIC_BCLK, "mic_i2s", true},               {"MIC_WS", MIC_WS, "mic_i2s", true},
    {"MIC_DIN", MIC_DIN, "mic_i2s", true},
    {"MOTOR_RELAY", MOTOR_RELAY, "relay", false},          {"LOCAL_RESET_BUTTON", LOCAL_RESET_BUTTON, "button", false},
    {"ESTOP_INPUT", ESTOP_INPUT, "estop", false},          {"RGB_PIN", RGB_PIN, "rgb", false},
};
static const int kPinCount = (int)(sizeof(kPins) / sizeof(kPins[0]));

// Hardware strapping pins on ESP32-S3: GPIO 0 (boot mode), 3 (JTAG source), 45 (VDD_SPI), 46 (ROM/boot mode).
inline bool gpio_is_strapping_pin(int g) {
    return g == 0 || g == 3 || g == 45 || g == 46;
}

// Conditional strapping pins verified compatible with v12 passive SPI/I2S peripherals:
//   GPIO 3 (RFID_MOSI output) and GPIO 46 (INMP441 SD tri-states when BCLK/WS idle at reset, weak pull-down).
inline bool gpio_is_conditional_strap(int g) {
    return g == 3 || g == 46;
}

// Pins the ESP32-S3 N16R8 module cannot assign as peripheral GPIO, or reserved for host transport / v12 contract:
//  0, 45          hard boot/flash voltage strapping     19, 20   native USB D-/D+ (esp32s3 transport)
//  26-32          SPI flash                             33-37    octal PSRAM (N16R8)
//  43, 44         UART0 TX/RX (CH343 serial bridge)     15       intentionally unused per v12 contract
inline bool gpio_unavailable_on_n16r8(int g) {
    if (g < 0 || g > 48) return true;
    if (g == 0 || g == 45) return true;
    if (g == 15) return true;
    if (g == 19 || g == 20) return true;
    if (g >= 26 && g <= 37) return true;
    if (g == 43 || g == 44) return true;
    return false;
}

}  // namespace torqva_pins
