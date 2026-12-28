#include <Arduino.h>
#ifdef ARDUINO_ARCH_ESP32
/* WebServer.h must come before ArduinoIoTCloud.h: with OTA enabled, the cloud library pulls in
  ArduinoHttpClient's cut-down http_parser.h, which has the same include guard as the ESP-IDF one
  that WebServer.h needs */
#include <WebServer.h>
#endif
/* import Arduino IoT Cloud library before our own headers,
  ! arduino_secrets.h defines PASSWORD, which clashes with an enum in the library */
#include <ArduinoIoTCloud.h>
#include "CloudSerial.h" // private library, on lib/CloudSerial
#include "OTA_System.h"
#include "Constants.h"
#include "thingProperties.h"
#include "strip.h"
#include "stripController.h"
#include "RestAPI.h"
#include "LiveStream.h"

#include "commands/commands.h"

LedStrip strip(RED_PIN, GREEN_PIN, BLUE_PIN, WHITE_PIN);
stripController::Status ledStatus = stripController::Status::UNKNOWN;

bool connectedToCloud = false;
bool syncedToCloud = false;

wl_status_t lastWifiStatus = WL_DISCONNECTED;

/* START FUNCTION DEFINITIONS */

void onCloudSync();
void onCloudConnect();
void onCloudDisconnect();
void cloudSetup();

void updateCloud();
void handleWiFiStatus();
void syncStripToCloud();
void printColorChange();
void printModeChange();
// onVariableChange() functions are defined in thingProperties.h

/* END FUNCTION DEFINITIONS */


void setup() {
  Serial.begin(115200);

  strip.instantFillColor(SimpleColor(0, 0, 0, 0));
  // Setup Cloud
  cloudSetup();
  setupCommands(&cloudCLI, &strip);
}

void onCloudSync() {
  Serial.println("Synced with IoT Cloud");
  //! TEMPORARY FIX, AS THE onModeChange() is not called automatically
  onModeChange();
  syncedToCloud = true;
  ledStatus = stripController::Status::SYNCED;
}

void onCloudConnect() {
  if (connectedToCloud) return; // do not run this function if we are already connected

  Serial.println("Connected to IoT Cloud");
  connectedToCloud = true;
  ledStatus = stripController::Status::CONNECTED;
  setupAPI(strip);
  setupOTA();
  setupLiveStream();
}

void onCloudDisconnect() {
  if (!connectedToCloud) return; // do not run this function if we are already disconnected

  Serial.println("Disconnected from IoT Cloud");
  ledStatus = stripController::Status::DISCONNECTED;
  syncedToCloud = false;
}

void cloudSetup() {
  // Defined in thingProperties.h
  initProperties();
  cloudCLI.begin(&cloudSerial);
#ifndef DHCP_ENABLED
  configureWiFi();
#endif

  // Connect to Arduino IoT Cloud
  ArduinoCloud.begin(ArduinoIoTPreferredConnection);
  ArduinoCloud.addCallback(ArduinoIoTCloudEvent::CONNECT, onCloudConnect);
  ArduinoCloud.addCallback(ArduinoIoTCloudEvent::SYNC, onCloudSync);
  ArduinoCloud.addCallback(ArduinoIoTCloudEvent::DISCONNECT, onCloudDisconnect);
  /*
     The following function allows you to obtain more information
     related to the state of network and IoT Cloud connection and errors
     the higher number the more granular information you’ll get.
     The default is 0 (only errors).
     Maximum is 4
  */
  setDebugMessageLevel(3);
  ArduinoCloud.printDebugInfo();
}

void loop() {
  // First updateLEDStatus, as it will change the color of the strip or the mode
  updateCloud();
  // Separately check wifi status just in case something has gone wrong with arduino cloud
  // and we want to be able to OTA
  handleWiFiStatus();
  stripController::updateLEDStatus(&strip, ledStatus);
  if (connectedToCloud) handleLiveStream(strip);
  strip.update();
  if (syncedToCloud) { // only print the queue if we are connected to the cloud, else we will lose the print queue.
    cloudCLI.handlePrintQueue(); // will print the queue if there is something to print, else will do nothing
    syncStripToCloud();
  }
  // handle OTA updates, only if we are connected to the wifi and the led is not changing due to it taking to much of the loopTime
  if (connectedToCloud) handleOTA();
}

void updateCloud() {
  static long retry_count = 0;
  if (syncedToCloud || !WiFi.isConnected()) {
    ArduinoCloud.update();
    return;
  }

  // retry a couple times and for at least 20 seconds before waiting
  static long retry_start_time = 0;
  if (retry_count++ < 5 || (millis() - retry_start_time < 10 * 1000)) {
    Serial.println("Trying to retry connection to Cloud...");
    ArduinoCloud.update();
    return;
  }

  // If the cloud isn't responding back while connected to the internet,
  // Wait 2 minutes before syncing to cloud. This is needed cause ArduinoCloud.update() blocks a lot when internet doesn't work
  // Expected solution is to use the local dashboard to control the app when the internet is down
  static long lastCloudCheck = -2 * 60 * 1000; // static makes it not change value between func calls, and set to high negative value to make it run immediately on the first loop
  if (millis() - lastCloudCheck > 2 * 60 * 1000) {
    // Set status to no internet, and ArduinoCloud.update() will change it if we connect till the next stripController::updateLEDStatus() call
    ledStatus = stripController::Status::CONNECTED_NO_INTERNET;

    Serial.println("Waiting For Internet Connection...");
    ArduinoCloud.update();
    retry_count = 0;
    retry_start_time = millis();
    lastCloudCheck = millis();
  }
}

void handleWiFiStatus() {
  auto status = WiFi.status();
  if (status != lastWifiStatus) {
    lastWifiStatus = WiFi.status();
    if (status == WL_CONNECTED) {
      onCloudConnect();
    }
    if (status == WL_DISCONNECTED) {
      onCloudDisconnect();
    }
    stripController::updateLEDStatus(&strip, ledStatus);
  }
}

void syncStripToCloud() {
  // live colors change many times a second and are temporary, don't send them to the cloud
  if (strip.isLive()) return;

  u_int8_t red, green, blue;
  strip.getRGB(red, green, blue);
  float hue, sat, bri;
  ColorUtils::getHSVfromRGB(red, green, blue, hue, sat, bri);
  // Sync mode
  mode = strip.getCurrentMode();

  if (bri == 0) {
    color.setSwitch(false);
    return;
  } 

  // Sync color
  color.setSwitch(true);
  color.setHue(stripColor.getHue());
  color.setSaturation(sat);
  color.setBrightness(bri);
}

void printColorChange() {
  Serial.println("Color Changed");
  Serial.print("Brightness: ");
  Serial.println(color.getBrightness());
  Serial.print("Saturation: ");
  Serial.println(color.getSaturation());
  Serial.print("Switch: ");
  Serial.println(color.getSwitch());
}

void printModeChange() {
  Serial.print("Mode Changed: ");
  Serial.print(mode);
  Serial.print(" -> ");
  
  switch (static_cast<Modes>(mode)) {
    case Modes::Normal:
      Serial.println("Normal");
      break;
    case Modes::Breathe:
      Serial.println("Breathe");
      break;
    case Modes::Rainbow:
      Serial.println("Rainbow");
      break;
    case Modes::Blink:
      Serial.println("Blink");
      break;
    case Modes::RandomColorSwitch:
      Serial.println("RandomColorSwitch");
      break;
    case Modes::Off:
      Serial.println("Off");
      break;
  }
}

/*
  Since Color is READ_WRITE variable, onColorChange() is
  executed every time a new value is received from IoT Cloud.
*/
void onColorChange() {
  printColorChange();
  if (!color.getSwitch()) {
    strip.changeModeTo(Modes::Off);
    return;
  }
  if (strip.getCurrentMode() == Modes::Off) {
    strip.changeModeTo(Modes::Normal);
  } 
  strip.fillColor(SimpleColor(color.getHue(), color.getSaturation(), color.getBrightness()));
}

/*
  Since Mode is READ_WRITE variable, onModeChange() is
  executed every time a new value is received from IoT Cloud.
*/
void onModeChange()  {
  printModeChange();
  // do not call onColorChange when mode is normal, as it will be called by the strip.changeModeTo() function
  strip.changeModeTo(static_cast<Modes>(mode));
}


/*
  Since NightMode is READ_WRITE variable, onNightModeChange() is
  executed every time a new value is received from IoT Cloud.
*/
void onNightModeChange()  {
  const String nightModeStatus = nightMode.isActive() ? "Active" : "Inactive";
  Serial.print("Night Mode is ");
  Serial.println(nightModeStatus);
  cloudCLI.debugPrint("Night Mode updated to: " + nightModeStatus);
  strip.setNightMode(nightMode.isActive());
}

void onCloudSerialChange() {
  Serial.print("New Cloud Serial Command: ");
  Serial.println(cloudSerial);

  cloudCLI.checkForCommands();
}
