#pragma once
#include <list>
#include <Preferences.h>

#include <Color.h>
#include "LEDCommand.h"
#include "SmoothPin.h"

enum Modes {
    Off = -1,
    Normal,
    Breathe,
    Rainbow,
    Blink,
    RandomColorSwitch,
};


class LedStrip {
    private:
        Preferences preferences;

        Modes currentMode = Modes::Off;
        Modes lastMode = Modes::Off; // used for night mode
        bool nightModeActive = false;
        bool isON = true; // used by blink and breathe
        unsigned long lastBlinkTime = 0; // only used by blink
        uint16_t rainbowHue = 0; // can't do uint8_t because it will overflow
        uint8_t blinkMillis = 250; // used by blink and random color switch
        SimpleColor currentColor;

        bool live = false; // true while something on the network is streaming colors to us
        unsigned long lastLiveTime = 0;
        unsigned long liveTimeoutMillis = 0;

        GammaSmoothPin redPin;
        GammaSmoothPin greenPin;
        GammaSmoothPin bluePin;
        SmoothPin whitePin; // no gamma correction, it makes the white look too dim

        std::list<LEDCommand> callList;

        void smoothChangeTo(SimpleColor color, unsigned long delayTime);
        void smoothChangeTo(SimpleColor color);

        void instantChangeTo(SimpleColor color);

        void switchToRainbow();
        void switchToBlink();
        void switchToBreathe();
        void switchToRandomColorSwitch();

        void addToCallList(const LEDCommand& command);
        void changeCallListTo(const LEDCommand& command);
    public:
        LedStrip() = default;
        LedStrip(uint8_t redPin, uint8_t greenPin, uint8_t bluePin, uint8_t whitePin);
        /**
         * @brief Update led strip, must be called in loop repeatedly.
         * @warning Nothing will work if this function is not called in loop
        */
        void update();

        /**
         * @brief Set night mode, this will turn off the led strip until night mode is turned off.
         * @param active true if night mode is active, false otherwise
        */
        void setNightMode(bool active);

        /**
         * @brief Change color of led strip
         * @param color color to change to
        */
        void fillColor(SimpleColor color);

        /**
         * @brief Instantly change color of led strip
         * @param color color to change to
         * @warning This will not be smooth, use fillColor for smooth color change
        */
        void instantFillColor(SimpleColor color);

        /**
         * @brief Instantly show a color on top of the current mode, without changing the saved color or mode.
         * Goes back to the current mode when no new live color arrives in time. Ignored while the mode is Off.
         * @param color color to show
         * @param timeoutMillis how long to wait for the next live color
        */
        void showLiveColor(SimpleColor color, unsigned long timeoutMillis);

        bool isLive() const { return live; }

        /**
         * @brief Change mode of led strip
         * @param mode mode to change to
        */
        void changeModeTo(Modes mode);

        void setBlinkMillis(uint8_t millis) {
            blinkMillis = millis;
        }

        Modes getCurrentMode() {
            return currentMode;
        };

        SimpleColor getCurrentColor();
        SimpleColor getTargetColor() const { return currentColor; };
        bool isChanging();
        bool isNightMode();
        void getRGB(uint8_t &r, uint8_t &g, uint8_t &b);
};
