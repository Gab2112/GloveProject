const int numSensors = 5;
const int sensorPins[numSensors] = {A1, A2, A3, A4, A6};

const unsigned long SAMPLE_PERIOD_US = 10000UL; // 100 Hz
unsigned long nextSampleUs = 0;

void setup() {
  Serial.begin(115200);
  delay(1500);
  analogReadResolution(12);
  nextSampleUs = micros();
}

void loop() {
  if ((long)(micros() - nextSampleUs) < 0) {
    return;
  }
  nextSampleUs += SAMPLE_PERIOD_US;

  for (int i = 0; i < numSensors; i++) {
    int sensorValue = analogRead(sensorPins[i]);
    float voltage = sensorValue * (3.3 / 4095.0); // Riferimento corretto a 3.3V

    Serial.print("S");
    Serial.print(i + 1);
    Serial.print(":");
    Serial.print(voltage, 2);
    if (i < numSensors - 1) {
      Serial.print(",");
    }
  }
  Serial.println();
}