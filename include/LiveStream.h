#pragma once
#include "strip.h"

/**
 * Lets another device on the network drive the strip in real time over UDP, for example tools/music_sync.py
 *
 * Uses the DRGB and DRGBW packets of WLED's realtime protocol. The strip is a single color, so only the first LED is used:
 *   byte 0: protocol, 2 = DRGB, 3 = DRGBW
 *   byte 1: seconds to wait after this packet before going back to the normal mode, 0 = go back right away
 *   byte 2+: red, green, blue (and white for DRGBW), 0-255
 */
constexpr uint16_t LIVE_STREAM_PORT = 21324;

/**
 * @brief Start listening for live colors, call this once after WiFi is connected
 */
void setupLiveStream();

/**
 * @brief Show the newest received color, if there is any. This should be called in loop, before strip.update()
 */
void handleLiveStream(LedStrip& strip);
