/*
  TORQVA - Integrated Firmware v12 (ESP32-S3 N16R8, Arduino core 3.x)
  GPIO15 is intentionally unused.

  INMP441: SCK=GPIO47, WS=GPIO48, SD=GPIO46, L/R=GND, VDD=3.3V, GND=GND

  LED1 = Hall effect sensor   LED2 = Temperature (DS18B20)
  LED3 = Accelerometer        LED4 = Current sensor (INA219)
  LED5 = Sound sensor (INMP441) on GPIO42
  Solid ON = working, fast blink = ERROR, OFF = not tested yet

  BUZZER: beeps (2 s) ONLY when a sensor fails.
  RGB LED: disabled (GPIO48 is used by the microphone).

  Serial (115200): s = start, x = stop, + / - = speed +/-10%
  RFID card: tap = STOP motor, tap again = RUN motor.
*/

#include <Wire.h>
#include <SPI.h>
#include <U8g2lib.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_ADXL345_U.h>
#include <Adafruit_INA219.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <MFRC522.h>
#include <ESP_I2S.h>

// ---------------- PIN MAP ----------------
#define OLED_SCL 5
#define OLED_SDA 4
#define ADXL_SDA 16
#define ADXL_SCL 17
#define INA_SDA  7
#define INA_SCL  8
#define DS18_PIN 6
#define HALL_PIN 9
#define LED1 10   // Hall
#define LED2 11   // Temperature
#define LED3 12   // Accelerometer
#define LED4 13   // Current sensor
#define LED5 42   // Sound sensor (INMP441)
#define BUZZER 14
#define BTS_REN 18
#define BTS_LEN 21
#define BTS_RPWM 38
#define BTS_LPWM 39
#define RFID_SS   1
#define RFID_SCK  2
#define RFID_MOSI 3
#define RFID_MISO 40
#define RFID_RST  41
#define MIC_BCLK 47
#define MIC_WS   48   // INMP441 WS on GPIO48
#define MIC_DIN  46
#define RGB_PIN  -1   // RGB disabled (GPIO48 is used by the microphone)

// ---------------- SETTINGS ----------------
#define ADXL_ADDR       0x53        // change to 0x1D if SDO is tied to 3.3V
#define INA_ADDR        0x40
#define HALL_PULSES_PER_REV 1       // number of magnets on the shaft
#define RPM_LIMIT       2000.0f     // pulses faster than this are noise
#define RPM_TIMEOUT_MS  2000        // no pulse for 2 s -> RPM = 0
#define HALL_FAULT_MS   3000        // motor running, no pulse this long -> Hall fault
#define PWM_FREQ 20000
#define PWM_BITS 8
#define START_PCT       50
#define MIN_RUN_PCT     35
#define KICK_MS         300
#define TEMP_WARN_C     60.0
#define CURRENT_WARN_MA 2500.0
#define OVERCURRENT_MA  4000.0
#define OC_GRACE_MS     1500
#define OC_HOLD_MS      500
#define VIB_WARN_MS2    6.0
#define SOUND_OFFSET_DB 120.0       // converts dBFS to approx dB SPL
#define SOUND_WARN_DB   100.0       // used for the Warning text only
#define SAMPLE_RATE     16000
#define MIC_SAMPLES     1024

#define BEEP_ALERT_MS   2000        // sensor-fail beep length

// min time between valid pulses (microseconds) so RPM can never exceed RPM_LIMIT
#define HALL_MIN_US ((uint32_t)(60000000.0f / (RPM_LIMIT * HALL_PULSES_PER_REV)))

// RGB colors for 10%..100% speed (R,G,B) - only used if RGB_PIN >= 0
const uint8_t speedColors[10][3] = {
  {0, 0, 40},    // 10%  blue
  {0, 20, 40},   // 20%  azure
  {0, 40, 40},   // 30%  cyan
  {0, 40, 15},   // 40%  spring green
  {0, 40, 0},    // 50%  green
  {20, 40, 0},   // 60%  lime
  {40, 40, 0},   // 70%  yellow
  {40, 20, 0},   // 80%  orange
  {40, 0, 0},    // 90%  red
  {40, 0, 30}    // 100% magenta
};

// ---------------- OBJECTS ----------------
U8G2_SH1106_128X64_NONAME_F_SW_I2C oled(U8G2_R0, OLED_SCL, OLED_SDA, U8X8_PIN_NONE);
TwoWire I2C_INA = TwoWire(1);
Adafruit_ADXL345_Unified accel(12345);
Adafruit_INA219 ina219;
OneWire oneWire(DS18_PIN);
DallasTemperature ds18(&oneWire);
MFRC522 rfid(RFID_SS, RFID_RST);
I2SClass i2s;

// ---------------- STATE ----------------
// sensor status: 0 = not tested, 1 = OK, 2 = FAULT
enum { ST_UNKNOWN = 0, ST_OK = 1, ST_FAULT = 2 };
uint8_t stHall = ST_UNKNOWN, stTemp = ST_UNKNOWN, stAccel = ST_UNKNOWN, stCurr = ST_UNKNOWN, stMic = ST_UNKNOWN;
uint8_t prevHall = ST_UNKNOWN, prevTemp = ST_UNKNOWN, prevAccel = ST_UNKNOWN, prevCurr = ST_UNKNOWN, prevMic = ST_UNKNOWN;

bool rfidOk = false, micOk = false;
int micNoData = 0;
volatile uint32_t hallLastUs = 0, hallPeriodUs = 0;
float tempC = NAN, busV = 0, currentMA = 0, vibMS2 = 0, soundDb = 0, rpm = 0;
int targetPct = 0, currentPct = 0;
bool motorRun = false, emergency = false;
unsigned long tSensor = 0, tOled = 0, tSerial = 0, tMic = 0, tRamp = 0, tRpm = 0, tLastScan = 0, tRetry = 0;
unsigned long tStart = 0, kickUntil = 0, ocSince = 0;
unsigned long buzzUntil = 0;
int lastRgbIdx = -2;
String lastUID = "-";

void IRAM_ATTR hallISR() {
  uint32_t now = micros();
  uint32_t dt = now - hallLastUs;
  if (hallLastUs != 0 && dt < HALL_MIN_US) return;   // reject noise
  if (hallLastUs != 0) hallPeriodUs = dt;
  hallLastUs = now;
  if (hallLastUs == 0) hallLastUs = 1;
}

// ---------------- BUZZER (non-blocking, sensor-fail only) ----------------
void buzzerBeep(unsigned long ms) {
  unsigned long end = millis() + ms;
  if ((long)(end - buzzUntil) > 0) buzzUntil = end;
}

void updateBuzzer() {
  digitalWrite(BUZZER, ((long)(buzzUntil - millis()) > 0) ? HIGH : LOW);
}

// ---------------- RGB LED (speed color, disabled when RGB_PIN < 0) ----------------
void updateRGB() {
  if (RGB_PIN < 0) return;
  int idx = -1;                                   // -1 = off
  if (motorRun && !emergency && currentPct > 0) {
    idx = constrain((currentPct + 9) / 10, 1, 10) - 1;
  }
  if (idx == lastRgbIdx) return;                  // only write when color changes
  lastRgbIdx = idx;
  if (idx < 0) neopixelWrite(RGB_PIN, 0, 0, 0);
  else neopixelWrite(RGB_PIN, speedColors[idx][0], speedColors[idx][1], speedColors[idx][2]);
}

// ---------------- MOTOR ----------------
void motorOutput(int pct) {
  pct = constrain(pct, 0, 100);
  if (pct > 0 && pct < MIN_RUN_PCT) pct = MIN_RUN_PCT;
  ledcWrite(BTS_RPWM, map(pct, 0, 100, 0, 255));
  ledcWrite(BTS_LPWM, 0);
}

void motorDisable() {
  ledcWrite(BTS_RPWM, 0);
  ledcWrite(BTS_LPWM, 0);
  digitalWrite(BTS_REN, LOW);
  digitalWrite(BTS_LEN, LOW);
  currentPct = 0;
  kickUntil = 0;
}

void motorEnable() {
  digitalWrite(BTS_REN, HIGH);
  digitalWrite(BTS_LEN, HIGH);
}

void stopMotor() {
  motorRun = false;
  motorDisable();
}

void startMotor() {
  if (emergency) { Serial.println("Blocked: emergency active. Tap RFID card to clear."); return; }
  if (targetPct == 0) targetPct = START_PCT;
  motorRun = true;
  motorEnable();
  currentPct = targetPct;
  tStart = millis();
  kickUntil = tStart + KICK_MS;
  ocSince = 0;
  motorOutput(100);
  Serial.printf("Motor START: target %d%%\n", targetPct);
}

void setEmergency(bool on) {
  emergency = on;
  if (on) {
    stopMotor();
    Serial.println("!!! EMERGENCY STOP ACTIVE !!!");
  } else {
    Serial.println("Emergency cleared. Tap card again to run.");
  }
}

void handleSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 's' || c == 'S') startMotor();
    else if (c == 'x' || c == 'X') { stopMotor(); Serial.println("Motor STOP"); }
    else if (c == '+') {
      targetPct = min(100, targetPct + 10);
      if (motorRun) currentPct = targetPct;
      Serial.printf("Target speed %d%%\n", targetPct);
    } else if (c == '-') {
      targetPct = max(0, targetPct - 10);
      if (motorRun) currentPct = targetPct;
      Serial.printf("Target speed %d%%\n", targetPct);
    }
  }
}

// ---------------- RFID ----------------
bool rfidDetect() {
  byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  return (v != 0x00 && v != 0xFF);
}

void readRFID() {
  if (millis() - tLastScan < 1500) return;
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) return;
  tLastScan = millis();
  lastUID = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) lastUID += "0";
    lastUID += String(rfid.uid.uidByte[i], HEX);
  }
  lastUID.toUpperCase();
  Serial.println("RFID card: " + lastUID);
  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();

  if (emergency) {
    setEmergency(false);
  } else if (motorRun) {
    stopMotor();
    Serial.println("Card tap: motor STOPPED");
  } else {
    startMotor();
    Serial.println("Card tap: motor RUNNING");
  }
}

// ---------------- MIC ----------------
void micInit() {
  i2s.end();                                   // safe if not started yet
  i2s.setPins(MIC_BCLK, MIC_WS, -1, MIC_DIN);
  micOk = i2s.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT,
                    I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
  micNoData = 0;
}

void readMic() {
  if (!micOk) {                                // start failed: retry every call (3 s)
    stMic = ST_FAULT;
    Serial.println("MIC: not started, retrying...");
    micInit();
    Serial.println(micOk ? "INMP441 OK" : "INMP441 FAILED");
    soundDb = 0;
    return;
  }
  static int32_t buf[MIC_SAMPLES];
  size_t bytes = MIC_SAMPLES * sizeof(int32_t);
  i2s.readBytes((char*)buf, bytes);          // flush stale data
  size_t got = i2s.readBytes((char*)buf, bytes);
  int n = got / sizeof(int32_t);
  if (n < 64) { soundDb = 0; micNoData++; }
  else {
    double sum = 0, mean = 0;
    int32_t maxAbs = 0;
    for (int i = 0; i < n; i++) {
      int32_t v = buf[i] >> 8;
      mean += v;
      if (abs(v) > maxAbs) maxAbs = abs(v);
    }
    mean /= n;
    for (int i = 0; i < n; i++) {
      double s = (buf[i] >> 8) - mean;
      sum += s * s;
    }
    double rms = sqrt(sum / n);
    if (maxAbs == 0) micNoData++;              // only zeros = no signal from mic
    else { micNoData = 0; stMic = ST_OK; }     // real data = microphone working
    if (rms < 1) soundDb = 0;
    else {
      soundDb = 20.0 * log10(rms / 8388608.0) + SOUND_OFFSET_DB;
      if (soundDb < 0) soundDb = 0;
    }
  }

  if (micNoData >= 2) {                        // no data twice in a row: restart I2S
    stMic = ST_FAULT;
    Serial.println("MIC: no data - restarting. Check WS wire on GPIO48, SCK on 47, SD on 46, 3.3V, GND, L/R to GND.");
    micInit();
  }
}

// ---------------- SENSORS + HEALTH CHECKS ----------------
bool i2cPing(TwoWire &w, uint8_t addr) {
  w.beginTransmission(addr);
  return w.endTransmission() == 0;
}

void readSensors() {
  // ---- Temperature DS18B20 ----
  float t = ds18.getTempCByIndex(0);
  if (t > -100 && t < 125) { tempC = t; stTemp = ST_OK; }
  else { stTemp = ST_FAULT; }
  ds18.requestTemperatures();

  // ---- Current sensor INA219 ----
  if (i2cPing(I2C_INA, INA_ADDR)) {
    busV = ina219.getBusVoltage_V();
    currentMA = ina219.getCurrent_mA();
    stCurr = ST_OK;
  } else {
    stCurr = ST_FAULT;
  }

  // ---- Accelerometer ADXL345 ----
  if (i2cPing(Wire, ADXL_ADDR)) {
    sensors_event_t e;
    accel.getEvent(&e);
    float x = e.acceleration.x, y = e.acceleration.y, z = e.acceleration.z;
    if (x == 0 && y == 0 && z == 0) {
      stAccel = ST_FAULT;
    } else {
      vibMS2 = fabs(sqrt(x * x + y * y + z * z) - 9.81f);
      stAccel = ST_OK;
    }
  } else {
    stAccel = ST_FAULT;
  }
}

void retryFaulty() {
  if (stAccel == ST_FAULT && i2cPing(Wire, ADXL_ADDR)) {
    if (accel.begin(ADXL_ADDR)) accel.setRange(ADXL345_RANGE_4_G);
  }
  if (stCurr == ST_FAULT && i2cPing(I2C_INA, INA_ADDR)) {
    ina219.begin(&I2C_INA);
  }

  // RFID reader auto-recovery
  if (!rfidDetect()) {
    if (rfidOk) Serial.println("RFID reader lost - trying to re-initialize...");
    rfidOk = false;
    rfid.PCD_Init();
    if (rfidDetect()) {
      rfidOk = true;
      Serial.println("RFID reader recovered.");
    }
  } else if (!rfidOk) {
    rfidOk = true;
    Serial.println("RFID reader detected.");
  }
}

void checkHall() {
  noInterrupts();
  uint32_t last = hallLastUs;
  interrupts();
  bool recentPulse = (last != 0) && ((uint32_t)(micros() - last) < (uint32_t)HALL_FAULT_MS * 1000UL);
  if (recentPulse) {
    stHall = ST_OK;
  } else if (motorRun && (millis() - tStart > HALL_FAULT_MS)) {
    stHall = ST_FAULT;
  }
}

void calcRPM() {
  if (millis() - tRpm < 250) return;
  tRpm = millis();
  noInterrupts();
  uint32_t period = hallPeriodUs;
  uint32_t last = hallLastUs;
  interrupts();

  float r = 0;
  if (last != 0 && period > 0 && (uint32_t)(micros() - last) < (uint32_t)RPM_TIMEOUT_MS * 1000UL) {
    r = 60000000.0f / ((float)period * HALL_PULSES_PER_REV);
  }
  rpm = (r == 0) ? 0 : (rpm * 0.5f + r * 0.5f);
  if (rpm < 1) rpm = 0;
}

// ---------------- ERROR REPORTING ----------------
void report(const char* name, uint8_t &now, uint8_t &prev) {
  if (now == prev) return;
  if (now == ST_FAULT) {
    Serial.printf(">>> ERROR DETECTED: %s sensor <<<\n", name);
    buzzerBeep(BEEP_ALERT_MS);            // the only place the buzzer sounds
  } else if (now == ST_OK && prev == ST_FAULT) {
    Serial.printf("RECOVERED: %s sensor OK\n", name);
  } else if (now == ST_OK) {
    Serial.printf("%s sensor OK\n", name);
  }
  prev = now;
}

bool anyError() {
  return stHall == ST_FAULT || stTemp == ST_FAULT || stAccel == ST_FAULT || stCurr == ST_FAULT || stMic == ST_FAULT;
}

void driveLed(int pin, uint8_t st) {
  bool blink = (millis() / 150) % 2;
  if (st == ST_OK) digitalWrite(pin, HIGH);
  else if (st == ST_FAULT) digitalWrite(pin, blink);
  else digitalWrite(pin, LOW);
}

bool warning() {
  return (tempC > TEMP_WARN_C) || (currentMA > CURRENT_WARN_MA) ||
         (vibMS2 > VIB_WARN_MS2) || (soundDb > SOUND_WARN_DB);
}

void updateOutputs() {
  driveLed(LED1, stHall);
  driveLed(LED2, stTemp);
  driveLed(LED3, stAccel);
  driveLed(LED4, stCurr);
  driveLed(LED5, stMic);
  updateRGB();
  updateBuzzer();
}

void ledTest() {
  int leds[5] = {LED1, LED2, LED3, LED4, LED5};
  for (int i = 0; i < 5; i++) {
    digitalWrite(leds[i], HIGH);
    Serial.printf("LED%d (GPIO%d) ON\n", i + 1, leds[i]);
    delay(300);
    digitalWrite(leds[i], LOW);
  }
}

// ---------------- DISPLAY ----------------
void drawOLED() {
  char l[40];
  oled.clearBuffer();
  oled.setFont(u8g2_font_6x10_tr);
  snprintf(l, sizeof(l), "TORQVA  %s", emergency ? "E-STOP" : (motorRun ? "RUN" : "STOP"));
  oled.drawStr(0, 9, l);
  snprintf(l, sizeof(l), "T:%.1fC  V:%.2fV", isnan(tempC) ? 0.0 : tempC, busV);
  oled.drawStr(0, 21, l);
  snprintf(l, sizeof(l), "I:%.0fmA Vib:%.2f", currentMA, vibMS2);
  oled.drawStr(0, 33, l);
  snprintf(l, sizeof(l), "RPM:%.0f PWM:%d%%", rpm, currentPct);
  oled.drawStr(0, 45, l);

  if (anyError()) {
    snprintf(l, sizeof(l), "ERR:%s%s%s%s%s",
             stHall == ST_FAULT ? " HALL" : "",
             stTemp == ST_FAULT ? " TEMP" : "",
             stAccel == ST_FAULT ? " ACC" : "",
             stCurr == ST_FAULT ? " CUR" : "",
             stMic == ST_FAULT ? " MIC" : "");
    oled.drawStr(0, 57, l);
  } else if (!rfidOk) {
    oled.drawStr(0, 57, "RFID reader ERROR");
  } else {
    snprintf(l, sizeof(l), "Sensors OK %.0fdB", soundDb);
    oled.drawStr(0, 57, l);
  }
  oled.sendBuffer();
}

const char* stText(uint8_t s) { return s == ST_OK ? "OK" : (s == ST_FAULT ? "ERROR" : "not tested"); }

void printSerial() {
  Serial.println("------ TORQVA ------");
  Serial.printf("State: %s | PWM: %d%% (target %d%%)\n",
                emergency ? "EMERGENCY" : (motorRun ? "RUN" : "STOP"), currentPct, targetPct);
  Serial.printf("Temp: %.2f C | Bus: %.2f V | Current: %.1f mA\n", tempC, busV, currentMA);
  Serial.printf("Vibration: %.2f m/s2 | RPM: %.0f | Sound: %.1f dB\n", vibMS2, rpm, soundDb);
  Serial.printf("Last RFID: %s | Warning: %s\n", lastUID.c_str(), warning() ? "YES" : "no");
  Serial.printf("RFID reader: %s\n", rfidOk ? "OK" : "NOT FOUND - check wiring");
  Serial.printf("LED1 Hall: %s | LED2 Temp: %s | LED3 Accel: %s | LED4 Current: %s | LED5 Sound: %s\n",
                stText(stHall), stText(stTemp), stText(stAccel), stText(stCurr), stText(stMic));
  if (anyError()) Serial.println("*** ERROR DETECTED: check sensor(s) marked ERROR ***");
}

// ---------------- SETUP / LOOP ----------------
void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("TORQVA booting...");

  pinMode(LED1, OUTPUT); pinMode(LED2, OUTPUT);
  pinMode(LED3, OUTPUT); pinMode(LED4, OUTPUT);
  pinMode(LED5, OUTPUT);
  pinMode(BUZZER, OUTPUT);
  digitalWrite(BUZZER, LOW);
  pinMode(BTS_REN, OUTPUT); pinMode(BTS_LEN, OUTPUT);
  ledcAttach(BTS_RPWM, PWM_FREQ, PWM_BITS);
  ledcAttach(BTS_LPWM, PWM_FREQ, PWM_BITS);
  motorDisable();
  if (RGB_PIN >= 0) neopixelWrite(RGB_PIN, 0, 0, 0);

  ledTest();

  pinMode(HALL_PIN, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(HALL_PIN), hallISR, FALLING);

  oled.begin();
  oled.clearBuffer();
  oled.setFont(u8g2_font_6x10_tr);
  oled.drawStr(0, 20, "TORQVA starting...");
  oled.sendBuffer();

  Wire.begin(ADXL_SDA, ADXL_SCL);
  if (accel.begin(ADXL_ADDR)) accel.setRange(ADXL345_RANGE_4_G);

  I2C_INA.begin(INA_SDA, INA_SCL);
  ina219.begin(&I2C_INA);

  ds18.begin();
  ds18.setWaitForConversion(false);
  ds18.requestTemperatures();
  Serial.printf("DS18B20 devices: %d\n", ds18.getDeviceCount());

  SPI.begin(RFID_SCK, RFID_MISO, RFID_MOSI, RFID_SS);
  rfid.PCD_Init();
  delay(50);
  byte ver = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  rfidOk = (ver != 0x00 && ver != 0xFF);
  Serial.printf("RC522 version 0x%02X %s\n", ver, rfidOk ? "OK" : "NOT FOUND (will keep retrying)");

  micInit();
  Serial.println(micOk ? "INMP441 OK" : "INMP441 FAILED");

  delay(800);                 // let DS18B20 finish first conversion
  readSensors();
  report("Temperature", stTemp, prevTemp);
  report("Accelerometer", stAccel, prevAccel);
  report("Current", stCurr, prevCurr);

  Serial.println("Ready. Tap RFID card = run/stop. Serial: s=start x=stop +/- speed.");
  Serial.println("LED1=Hall LED2=Temp LED3=Accel LED4=Current LED5=Sound. Solid=OK, fast blink=ERROR.");
}

void loop() {
  unsigned long now = millis();

  handleSerial();
  if (rfidOk) readRFID();

  if (now - tRamp >= 20) {
    tRamp = now;
    if (motorRun && !emergency) {
      if (now < kickUntil) motorOutput(100);
      else motorOutput(currentPct);
    }
  }

  calcRPM();
  checkHall();

  if (now - tSensor >= 1000) { tSensor = now; readSensors(); }
  if (now - tMic >= 3000)    { tMic = now;    readMic(); }
  if (now - tRetry >= 5000)  { tRetry = now;  retryFaulty(); }

  report("Hall effect", stHall, prevHall);
  report("Temperature", stTemp, prevTemp);
  report("Accelerometer", stAccel, prevAccel);
  report("Current", stCurr, prevCurr);
  report("Microphone", stMic, prevMic);

  if (motorRun && stCurr == ST_OK && (now - tStart > OC_GRACE_MS) && currentMA > OVERCURRENT_MA) {
    if (ocSince == 0) ocSince = now;
    if (now - ocSince > OC_HOLD_MS) {
      setEmergency(true);
      Serial.println("Auto E-STOP: sustained overcurrent");
    }
  } else {
    ocSince = 0;
  }

  updateOutputs();
  if (now - tOled >= 500)    { tOled = now;   drawOLED(); }
  if (now - tSerial >= 2000) { tSerial = now; printSerial(); }
}