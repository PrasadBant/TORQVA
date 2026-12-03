// Dependency-free MFRC522 SPI driver for ESP32-S3 (uses standard Arduino SPI.h only).
#pragma once
#include <stdint.h>
#include <stddef.h>

namespace torqva_hw {

class Rc522Driver {
public:
    void begin(int sck, int miso, int mosi, int ss, int rst);
    void reinit();
    uint8_t readVersion();
    bool probe();
    // Poll non-blockingly for an ISO14443A card; returns true with uid[0..uid_len-1] if read.
    bool pollCard(uint8_t uid[10], uint8_t* uid_len);

private:
    uint8_t readReg(uint8_t reg);
    void writeReg(uint8_t reg, uint8_t val);
    void setMask(uint8_t reg, uint8_t mask);
    void clearMask(uint8_t reg, uint8_t mask);
    bool transceive(uint8_t cmd, const uint8_t* tx, uint8_t tx_len, uint8_t* rx, uint8_t* rx_bits, uint8_t tx_last_bits = 0);
    bool requestA();
    bool anticollision(uint8_t cascade_cmd, uint8_t* uid5);
    void haltA();

    int sck_ = -1, miso_ = -1, mosi_ = -1, ss_ = -1, rst_ = -1;
    bool started_ = false;
    uint8_t sak_ = 0;
};

}  // namespace torqva_hw
