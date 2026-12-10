#define PIN_TMP36   32
#define PIN_MQ2     34
#define PIN_MQ6     35
#define PIN_FLAME   27
#define PIN_LED_GREEN 25
#define PIN_LED_RED   26

#define FLAME_ACTIVE_LOW false
#define DIVIDER_RATIO    0.6f

const unsigned long WARMUP_S   = 180;
const unsigned long BASELINE_S = 30;
const unsigned long SAMPLE_MS  = 1000;

const float TEMP_ANOMALY_C  = 8.0;
const float TEMP_RISE_30S_C = 3.0;
const float MQ2_RATIO       = 1.5;
const float MQ6_RATIO       = 1.5;
const int   RED_LED_SCORE   = 30;

unsigned long startMs = 0;
unsigned long lastSample = 0;
unsigned long lastWarmPrint = 0;

float sumTemp = 0, sumMq2 = 0, sumMq6 = 0;
int cntTemp = 0, cntMq2 = 0, cntMq6 = 0;
bool baselineDone = false;
float baseTemp = 0, baseMq2 = 0, baseMq6 = 0;

const int HIST = 31;
float tempHist[HIST];
unsigned long runCount = 0;

float readMedianMv(int pin) {
  const int N = 7;
  int v[N];
  for (int i = 0; i < N; i++) {
    v[i] = analogReadMilliVolts(pin);
    delay(3);
  }
  for (int i = 1; i < N; i++) {
    int k = v[i];
    int j = i - 1;
    while (j >= 0 && v[j] > k) {
      v[j + 1] = v[j];
      j--;
    }
    v[j + 1] = k;
  }
  return (float)v[N / 2];
}

bool readTemp(float &tempC) {
  float mv = readMedianMv(PIN_TMP36);
  tempC = mv / 10.0f;
  return (mv > 50.0f && mv < 3200.0f && tempC > 0.0f && tempC < 100.0f);
}

bool readMq(int pin, float &mvOut, float &mvRaw) {
  mvRaw = readMedianMv(pin);
  mvOut = mvRaw / DIVIDER_RATIO;
  return (mvRaw > 20.0f);
}

bool readFlame() {
  int v = digitalRead(PIN_FLAME);
  return FLAME_ACTIVE_LOW ? (v == LOW) : (v == HIGH);
}

const char* levelName(int score) {
  if (score >= 60) return "ALERT";
  if (score >= 30) return "VIGILANCE";
  return "NORMAL";
}

void setup() {
  Serial.begin(115200);
  delay(500);
  analogSetAttenuation(ADC_11db);
  pinMode(PIN_FLAME, INPUT);
  pinMode(PIN_LED_GREEN, OUTPUT);
  pinMode(PIN_LED_RED, OUTPUT);
  digitalWrite(PIN_LED_GREEN, HIGH);
  digitalWrite(PIN_LED_RED, LOW);
  startMs = millis();
  Serial.println();
  Serial.println("=== PyroNet - prototype test ===");
  Serial.print("Warm-up: ");
  Serial.print(WARMUP_S);
  Serial.println(" s (do not touch the sensors)");
}

void loop() {
  if (millis() - lastSample < SAMPLE_MS) return;
  lastSample = millis();

  unsigned long elapsed = (millis() - startMs) / 1000;

  if (elapsed < WARMUP_S) {
    if (millis() - lastWarmPrint >= 10000UL || lastWarmPrint == 0) {
      lastWarmPrint = millis();
      float t, m2, m2raw, m6, m6raw;
      readTemp(t);
      readMq(PIN_MQ2, m2, m2raw);
      readMq(PIN_MQ6, m6, m6raw);
      Serial.print("Warm-up, ");
      Serial.print(WARMUP_S - elapsed);
      Serial.print(" s left | T=");
      Serial.print(t, 1);
      Serial.print("C MQ2=");
      Serial.print(m2, 0);
      Serial.print("mV MQ6=");
      Serial.print(m6, 0);
      Serial.println("mV");
    }
    return;
  }

  if (elapsed < WARMUP_S + BASELINE_S) {
    float t, m2, m2raw, m6, m6raw;
    if (readTemp(t))                    { sumTemp += t;  cntTemp++; }
    if (readMq(PIN_MQ2, m2, m2raw))     { sumMq2  += m2; cntMq2++;  }
    if (readMq(PIN_MQ6, m6, m6raw))     { sumMq6  += m6; cntMq6++;  }
    Serial.println("Baseline in progress (clean air)...");
    return;
  }

  if (!baselineDone) {
    if (cntTemp == 0 || cntMq2 == 0 || cntMq6 == 0) {
      Serial.println("ERROR: a sensor is not responding during the baseline. Check the wiring.");
      delay(5000);
      return;
    }
    baseTemp = sumTemp / cntTemp;
    baseMq2  = sumMq2 / cntMq2;
    baseMq6  = sumMq6 / cntMq6;
    baselineDone = true;
    Serial.println("--- Baseline ---");
    Serial.print("Temp : "); Serial.print(baseTemp, 1); Serial.println(" C");
    Serial.print("MQ-2 : "); Serial.print(baseMq2, 0); Serial.println(" mV");
    Serial.print("MQ-6 : "); Serial.print(baseMq6, 0); Serial.println(" mV");
    Serial.println("--- Readings (1 per second) ---");
  }

  float temp, mq2, mq2raw, mq6, mq6raw;
  bool tempOk = readTemp(temp);
  bool mq2Ok  = readMq(PIN_MQ2, mq2, mq2raw);
  bool mq6Ok  = readMq(PIN_MQ6, mq6, mq6raw);
  bool flame  = readFlame();

  float dT30 = 0;
  if (tempOk) {
    if (runCount >= 30) {
      dT30 = temp - tempHist[(runCount - 30) % HIST];
    }
    tempHist[runCount % HIST] = temp;
  }
  runCount++;

  int score = 0;
  if (tempOk) {
    if (temp - baseTemp >= TEMP_ANOMALY_C) score += 20;
    if (dT30 >= TEMP_RISE_30S_C)           score += 15;
  }
  if (mq2Ok && mq2 >= baseMq2 * MQ2_RATIO) score += 25;
  if (mq6Ok && mq6 >= baseMq6 * MQ6_RATIO) score += 20;
  if (score > 79) score = 79;

  const char* level = levelName(score);

  bool fireRisk = (score >= RED_LED_SCORE);
  digitalWrite(PIN_LED_RED, fireRisk ? HIGH : LOW);
  digitalWrite(PIN_LED_GREEN, fireRisk ? LOW : HIGH);

  Serial.print("t="); Serial.print(elapsed); Serial.print("s");
  Serial.print(" | T="); if (tempOk) Serial.print(temp, 1); else Serial.print("ERR");
  Serial.print("C dT30="); Serial.print(dT30, 1);
  Serial.print(" | MQ2="); if (mq2Ok) Serial.print(mq2, 0); else Serial.print("ERR");
  Serial.print("mV MQ6="); if (mq6Ok) Serial.print(mq6, 0); else Serial.print("ERR");
  Serial.print("mV | flame="); Serial.print(flame ? "YES" : "no");
  Serial.print(" | score="); Serial.print(score);
  Serial.print(" | "); Serial.println(level);

  if (mq2Ok && mq2raw > 3100) Serial.println("  Warning: MQ-2 saturates the ADC, check the divider.");
  if (mq6Ok && mq6raw > 3100) Serial.println("  Warning: MQ-6 saturates the ADC, check the divider.");
}