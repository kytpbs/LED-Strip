#include "SmoothPin.h"

constexpr float GAMMA = 2.2;

SmoothPin::SmoothPin(uint8_t pin) {
    this->pin = pin;
    pinMode(pin, OUTPUT);
#ifdef ARDUINO_ARCH_ESP32
    analogWriteResolution(pin, PWM_BITS);
#else
    analogWriteResolution(PWM_BITS);
#endif
    this->currentValue = 0;
    this->targetValue = 0;
    this->lastChangeTime = 0;
    this->delayBetweenTime = 0;
}

void SmoothPin::instantWrite(int value) {
    this->currentValue = value;
    this->targetValue = value;
    this->writeToPin();
}

void SmoothPin::write(int value, unsigned int totalDelayMillis) {
    this->targetValue = value;
    this->lastChangeTime = 0;
    unsigned const int diff = abs(value - this->currentValue);
    if (diff == 0) {
        return;
    }
    this->delayBetweenTime = totalDelayMillis / diff;
}

void SmoothPin::write(int value) {
    this->write(value, 0);
}

void SmoothPin::update() {
    if (this->currentValue == this->targetValue) {
        return;
    }

    unsigned const long currentTime = millis();
    if (currentTime - this->lastChangeTime > this->delayBetweenTime) {
        if (this->currentValue < this->targetValue) {
            this->currentValue++;
        } else {
            this->currentValue--;
        }
        this->writeToPin();
        this->lastChangeTime = currentTime;
    }
}

void SmoothPin::writeToPin() {
    analogWrite(this->pin, this->toDuty(this->currentValue));
}

int SmoothPin::toDuty(int value) const {
    value = constrain(value, 0, MAX_VALUE);
    return lrintf(value / static_cast<float>(MAX_VALUE) * MAX_DUTY);
}

GammaSmoothPin::GammaSmoothPin(uint8_t pin, bool activeLow) : SmoothPin(pin), activeLow(activeLow) {}

int GammaSmoothPin::toDuty(int value) const {
    value = constrain(value, 0, MAX_VALUE);
    const int level = this->activeLow ? MAX_VALUE - value : value;
    int duty = lrintf(powf(level / static_cast<float>(MAX_VALUE), GAMMA) * MAX_DUTY);
    if (level > 0 && duty == 0) {
        duty = 1; // only 0 should be fully off
    }
    return this->activeLow ? MAX_DUTY - duty : duty;
}
