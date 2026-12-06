# Hardware Specification & Pinout Guide

> **Note:** the pin map below is the one in `firmware/lib/torqva_core/drivers/pinmap.h`, the authoritative source (a test, `test_hardware_pin_docs.py`, keeps this table equal to it). It is the intended wiring, not a verified wiring contract: what is physically connected has to be confirmed by a person, wire by wire. `firmware/` is the sole supported firmware. The hardware is not ready for physical motor operation.


## 1. Overview
The Smart DC Motor Monitoring and Predictive Maintenance System utilizes an **ESP32-S3** microcontroller paired with industrial-grade sensors and a high-current **BTS7960 DC Motor Driver** for an RS-775 24V DC Motor.

---

## 2. Microcontroller & Sensor Summary

| Module / Sensor | Primary Function | Protocol / Interface | Operating Voltage |
|---|---|---|---|
| **ESP32-S3** | Microcontroller & Processing Unit | Wi-Fi 802.11 b/g/n, Dual I2C | 3.3V Logic |
| **ADXL345** | 3-Axis Acceleration & Vibration RMS | I2C (Bus 0, Address `0x53`) | 3.3V |
| **DS18B20** | Casing Temperature (°C) | OneWire (4.7kΩ pull-up) | 3.3V |
| **INA219** | DC Bus Voltage ($V$), Current ($A$), Power ($W$) | I2C (Bus 1, Address `0x40`) | 3.3V Logic / Up to 26V DC Rail |
| **A3144** | Shaft RPM Hall Interrupt | Open-collector output on GPIO 9 (`INPUT_PULLUP`) | **4.5 V to 24 V** (datasheet). 3.3 V is below the minimum; which rail the rig uses is NOT VERIFIED |
| **SH1106 OLED** | 1.3" 128x64 Local Status Display | I2C (Bus 0) | 3.3V |
| **BTS7960** | 43A High-Power DC Motor Driver | PWM & Enable Pins | 3.3V Logic / 24V Motor Bus |
| **Status LEDs** | Individual Sensor Health Indicators | Digital GPIO Outputs | 3.3V |
| **Buzzer** | Audible Sensor Fault Alert | Digital GPIO Output | 3.3V |

---

## 3. ESP32-S3 Hardware Pin Mapping

> [!IMPORTANT]
> Source of truth: `firmware/lib/torqva_core/drivers/pinmap.h`. The previous table here (an older revision of the retired sketch's wiring) put ADXL345 on GPIO 4/5 and the BTS7960 on GPIO 15 to 18; none of that is the firmware's map. The earlier revision survives only in Git history.

| Function / Signal | Pin Name | ESP32-S3 GPIO | Interface / Mode | Notes & Wiring |
|---|---|---|---|---|
| **OLED SH1106 SDA** | `OLED_SDA` | `GPIO 4` | Software I2C | Annunciation only |
| **OLED SH1106 SCL** | `OLED_SCL` | `GPIO 5` | Software I2C | Annunciation only |
| **ADXL345 SDA** | `ADXL_SDA` | `GPIO 16` | I2C Bus 0 | Address `0x53` (SDO to GND) |
| **ADXL345 SCL** | `ADXL_SCL` | `GPIO 17` | I2C Bus 0 | |
| **INA219 SDA** | `INA_SDA` | `GPIO 7` | I2C Bus 1 | Dedicated bus for the high-side sensor, address `0x40` |
| **INA219 SCL** | `INA_SCL` | `GPIO 8` | I2C Bus 1 | |
| **DS18B20 Temp** | `TEMP_DATA` | `GPIO 6` | OneWire | Requires 4.7kΩ pull-up resistor to 3.3V |
| **A3144 Hall RPM**| `HALL_INPUT` | `GPIO 9` | Digital Interrupt | `FALLING` edge, `INPUT_PULLUP`; the output must never be pulled above 3.3 V |
| **Hall status LED**| `LED_MOTOR` | `GPIO 10` | Digital Output | Active HIGH when the Hall sensor is healthy |
| **TEMP status LED**| `LED_TEMP` | `GPIO 11` | Digital Output | Active HIGH when DS18B20 is healthy |
| **ADXL status LED**| `LED_ACCEL` | `GPIO 12` | Digital Output | Active HIGH when ADXL345 is healthy |
| **INA status LED** | `LED_INA` | `GPIO 13` | Digital Output | Active HIGH when INA219 is healthy |
| **Buzzer Output** | `BUZZER` | `GPIO 14` | Digital Output | Active HIGH on sensor fault |
| **BTS7960 R_EN**  | `R_EN` | `GPIO 18` | Digital Output | Forward Enable (HIGH = ON, LOW = OFF) |
| **BTS7960 L_EN**  | `L_EN` | `GPIO 21` | Digital Output | Reverse Enable, held LOW (reverse is never driven) |
| **BTS7960 RPWM**  | `RPWM` | `GPIO 38` | PWM Output (20 kHz) | Forward PWM |
| **BTS7960 LPWM**  | `LPWM` | `GPIO 39` | Digital Output | Reverse PWM, always 0 |
| **RC522 SS**      | `RFID_SS` | `GPIO 1` | SPI | RFID reader |
| **RC522 SCK**     | `RFID_SCK` | `GPIO 2` | SPI | |
| **RC522 MOSI**    | `RFID_MOSI` | `GPIO 3` | SPI | Conditional strapping pin, safe with this passive peripheral |
| **RC522 MISO**    | `RFID_MISO` | `GPIO 40` | SPI | |
| **RC522 RST**     | `RFID_RST` | `GPIO 41` | Digital Output | |
| **INMP441 BCLK**  | `MIC_BCLK` | `GPIO 47` | I2S | Microphone |
| **INMP441 WS**    | `MIC_WS` | `GPIO 48` | I2S | |
| **INMP441 SD**    | `MIC_DIN` | `GPIO 46` | I2S | Strapping pin, safe: SD tri-states while the clocks are idle |
| **Mic status LED**| `LED_MIC` | `GPIO 42` | Digital Output | Active HIGH when the microphone is healthy |

No pin is assigned to a motor relay, a local reset button, an E-stop input or an RGB LED (`MOTOR_RELAY`, `LOCAL_RESET_BUTTON`, `ESTOP_INPUT`, `RGB_PIN` are `UNCONFIGURED`); GPIO 15 is intentionally unused.

---

## 4. BTS7960 Motor Driver Integration Safety

- **Do NOT connect the motor directly to ESP32-S3 GPIO pins.**
- The BTS7960 motor driver handles the high current (up to 43A) required by the RS-775 24V DC motor.
- ESP32-S3 controls the motor driver through 3.3V logic signals on GPIO 18, 21, 38 and 39 (`R_EN`, `L_EN`, `RPWM`, `LPWM`).
- Common Ground (GND) must be tied between ESP32-S3, BTS7960 logic GND, and the 24V power supply GND.
