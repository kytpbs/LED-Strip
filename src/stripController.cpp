#include "stripController.h"

stripController::Status lastStatus = stripController::SYNCED;

void stripController::updateLEDStatus(LedStrip* strip, Status status) {
    if (lastStatus == status) {
        return;
    }

    if (strip->isNightMode()) {
        // early return as it is in night mode
        // and we don't want to disturb the user.
        return;
    }

    switch (status) {
        case SYNCED:
            // early return as the strip is already set to the connected color
            return;
            break;
        case CONNECTED:
            strip->fillColor(SimpleColor(0, 255, 0, 0));
            break; 
        case UNKNOWN:
            // blink cyan when unknown
            strip->fillColor(SimpleColor(0, 100, 255, 0));
            break;
        case DISCONNECTED:
            // blink red when disconnected
            strip->fillColor(SimpleColor(255, 0, 0, 0));
            break;
        case OTA:
            // blink yellow when in OTA mode
            strip->fillColor(SimpleColor(255, 255, 0, 0));
            break;
        case ERROR:
            // blink orange when in error
            strip->fillColor(SimpleColor(255, 165, 0, 0));
            break;
        case CONNECTED_NO_INTERNET:
            // Fill red color when no internet connection is detected. because
            // We expect it to take a while to reconnect and red won't hurt eyes
            // the expected behavior is local-only control until the internet is back,
            // so it won't be blinking and won't be too annoying
            strip->fillColor(SimpleColor(255, 0, 0, 0));
            strip->changeModeTo(Modes::Normal);
            lastStatus = status;
            return;
    }
    strip->changeModeTo(Modes::Blink);
    lastStatus = status;
}
