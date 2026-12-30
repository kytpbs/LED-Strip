#include "SmoothPin.h"

constexpr int MAX_VALUE = 255;
constexpr float GAMMA = 2.2;
// The gamma curve squeezes the dark half into very small duties, 8 bits is not enough to fade through them smoothly
constexpr uint8_t PWM_BITS = 12;
constexpr int MAX_DUTY = (1 << PWM_BITS) - 1;

/**
 * Eyes are much more sensitive to changes in dim light than in bright light, so a linear duty looks wrong.
 * This makes equal steps in value look like equal steps in brightness.
 */
static int toDuty(int value, bool activeLow) {
    value = constrain(value, 0, MAX_VALUE);
    const int level = activeLow ? MAX_VALUE - value : value;
    int duty = lrintf(powf(level / static_cast<float>(MAX_VALUE), GAMMA) * MAX_DUTY);
    if (level > 0 && duty == 0) {
        duty = 1; // only 0 should be fully off
    }
    return activeLow ? MAX_DUTY - duty : duty;
}

SmoothPin::SmoothPin(uint8_t pin, bool activeLow) {
    this->pin = pin;
    this->activeLow = activeLow;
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
    analogWrite(this->pin, toDuty(this->currentValue, this->activeLow));
}
