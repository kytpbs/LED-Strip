#pragma once

#include <Arduino.h>
#include "strip.h"

namespace stripController { 

enum Status {
    UNKNOWN,
    DISCONNECTED,
    CONNECTED,
    SYNCED,
    OTA,
    CONNECTED_NO_INTERNET,
    ERROR = -1,
};

void updateLEDStatus(LedStrip* strip, Status status);

};
