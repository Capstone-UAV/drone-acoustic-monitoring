// Single ADXL335 pin test
// Board: "ESP32 Dev Module". Open Tools > Serial Plotter (or Serial Monitor) at 115200 baud.
//
// Wiring: VCC to 3V3, GND to GND, X/Y/Z to the pins below, ST unconnected.

// ===== Put the GPIO numbers for the accelerometer you are testing here =====
const int PIN_X = 36;   // VP = 36, VN = 39
const int PIN_Y = 39;
const int PIN_Z = 34;
// ===========================================================================

void setup() {
  Serial.begin(115200);
  analogReadResolution(12);  // 0-4095
  pinMode(PIN_X, INPUT);
  pinMode(PIN_Y, INPUT);
  pinMode(PIN_Z, INPUT);
}

void loop() {
  // Average 32 readings per axis to smooth out noise
  long sx = 0, sy = 0, sz = 0;
  for (int i = 0; i < 32; i++) {
    sx += analogRead(PIN_X);
    sy += analogRead(PIN_Y);
    sz += analogRead(PIN_Z);
  }
  Serial.print("x:"); Serial.print(sx / 32);
  Serial.print(",y:"); Serial.print(sy / 32);
  Serial.print(",z:"); Serial.println(sz / 32);
  delay(50);
}
