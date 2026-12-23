// The pad as the looper's buttons and lights, over Bluetooth LE. All the looper's state
// lives on the Pi: this sends presses and draws the last message it was sent.
#include <ArduinoBLE.h>
#include <SMCPad.h>
#include "pad_state.h"

using namespace padlooper;

BLEService looperService("7a0c0001-5b1e-4c7a-9d0e-6c6f6f706572");
BLECharacteristic eventChar("7a0c0002-5b1e-4c7a-9d0e-6c6f6f706572", BLERead | BLENotify, 3, true);
BLECharacteristic stateChar("7a0c0003-5b1e-4c7a-9d0e-6c6f6f706572", BLEWrite | BLEWriteWithoutResponse,
                            MESSAGE_BYTES, true);

enum EventType { PRESS = 1, BUTTON = 2, KNOB = 3 };

View view;
uint32_t stateAt = 0, beatAt = 0, beatMs = 500, drawnAt = 0;
bool heard = false;
uint32_t flashUntil[PADS] = {0};

void sendEvent(uint8_t type, int index, int value) {
  if (!BLE.connected()) return;  // a press while disconnected is dropped, never queued
  uint8_t message[3] = {type, (uint8_t)index, (uint8_t)value};
  eventChar.writeValue(message, 3);
}

void onPad(int pad, int velocity) {
  flashUntil[pad] = millis() + 60;  // instant feedback, before the Pi answers
  sendEvent(PRESS, pad, velocity);
}
void onButtonDown(int button) { sendEvent(BUTTON, button, 1); }
void onButtonUp(int button) { sendEvent(BUTTON, button, 0); }
void onKnob(int knob, int delta) { sendEvent(KNOB, knob, constrain(delta, -127, 127)); }

void onState(BLEDevice central, BLECharacteristic c) {
  View next;
  if (!decode(c.value(), c.valueLength(), next)) return;
  uint32_t now = millis();
  if (heard && next.beat != view.beat) {
    uint32_t gap = now - beatAt;
    if (gap > 200 && gap < 1600) beatMs = gap;
  }
  if (!heard || next.beat != view.beat) beatAt = now;
  view = next;
  stateAt = now;
  heard = true;
}

void draw() {
  uint32_t now = millis();
  bool waiting = !heard || now - stateAt > 2000;
  bool lateHalf = now - beatAt > beatMs / 2;
  for (int pad = 0; pad < PADS; pad++) {
    uint32_t rgb = waiting ? 0 : look(view.colour[pad], view.state[pad], lateHalf);
    if (waiting && pad == 0) rgb = (now / 800) % 2 ? 0x101010 : 0x040404;
    if ((int32_t)(flashUntil[pad] - now) > 0) rgb = 0x606060;
    SMCPad.padColor(pad, rgb);
  }
  SMCPad.show();
  SMCPad.buttonLed(SMCPad.BLUETOOTH, BLE.connected());
}

void setup() {
  if (!BLE.begin()) {
    while (1) delay(1000);
  }
  BLE.setLocalName("SMC-PAD");
  BLE.setDeviceName("SMC-PAD");
  BLE.setAdvertisedService(looperService);
  looperService.addCharacteristic(eventChar);
  looperService.addCharacteristic(stateChar);
  BLE.addService(looperService);
  stateChar.setEventHandler(BLEWritten, onState);
  BLE.setConnectionInterval(6, 12);  // 7.5-15 ms
  BLE.advertise();

  SMCPad.onPadPress(onPad);
  SMCPad.onButtonPress(onButtonDown);
  SMCPad.onButtonRelease(onButtonUp);
  SMCPad.onKnob(onKnob);
}

void loop() {
  BLE.poll();
  SMCPad.update();
  if (millis() - drawnAt >= 15) {
    drawnAt = millis();
    draw();
  }
}
