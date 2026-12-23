// The state message and what each pad should look like. No hardware calls, so the
// Mac tests compile this file too. Must match ../../protocol.py.
#pragma once
#include <stdint.h>

namespace padlooper {

const int PADS = 16;
const int MESSAGE_BYTES = PADS + 1;
const uint8_t VERSION = 1;

enum State { EMPTY, OFF, QUEUED_ON, PLAYING, QUEUED_OFF };

// Same order as protocol.COLOURS.
const uint32_t PALETTE[16] = {0x000000, 0xFF0000, 0xFFB000, 0x00FF00, 0x0040FF,
                              0x9000FF, 0x00FFFF, 0xFF5000, 0xFF0060, 0xFFFFFF};

struct View {
  uint8_t beat = 0;
  uint8_t colour[PADS] = {0};
  uint8_t state[PADS] = {0};
};

inline bool decode(const uint8_t *data, int length, View &view) {
  if (length != MESSAGE_BYTES || data[0] >> 4 != VERSION) return false;
  view.beat = data[0] & 0x0F;
  for (int i = 0; i < PADS; i++) {
    view.colour[i] = data[i + 1] >> 3 & 0x0F;
    view.state[i] = data[i + 1] & 0x07;
  }
  return true;
}

inline uint32_t scale(uint32_t rgb, int sixteenths) {
  uint32_t r = (rgb >> 16 & 0xFF) * sixteenths / 16, g = (rgb >> 8 & 0xFF) * sixteenths / 16;
  return r << 16 | g << 8 | (rgb & 0xFF) * sixteenths / 16;
}

// Full value washes out to white, so "bright" is half. lateHalf: second half of the beat.
inline uint32_t look(uint8_t colour, uint8_t state, bool lateHalf) {
  const int DIM = 1, BRIGHT = 8;
  uint32_t rgb = PALETTE[colour & 0x0F];
  switch (state) {
    case OFF:        return scale(rgb, DIM);
    case QUEUED_ON:  return scale(rgb, lateHalf ? BRIGHT : DIM);
    case PLAYING:    return scale(rgb, BRIGHT);
    case QUEUED_OFF: return scale(rgb, lateHalf ? DIM : BRIGHT);
    default:         return 0;
  }
}

}  // namespace padlooper
