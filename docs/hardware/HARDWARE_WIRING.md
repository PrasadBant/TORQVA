# Hardware Wiring & Physical Bench Safety Specification (Phase 6)

> **Note:** the GPIO numbers below follow `firmware/lib/torqva_core/drivers/pinmap.h`, the authoritative map (a test keeps them equal). They are the intended wiring, not a verified wiring contract: what is physically connected has to be confirmed by a person. An earlier revision of this table, carried over from the retired legacy sketch, listed the A3144 output on GPIO 5 and both I2C buses on GPIO 8/9; GPIO 9 is the Hall input in the firmware, so wiring built from that table does not reach it. `firmware/` is the sole supported firmware. The hardware is not ready for physical motor operation.


## 1. Physical Bench Safety Procedure

> [!CAUTION]
> **ELECTRICAL & MECHANICAL SAFETY MANDATES**:
> 1. **THE FIRMWARE DRIVES THE MOTOR**: the ESP32-S3 sends PWM and enable signals to the BTS7960 driver on an authenticated operator command, and the firmware's own protections stop it. Treat the rig as live whenever the motor supply is on. (An earlier revision of this line, from the monitoring-only legacy sketch, said the ESP32 did not drive the motor.)
> 2. **INDEPENDENT MOTOR POWER SUPPLY**: The RS-775 24V DC motor must be powered by an external current-limited DC bench power supply (e.g. 24V / 5A) or dedicated fused 24V DC rail. **NEVER** attempt to power the motor from the ESP32-S3 development board or USB bus.
> 3. **VOLTAGE ISOLATION & COMMON GROUND**:
>    - ESP32-S3 GPIO pins operate strictly at **3.3V logic** with a maximum tolerance of 3.6V.
>    - The 24V motor power rail must connect **ONLY** across the INA219 `VIN+` and `VIN-` screw terminals.
>    - A common DC ground reference (**GND**) must be established between the ESP32-S3 board, sensor breakout boards, and the power supply negative terminal.
> 4. **MECHANICAL STABILITY & ROTATIONAL HAZARD**:
>    - Clamp or bolt the RS-775 motor securely to a rigid test bench baseplate. An unmounted 775 motor can torque-twist and cause wire damage or physical injury.
>    - Affix the neodymium magnet firmly to the rotating shaft (using epoxied collar or hub). Ensure clearance of 1–3 mm between the magnet and A3144 Hall-Effect sensor face.
>    - Keep hands, loose cables, clothing, and tools well clear of the exposed rotating shaft and coupling at all times.
> 5. **EMERGENCY STOP CONDITION**:
>    - Disconnect the 24V DC motor power supply immediately if abnormal current draw (>3.0A unloaded), rapid thermal runaway (>65°C within 1 minute), excessive unbalance vibration, stalling, or electrical arcing is observed.

---

## 2. Component Pinout & Wiring Table

HISTORICAL pin table (an older revision of the retired sketch's wiring). It can disagree with the authoritative map `firmware/lib/torqva_core/drivers/pinmap.h` (for example BTS7960 and ADXL345 pins); where they differ, `pinmap.h` wins, and neither is a verified wiring contract. The table below is that historical table:

| Component | Pin / Signal | ESP32-S3 GPIO | Power Rail | Ground | Wiring & Pull-Up Notes |
|---|---|---|---|---|---|
| **ADXL345** (Vibration) | `VCC` | — | `3.3V` | `GND` | Decoupled 3.3V supply from ESP32 board |
| | `GND` | — | — | `GND` | Common ground bus |
| | `SDA` | `GPIO 16` | — | — | I2C bus 0 data (`ADXL_SDA`, address `0x53`) |
| | `SCL` | `GPIO 17` | — | — | I2C bus 0 clock (`ADXL_SCL`) |
| | `CS` | — | `3.3V` | — | Tied HIGH to select I2C mode |
| | `SDO / ALT` | — | — | `GND` | Tied to GND for address `0x53` (or 3.3V for `0x1D`) |
| **INA219** (Power) | `VCC` | — | `3.3V` | `GND` | Logic supply from ESP32 3.3V rail |
| | `GND` | — | — | `GND` | Common ground bus |
| | `SDA` | `GPIO 7` | — | — | I2C bus 1 data (`INA_SDA`, address `0x40`; its own bus) |
| | `SCL` | `GPIO 8` | — | — | I2C bus 1 clock (`INA_SCL`) |
| | `VIN+` | — | `+24V Supply` | — | High-side power supply positive terminal |
| | `VIN-` | — | `Motor (+)` | — | Downstream connection to motor positive terminal |
| **DS18B20** (Temperature)| `VCC` / Red | — | `3.3V` | `GND` | 3.3V sensor supply |
| | `GND` / Black | — | — | `GND` | Common ground bus |
| | `DATA` / Yellow | `GPIO 6` | — | — | **Requires 4.7kΩ pull-up resistor** between `DATA` and `3.3V`. Corrected 5 Dec 2026 from `TEMP_DATA` in `pinmap.h`; this table said `GPIO 4`, which the firmware uses for `OLED_SDA` |
| **A3144** (Hall RPM) | `VCC` / Pin 1 | — | `4.5 V to 24 V` (datasheet) | `GND` | **3.3 V is below the A3144's minimum supply.** Which rail the rig uses is NOT VERIFIED; measure it at the sensor. A 5 V supply is within range. |
| | `GND` / Pin 2 | — | — | `GND` | Common ground bus |
| | `OUT` / Pin 3 | `GPIO 9` | — | — | `HALL_INPUT`: open-collector output with ESP32 `INPUT_PULLUP` enabled. Pull it up to 3.3 V only, never to 5 V (GPIO 9 is not 5 V tolerant). Without a magnet at the face the line sits HIGH. |

---

## 3. I2C Bus Architecture & Device Discovery

The **ADXL345** and the **INA219** are on separate I2C buses:
- **ADXL345** (`Wire`, bus 0): SDA `GPIO 16`, SCL `GPIO 17`
- **INA219** (`TwoWire 1`, bus 1): SDA `GPIO 7`, SCL `GPIO 8`
- **Clock Frequency**: 100 kHz standard mode / 400 kHz fast mode

### I2C Address Map:
- **`0x40`**: Adafruit INA219 High-Side Power Monitor (Default address with `A0`/`A1` grounded).
- **`0x53`**: Analog Devices ADXL345 3-Axis Accelerometer (Default address with `SDO` pin grounded).
- *(Alternate `0x1D`)*: ADXL345 if `SDO` is pulled to 3.3V.

### I2C Scanner Diagnostic Procedure:
To verify device detection prior to running full monitoring firmware, run an I2C scan:
```cpp
#include <Wire.h>

void setup() {
  Serial.begin(115200);
  Wire.begin(16, 17); // ADXL345 bus: SDA=GPIO16, SCL=GPIO17 (the INA219 bus is SDA=GPIO7, SCL=GPIO8)
  Serial.println("\n--- Scanning I2C Bus (SDA: 16, SCL: 17) ---");
  for (byte address = 1; address < 127; address++) {
    Wire.beginTransmission(address);
    if (Wire.endTransmission() == 0) {
      Serial.printf("Found device at address 0x%02X\n", address);
    }
  }
}
void loop() {}
```

---

## 4. Mechanical Mounting Guidelines

1. **ADXL345 Accelerometer Mounting**:
   - Rigidly adhere or screw the ADXL345 breakout board onto the motor casing near the front drive bearing using non-conductive epoxy, thermal mounting tape, or a dedicated 3D-printed mounting bracket.
   - Orient the board such that one axis ($Z$) is perpendicular to the motor housing surface.
2. **DS18B20 Temperature Probe**:
   - Place the metallic probe directly against the motor stator casing.
   - Apply a small dab of thermal paste and secure with thermal insulation tape to minimize ambient cooling bias.
3. **A3144 Hall-Effect RPM Sensor**:
   - Fix the Hall sensor onto a stationary bracket facing the motor shaft.
   - Mount a small neodymium disc magnet onto the motor shaft or coupling sleeve with South pole facing the sensor face.
   - Maintain air gap of $1.5\text{ mm} \pm 0.5\text{ mm}$ (the figure carried over from the retired sketch; the gap at which this sensor and magnet actually switch is NOT VERIFIED).
   - The firmware assumes one pulse per revolution (`HALL_PULSES_PER_REV` in `firmware/src/drivers/config_pins.h`): one magnet.

---

## 5. Wi-Fi & Host Machine Network Configuration

1. **Device link**: the supported firmware talks to the backend over USB serial or over its authenticated Wi-Fi link, using the TORQVA device protocol. Wi-Fi is provisioned through the Firmware Manager, not by editing the firmware; see [WIFI_SETUP_GUIDE.md](WIFI_SETUP_GUIDE.md). The retired legacy sketch used unauthenticated HTTP/TCP to the backend; that path no longer exists.
2. **Windows Firewall Rule**:
   - Allow Python / Uvicorn inbound on port `8000` across Private networks:
     ```powershell
     New-NetFirewallRule -DisplayName "FastAPI Motor Monitor (Port 8000)" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
     ```

---

## 6. Pre-Power Checklist

- [ ] Motor securely bolted to bench plate.
- [ ] 24V DC bench power supply set to current limit (max 3.5A).
- [ ] INA219 high-side connections verified (`VIN+` to Power Supply +, `VIN-` to Motor +).
- [ ] Common ground established between ESP32 GND and power supply negative terminal.
- [ ] 4.7kΩ pull-up verified on DS18B20 `DATA` line.
- [ ] Shaft magnet secure and clear of wiring.
- [ ] ESP32-S3 connected via USB-C to host development PC.
