// ESP32 #2: 4x ADXL335 accelerometer logger, streams binary blocks over USB serial
// Board: "ESP32 Dev Module"
//
// Same packet format as mic_logger.ino, but BOARD_ID = 2 and 12 channels in this order:
//   accel1 x,y,z  accel2 x,y,z  accel3 x,y,z  accel4 x,y,z

#include <Arduino.h>

// ======================= PIN ASSIGNMENTS (edit these) =======================
// Use GPIO numbers. VP = 36, VN = 39, D34 = 34, IO25 = 25, and so on.
// Allowed pins: 2, 4, 13, 14, 15, 25, 26, 27, 32, 33, 34, 35, 36, 39
// Each pin used once. The sketch will not compile if a pin is wrong or repeated.
// 2 and 15 are boot pins: if an upload fails, unplug those two wires during
// upload, then plug them back in.
//
//                            X    Y    Z
constexpr uint8_t ACCEL1[] = {14,  13,   4};
constexpr uint8_t ACCEL2[] = {35,  32,  33};
constexpr uint8_t ACCEL3[] = {36,  39,  34};
constexpr uint8_t ACCEL4[] = {25,  26,  27};
// ============================================================================

// ---------------- Settings ----------------
constexpr uint8_t  BOARD_ID          = 2;
constexpr uint32_t SAMPLE_RATE_HZ    = 2000;   // per channel, must match the Python script
constexpr uint16_t SAMPLES_PER_BLOCK = 64;
constexpr uint32_t BAUD              = 921600;
constexpr int      NUM_BLOCKS        = 8;      // buffer pool size

// 1 = print slow averaged text for the Arduino Serial Plotter (quick wiring check)
// 0 = binary stream for the Python script
#define DEBUG_PLOTTER 0
// ------------------------------------------

constexpr uint8_t PINS[] = {
  ACCEL1[0], ACCEL1[1], ACCEL1[2],
  ACCEL2[0], ACCEL2[1], ACCEL2[2],
  ACCEL3[0], ACCEL3[1], ACCEL3[2],
  ACCEL4[0], ACCEL4[1], ACCEL4[2],
};
constexpr uint8_t  NUM_CH    = sizeof(PINS) / sizeof(PINS[0]);
constexpr uint32_t PERIOD_US = 1000000UL / SAMPLE_RATE_HZ;

// Compile-time pin checks
constexpr bool okPin(uint8_t p) {
  return p == 2 || p == 4 || p == 13 || p == 14 || p == 15 || p == 25 || p == 26 || p == 27 ||
         p == 32 || p == 33 || p == 34 || p == 35 || p == 36 || p == 39;
}
constexpr bool allOk(int i) { return i >= NUM_CH || (okPin(PINS[i]) && allOk(i + 1)); }
constexpr bool dupAfter(int i, int j) { return j < NUM_CH && (PINS[i] == PINS[j] || dupAfter(i, j + 1)); }
constexpr bool anyDup(int i) { return i < NUM_CH && (dupAfter(i, i + 1) || anyDup(i + 1)); }
static_assert(allOk(0), "A pin in the PIN ASSIGNMENTS table is not an allowed analog pin");
static_assert(!anyDup(0), "The same pin is used twice in the PIN ASSIGNMENTS table");

struct __attribute__((packed)) Block {
  uint8_t  magic[2];
  uint8_t  boardId;
  uint8_t  numCh;
  uint16_t samplesPerBlock;
  uint32_t seq;
  uint32_t tStartUs;
  uint16_t data[SAMPLES_PER_BLOCK * NUM_CH];
  uint16_t crc;  // CRC-16/CCITT-FALSE over every byte before it
};

static Block blocks[NUM_BLOCKS];
static QueueHandle_t freeQ;
static QueueHandle_t fullQ;
static uint32_t seqCounter = 0;

// Same as Python's binascii.crc_hqx(data, 0xFFFF). Lets the PC drop packets
// that lost or flipped bytes on USB instead of saving them as huge spikes.
static uint16_t crc16(const uint8_t *p, size_t n) {
  uint16_t crc = 0xFFFF;
  while (n--) {
    crc ^= (uint16_t)(*p++) << 8;
    for (uint8_t i = 0; i < 8; i++) crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}

// Runs on core 0: sends finished blocks so sampling on core 1 is not interrupted
void senderTask(void *) {
  uint8_t idx;
  for (;;) {
    if (xQueueReceive(fullQ, &idx, portMAX_DELAY) == pdTRUE) {
      blocks[idx].crc = crc16(reinterpret_cast<const uint8_t *>(&blocks[idx]), offsetof(Block, crc));
      Serial.write(reinterpret_cast<uint8_t *>(&blocks[idx]), sizeof(Block));
      xQueueSend(freeQ, &idx, portMAX_DELAY);
    }
  }
}

void setup() {
  Serial.setTxBufferSize(4096);
  Serial.begin(BAUD);
  analogReadResolution(12);  // 0-4095

  for (uint8_t i = 0; i < NUM_CH; i++) pinMode(PINS[i], INPUT);

#if !DEBUG_PLOTTER
  freeQ = xQueueCreate(NUM_BLOCKS, sizeof(uint8_t));
  fullQ = xQueueCreate(NUM_BLOCKS, sizeof(uint8_t));
  for (uint8_t i = 0; i < NUM_BLOCKS; i++) {
    blocks[i].magic[0] = 0xA5;
    blocks[i].magic[1] = 0x5B;  // 0x5A was the old format without CRC
    blocks[i].boardId = BOARD_ID;
    blocks[i].numCh = NUM_CH;
    blocks[i].samplesPerBlock = SAMPLES_PER_BLOCK;
    xQueueSend(freeQ, &i, 0);
  }
  xTaskCreatePinnedToCore(senderTask, "sender", 4096, nullptr, 5, nullptr, 0);
#endif
}

#if DEBUG_PLOTTER
// Prints the average reading of each axis about 20 times per second.
// Tilt each accelerometer and check that the matching lines move.
void loop() {
  uint32_t sum[NUM_CH] = {0};
  uint32_t n = 0;
  uint32_t start = millis();
  while (millis() - start < 50) {
    for (uint8_t c = 0; c < NUM_CH; c++) sum[c] += analogRead(PINS[c]);
    n++;
  }
  const char axes[] = {'x', 'y', 'z'};
  for (uint8_t c = 0; c < NUM_CH; c++) {
    Serial.print('a'); Serial.print(c / 3 + 1); Serial.print(axes[c % 3]); Serial.print(':');
    Serial.print(sum[c] / n);
    Serial.print(c < NUM_CH - 1 ? ',' : '\n');
  }
}
#else
// Runs on core 1: timed sampling into free blocks
void loop() {
  uint8_t idx;
  xQueueReceive(freeQ, &idx, portMAX_DELAY);
  Block &b = blocks[idx];

  static int64_t next = 0;
  int64_t now = esp_timer_get_time();
  if (next < now) next = now;  // resync if we fell behind (shows up as a time gap in Python)

  for (uint16_t s = 0; s < SAMPLES_PER_BLOCK; s++) {
    while (esp_timer_get_time() < next) { }
    if (s == 0) b.tStartUs = (uint32_t)next;
    next += PERIOD_US;
    uint16_t *row = &b.data[s * NUM_CH];
    for (uint8_t c = 0; c < NUM_CH; c++) row[c] = analogRead(PINS[c]);
  }

  b.seq = seqCounter++;
  xQueueSend(fullQ, &idx, portMAX_DELAY);
}
#endif