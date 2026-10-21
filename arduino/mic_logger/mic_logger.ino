// ESP32 #1: 4x MAX4466 mic logger, streams binary blocks over USB serial
// Board: "ESP32 Dev Module"
//
// One mic per arm, same spot on each arm:
// Mic 1 (arm 1) -> GPIO36 (VP)
// Mic 2 (arm 2) -> GPIO39 (VN)
// Mic 3 (arm 3) -> GPIO34
// Mic 4 (arm 4) -> GPIO35
//
// Packet format (little-endian), one packet per block:
//   uint8  magic[2]       0xA5 0x5A
//   uint8  boardId
//   uint8  numCh
//   uint16 samplesPerBlock
//   uint32 seq            block counter
//   uint32 tStartUs       micros() at first sample of the block
//   uint16 data[samplesPerBlock * numCh]   interleaved: s0c0 s0c1 s0c2 s0c3 s1c0 ...

#include <Arduino.h>

// ---------------- Settings ----------------
constexpr uint8_t  BOARD_ID          = 1;
constexpr uint8_t  PINS[]            = {36, 39, 34, 35};
constexpr uint32_t SAMPLE_RATE_HZ    = 5000;   // per channel; 4 analogReads take ~165 us, so 8000 can't keep up
constexpr uint16_t SAMPLES_PER_BLOCK = 64;
constexpr uint32_t BAUD              = 921600;
constexpr int      NUM_BLOCKS        = 8;       // buffer pool size

// 1 = print slow averaged text for the Arduino Serial Plotter (quick wiring check)
// 0 = binary stream for the Python script
#define DEBUG_PLOTTER 0
// ------------------------------------------

constexpr uint8_t  NUM_CH    = sizeof(PINS) / sizeof(PINS[0]);
constexpr uint32_t PERIOD_US = 1000000UL / SAMPLE_RATE_HZ;

struct __attribute__((packed)) Block {
  uint8_t  magic[2];
  uint8_t  boardId;
  uint8_t  numCh;
  uint16_t samplesPerBlock;
  uint32_t seq;
  uint32_t tStartUs;
  uint16_t data[SAMPLES_PER_BLOCK * NUM_CH];
};

static Block blocks[NUM_BLOCKS];
static QueueHandle_t freeQ;
static QueueHandle_t fullQ;
static uint32_t seqCounter = 0;

// Runs on core 0: sends finished blocks so sampling on core 1 is not interrupted
void senderTask(void *) {
  uint8_t idx;
  for (;;) {
    if (xQueueReceive(fullQ, &idx, portMAX_DELAY) == pdTRUE) {
      Serial.write(reinterpret_cast<uint8_t *>(&blocks[idx]), sizeof(Block));
      xQueueSend(freeQ, &idx, portMAX_DELAY);
    }
  }
}

void setup() {
  Serial.setTxBufferSize(4096);
  Serial.begin(BAUD);
  analogReadResolution(12);  // 0-4095, default attenuation covers about 0-3.1 V

  for (uint8_t i = 0; i < NUM_CH; i++) pinMode(PINS[i], INPUT);

#if !DEBUG_PLOTTER
  freeQ = xQueueCreate(NUM_BLOCKS, sizeof(uint8_t));
  fullQ = xQueueCreate(NUM_BLOCKS, sizeof(uint8_t));
  for (uint8_t i = 0; i < NUM_BLOCKS; i++) {
    blocks[i].magic[0] = 0xA5;
    blocks[i].magic[1] = 0x5A;
    blocks[i].boardId = BOARD_ID;
    blocks[i].numCh = NUM_CH;
    blocks[i].samplesPerBlock = SAMPLES_PER_BLOCK;
    xQueueSend(freeQ, &i, 0);
  }
  xTaskCreatePinnedToCore(senderTask, "sender", 4096, nullptr, 5, nullptr, 0);
#endif
}

#if DEBUG_PLOTTER
// Prints the peak-to-peak level of each mic about 20 times per second
void loop() {
  uint16_t lo[NUM_CH], hi[NUM_CH];
  for (uint8_t c = 0; c < NUM_CH; c++) { lo[c] = 4095; hi[c] = 0; }
  uint32_t start = millis();
  while (millis() - start < 50) {
    for (uint8_t c = 0; c < NUM_CH; c++) {
      uint16_t v = analogRead(PINS[c]);
      if (v < lo[c]) lo[c] = v;
      if (v > hi[c]) hi[c] = v;
    }
  }
  for (uint8_t c = 0; c < NUM_CH; c++) {
    Serial.print("mic"); Serial.print(c + 1); Serial.print(':');
    Serial.print(hi[c] - lo[c]);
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
  if (next < now) next = now;  // resync if we fell behind (shows up as a timestamp gap)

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
