#pragma once

#include <Arduino.h>

class SmoothPin {
    private:
        uint8_t pin = -1; // this is so, if for some reason the pin is not set, it will not write to random pins
        int currentValue = 0;
        int targetValue = 0;
        unsigned long lastChangeTime = 0;
        unsigned long delayBetweenTime = 0;

        void writeToPin();
    protected:
        /**
         * @brief Converts a value (0-255) to the PWM duty that gets written to the pin (0-MAX_DUTY)
         *
         * Linear by default, override it to use a different brightness curve.
        */
        virtual int toDuty(int value) const;
    public:
        // More than 8 bits, so that curves which squeeze the dark half into small duties can still fade smoothly
        static constexpr uint8_t PWM_BITS = 12;
        static constexpr int MAX_VALUE = 255;
        static constexpr int MAX_DUTY = (1 << PWM_BITS) - 1;

        SmoothPin() = default;
        /**
         * @param pin pin to control
        */
        explicit SmoothPin(uint8_t pin);
        /**
         * @brief Write value to pin.
         * gradually changes to value every time update() is called without delay.
         * 
         * @note use SmoothPin::instantWrite() if you want to change value instantly
         * 
         * @param value value to write
        */
        void write(int value);
        /**
         * @brief Write value to pin instantly instead of changing gradually
         * 
         * @param value value to write
        */
        void instantWrite(int value);
        /**
         * @brief Write value to pin with delay
         * @param value value to write
        */
        void write(int value, unsigned int totalDelayMillis);
        /**
         * @brief Update pin value
         * 
         * @note this function should be called in loop() to update pin value
         * @warning IF YOU DON'T CALL THIS FUNCTION, PIN VALUE WILL NOT CHANGE
         */
        void update();
        /**
         * @brief Get current value of pin
         * 
         * @return current value of pin
         * 
         * @note this value is updated with every call to update()
         * so it can be used to sync with other variables.
        */
        int getCurrentValue() const { return this->currentValue; }
        int getTargetValue() const { return this->targetValue; }
        bool isChanging() const { return this->currentValue != this->targetValue; };
};

/**
 * @brief SmoothPin with gamma correction, for LEDs.
 *
 * Eyes are much more sensitive to changes in dim light than in bright light, so a linear duty looks wrong.
 * This makes equal steps in value look like equal steps in brightness, at the cost of dimmer mid values.
 */
class GammaSmoothPin : public SmoothPin {
    private:
        bool activeLow = false;
    protected:
        int toDuty(int value) const override;
    public:
        GammaSmoothPin() = default;
        /**
         * @param pin pin to control
         * @param activeLow true if the light is fully on at 0 and off at 255.
         * Values are not flipped, this only tells the gamma correction which end is dark.
        */
        explicit GammaSmoothPin(uint8_t pin, bool activeLow = false);
};
