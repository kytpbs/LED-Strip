#include "LiveStream.h"

#include <WiFi.h> // also has WiFiUDP. Including WiFiUdp.h directly makes PlatformIO pick the WiFi101 library instead

#include "CloudSerial.h"

constexpr uint8_t PROTOCOL_DRGB = 2;
constexpr uint8_t PROTOCOL_DRGBW = 3;
constexpr int MAX_PACKETS_PER_LOOP = 16; // so a flood of packets can't block the loop

WiFiUDP liveUdp;

void setupLiveStream() {
    // With modem sleep on, packets wait in the router until the ESP wakes up, which makes the lights stutter
    WiFi.setSleep(false);

    if (!liveUdp.begin(LIVE_STREAM_PORT)) {
        cloudCLI.print("Failed to start the live stream listener");
        return;
    }
    cloudCLI.debugPrint("Live stream listening on UDP port " + String(LIVE_STREAM_PORT));
}

void handleLiveStream(LedStrip& strip) {
    bool received = false;
    uint8_t red, green, blue, white, timeoutSeconds;

    // If packets piled up while the loop was busy, only the newest one matters
    for (int i = 0; i < MAX_PACKETS_PER_LOOP && liveUdp.parsePacket() > 0; i++) {
        uint8_t packet[6];
        const int length = liveUdp.read(packet, sizeof(packet));
        // parsePacket() won't move on to the next packet until this one is fully read
        while (liveUdp.available()) {
            uint8_t unused[64];
            liveUdp.read(unused, sizeof(unused));
        }

        const bool isRGB = length >= 5 && packet[0] == PROTOCOL_DRGB;
        const bool isRGBW = length >= 6 && packet[0] == PROTOCOL_DRGBW;
        if (!isRGB && !isRGBW) {
            continue;
        }

        timeoutSeconds = packet[1];
        red = packet[2];
        green = packet[3];
        blue = packet[4];
        white = isRGBW ? packet[5] : 0;
        received = true;
    }

    if (received) {
        strip.showLiveColor(SimpleColor(red, green, blue, white), timeoutSeconds * 1000UL);
    }
}
