#include "sensors/rc522_driver.h"
#include <Arduino.h>
#include <SPI.h>
#include <string.h>

namespace torqva_hw {

namespace {
// MFRC522 registers & ISO14443A constants
constexpr uint8_t kCommandReg = 0x01;
constexpr uint8_t kComIEnReg = 0x02;
constexpr uint8_t kComIrqReg = 0x04;
constexpr uint8_t kErrorReg = 0x06;
constexpr uint8_t kFIFODataReg = 0x09;
constexpr uint8_t kFIFOLevelReg = 0x0A;
constexpr uint8_t kControlReg = 0x0C;
constexpr uint8_t kBitFramingReg = 0x0D;
constexpr uint8_t kCollReg = 0x0E;
constexpr uint8_t kModeReg = 0x11;
constexpr uint8_t kRFCfgReg = 0x26;
constexpr uint8_t kTxControlReg = 0x14;
constexpr uint8_t kTxASKReg = 0x15;
constexpr uint8_t kModWidthReg = 0x24;
constexpr uint8_t kTModeReg = 0x2A;
constexpr uint8_t kTPrescalerReg = 0x2B;
constexpr uint8_t kTReloadRegH = 0x2C;
constexpr uint8_t kTReloadRegL = 0x2D;
constexpr uint8_t kVersionReg = 0x37;

constexpr uint8_t kCmdIdle = 0x00;
constexpr uint8_t kCmdTransceive = 0x0C;
constexpr uint8_t kCmdSoftReset = 0x0F;

constexpr uint8_t kPiccREQA = 0x26;
constexpr uint8_t kPiccWUPA = 0x52;      // wakes a card in the HALT state too, so a card left on the reader still counts as present
constexpr uint8_t kPiccSelCL1 = 0x93;
constexpr uint8_t kPiccSelCL2 = 0x95;
constexpr uint8_t kPiccCascadeTag = 0x88;
constexpr uint8_t kPiccHaltA = 0x50;

static SPISettings kSpiCfg(4000000, MSBFIRST, SPI_MODE0);
}  // namespace

void Rc522Driver::begin(int sck, int miso, int mosi, int ss, int rst) {
    sck_ = sck; miso_ = miso; mosi_ = mosi; ss_ = ss; rst_ = rst;
    if (ss_ < 0 || sck_ < 0 || mosi_ < 0 || miso_ < 0) return;
    pinMode(ss_, OUTPUT);
    digitalWrite(ss_, HIGH);
    if (rst_ >= 0) {
        pinMode(rst_, OUTPUT);
        digitalWrite(rst_, HIGH);
    }
    SPI.begin(sck_, miso_, mosi_, ss_);
    started_ = true;
    reinit();
}

void Rc522Driver::reinit() {
    if (!started_) return;
    if (rst_ >= 0) {
        digitalWrite(rst_, LOW);
        delayMicroseconds(20);
        digitalWrite(rst_, HIGH);
        delay(50);                      // the oscillator needs ~40 ms after a hard reset; registers written earlier are silently lost
    } else {
        writeReg(kCommandReg, kCmdSoftReset);
        delay(50);
    }
    writeReg(kTModeReg, 0x80);
    writeReg(kTPrescalerReg, 0xA9);
    writeReg(kTReloadRegH, 0x03);
    writeReg(kTReloadRegL, 0xE8);
    writeReg(kTxASKReg, 0x40);
    writeReg(kModeReg, 0x3D);
    writeReg(kModWidthReg, 0x26);
    writeReg(kRFCfgReg, 0x70);       // receiver gain 48 dB (maximum): a key held a few centimetres away is read reliably
    setMask(kTxControlReg, 0x03);  // Antenna TX1/TX2 ON
}

uint8_t Rc522Driver::readReg(uint8_t reg) {
    if (!started_) return 0x00;
    SPI.beginTransaction(kSpiCfg);
    digitalWrite(ss_, LOW);
    SPI.transfer((uint8_t)(0x80 | ((reg << 1) & 0x7E)));
    uint8_t val = SPI.transfer(0x00);
    digitalWrite(ss_, HIGH);
    SPI.endTransaction();
    return val;
}

void Rc522Driver::writeReg(uint8_t reg, uint8_t val) {
    if (!started_) return;
    SPI.beginTransaction(kSpiCfg);
    digitalWrite(ss_, LOW);
    SPI.transfer((uint8_t)((reg << 1) & 0x7E));
    SPI.transfer(val);
    digitalWrite(ss_, HIGH);
    SPI.endTransaction();
}

void Rc522Driver::setMask(uint8_t reg, uint8_t mask) { writeReg(reg, (uint8_t)(readReg(reg) | mask)); }
void Rc522Driver::clearMask(uint8_t reg, uint8_t mask) { writeReg(reg, (uint8_t)(readReg(reg) & (uint8_t)(~mask))); }

uint8_t Rc522Driver::readVersion() { return readReg(kVersionReg); }
bool Rc522Driver::probe() {
    const uint8_t v = readVersion();
    return started_ && v != 0x00 && v != 0xFF;
}

bool Rc522Driver::transceive(uint8_t cmd, const uint8_t* tx, uint8_t tx_len, uint8_t* rx, uint8_t* rx_bits, uint8_t tx_last_bits) {
    writeReg(kCommandReg, kCmdIdle);
    writeReg(kComIrqReg, 0x7F);
    writeReg(kFIFOLevelReg, 0x80);
    for (uint8_t i = 0; i < tx_len; i++) writeReg(kFIFODataReg, tx[i]);
    writeReg(kBitFramingReg, (uint8_t)(tx_last_bits & 0x07));
    writeReg(kCommandReg, cmd);
    if (cmd == kCmdTransceive) setMask(kBitFramingReg, 0x80);

    const uint32_t deadline = millis() + 25;
    uint8_t irq = 0;
    while ((int32_t)(millis() - deadline) < 0) {
        irq = readReg(kComIrqReg);
        if (irq & 0x30) break;       // RxIRq or IdleIRq
        if (irq & 0x01) return false; // TimerIRq
    }
    clearMask(kBitFramingReg, 0x80);
    if (!(irq & 0x30)) return false;
    const uint8_t err = readReg(kErrorReg);
    if (err & 0x13) return false;    // BufferOvfl | ParityErr | ProtocolErr
    if (rx && rx_bits) {
        uint8_t fifo_n = readReg(kFIFOLevelReg);
        if (fifo_n == 0) { *rx_bits = 0; return false; }
        const uint8_t valid_bits = (uint8_t)(readReg(kControlReg) & 0x07);
        const uint8_t max_bytes = *rx_bits / 8;
        if (fifo_n > max_bytes) fifo_n = max_bytes;
        if (fifo_n == 0) { *rx_bits = 0; return false; }
        for (uint8_t i = 0; i < fifo_n; i++) rx[i] = readReg(kFIFODataReg);
        *rx_bits = (uint8_t)(valid_bits ? ((fifo_n - 1) * 8 + valid_bits) : (fifo_n * 8));
    }
    return true;
}

namespace {
// CRC_A of ISO/IEC 14443-3 (initial value 0x6363), sent low byte first.
uint16_t crc_a(const uint8_t* d, size_t n) {
    uint16_t crc = 0x6363;
    for (size_t i = 0; i < n; i++) {
        uint8_t b = d[i];
        b ^= (uint8_t)(crc & 0xFF);
        b ^= (uint8_t)(b << 4);
        crc = (uint16_t)((crc >> 8) ^ ((uint16_t)b << 8) ^ ((uint16_t)b << 3) ^ ((uint16_t)b >> 4));
    }
    return crc;
}
}  // namespace

bool Rc522Driver::requestA() {
    uint8_t req = kPiccWUPA;
    uint8_t atqa[2] = {0, 0};
    uint8_t rx_bits = 16;
    clearMask(kCollReg, 0x80);
    if (!transceive(kCmdTransceive, &req, 1, atqa, &rx_bits, 7)) return false;
    return rx_bits == 16;
}

// One cascade level: anti-collision then SELECT (so the card really reaches the ACTIVE state and a following HLTA is honoured). sak_out gets the SAK byte.
bool Rc522Driver::anticollision(uint8_t cascade_cmd, uint8_t* uid5) {
    uint8_t cmd[2] = {cascade_cmd, 0x20};
    uint8_t rx_bits = 40;
    clearMask(kCollReg, 0x80);
    if (!transceive(kCmdTransceive, cmd, 2, uid5, &rx_bits, 0)) return false;
    if (rx_bits != 40) return false;
    const uint8_t bcc = (uint8_t)(uid5[0] ^ uid5[1] ^ uid5[2] ^ uid5[3]);
    if (bcc != uid5[4]) return false;
    uint8_t sel[9] = {cascade_cmd, 0x70, uid5[0], uid5[1], uid5[2], uid5[3], uid5[4], 0, 0};
    const uint16_t crc = crc_a(sel, 7);
    sel[7] = (uint8_t)(crc & 0xFF);
    sel[8] = (uint8_t)(crc >> 8);
    uint8_t sak[3] = {0};
    uint8_t sak_bits = 24;
    if (!transceive(kCmdTransceive, sel, 9, sak, &sak_bits, 0) || sak_bits != 24) return false;
    sak_ = sak[0];
    return true;
}

void Rc522Driver::haltA() {
    uint8_t buf[4] = {kPiccHaltA, 0x00, 0, 0};
    const uint16_t crc = crc_a(buf, 2);
    buf[2] = (uint8_t)(crc & 0xFF);
    buf[3] = (uint8_t)(crc >> 8);
    uint8_t rx_bits = 0;
    (void)transceive(kCmdTransceive, buf, 4, nullptr, &rx_bits, 0);      // a card that obeys HLTA stays silent: the timeout here is the expected outcome
    writeReg(0x08 /* Status2Reg */, (uint8_t)(readReg(0x08) & ~0x08));  // StopCrypto1
}

bool Rc522Driver::pollCard(uint8_t uid[10], uint8_t* uid_len) {
    if (!started_ || !uid || !uid_len) return false;
    if (!requestA()) return false;
    uint8_t raw[5] = {0};
    if (!anticollision(kPiccSelCL1, raw)) return false;
    if (raw[0] == kPiccCascadeTag) {                 // 7-byte UID: the first level carries 0x88 + three bytes, the second the other four
        uint8_t raw2[5] = {0};
        if (!anticollision(kPiccSelCL2, raw2)) return false;
        memcpy(uid, raw + 1, 3);
        memcpy(uid + 3, raw2, 4);
        *uid_len = 7;
    } else {
        memcpy(uid, raw, 4);
        *uid_len = 4;
    }
    haltA();
    return true;
}

}  // namespace torqva_hw
