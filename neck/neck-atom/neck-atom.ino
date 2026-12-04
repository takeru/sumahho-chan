/*
 * Rakuten Hand エージェント用「首」ファームウェア (ATOM Lite / ATOM Matrix。サーボは直接 PWM か ATOMIC Motion Base)
 * BLE 版 (2026-11-18 Wi-Fi/HTTP 版から書き換え)
 *
 * 役割: スマホの顔ページ(face.html)から BLE UART でコマンドを受けて
 *       パン/チルトのサーボ2個を動かす。角度制限・なめらか動作・
 *       ジェスチャ・ゆらぎは、こちら側で完結させる。
 *
 * 接続の流れ:
 *   agent.py → (http://127.0.0.1:8765/intent) → face.html
 *     → Web Bluetooth → このファーム → サーボ (ATOM のピンから直接、または Motion Base 経由)
 *   face.html の「首とつなぐ (BLE)」ボタンで "HandAgent-Neck" を選ぶ。
 *
 * BLE: Nordic UART Service
 *   Service : 6e400001-b5a3-f393-e0a9-e50e24dcca9e
 *   RX      : 6e400002-... (スマホ -> 首, Write) コマンド受信
 *   TX      : 6e400003-... (首 -> スマホ, Notify) 状態通知
 *   ペアリングは Just Works (認証なし)。家庭内の机の上での利用前提。
 *   Wi-Fi を使わないので secrets.h は不要になり、消費電力も下がる。
 *
 * 前提ライブラリ (ライブラリマネージャから入れる):
 *   - "M5Atomic-Motion" Motion Base (M5AtomicMotion クラス。USE_MOTION_BASE=1 のときだけ)
 *   - "Adafruit NeoPixel" 本体の LED
 *   - BLE は ESP32 Arduino コア標準 (追加ライブラリ不要)。
 *   - "M5Atom" は使わない (0.1.3 は FastLED 3.10.10 との組み合わせで
 *     コンパイルできない。LED は Adafruit NeoPixel で直接光らせる)。
 * コンパイル (リポジトリのルートで):
 *   arduino-cli compile --fqbn esp32:esp32:m5stack_atom neck/neck-atom
 *
 * コマンド (改行区切り。NECK.md のコマンド一覧を参照)。
 * BLE のほか、USB シリアル (115200bps) からも同じものを受ける:
 *   PAN <0-180> / TILT <40-140> / LOOK <pan> <tilt> / CENTER /
 *   NOD / SHAKE / SWAY ON|OFF
 *
 * サーボの出し先はビルド時の設定 USE_MOTION_BASE で選ぶ (下の「ビルド時の設定」):
 *   0 (既定) → ATOM のピンから直接 PWM (50Hz) を出す。M5Atomic-Motion ライブラリは不要。
 *     配線: パンの信号 -> G22 / チルトの信号 -> G19 (底面のピンソケット。PAN_PIN / TILT_PIN で変えられる)
 *           サーボの電源 (赤) -> 5V、GND (茶/黒) -> GND。信号は 3.3V のまま渡す。
 *           USB の 5V はサーボ 2 個を力いっぱい動かすには足りないことがある。動きが怪しければ
 *           サーボの電源を別の 5V から取り、GND だけ ATOM と共通にする
 *     パルス幅は PAN_PULSE_0 / PAN_PULSE_180 / TILT_PULSE_0 / TILT_PULSE_180 [us] でサーボに合わせて調整する。
 *     0 と 180 の値を入れ替えると、動く向きが逆になる
 *   1 → Motion Base 経由 (I2C 0x38)。
 *     配線: パンサーボ -> サーボch1 / チルトサーボ -> ch2。電源は Motion Base 側 (電池/USB)
 * 設定はこのファイルを書き換えるか、コンパイル時に渡す:
 *   arduino-cli compile --fqbn esp32:esp32:m5stack_atom \
 *     --build-property "compiler.cpp.extra_flags=-DUSE_MOTION_BASE=1" neck/neck-atom
 *
 * LED: サーボをつながなくても首の向きが分かるように、いまの向きを光の点で出す。
 *   ATOM Matrix (5x5): 横がパン (左端 PAN_MIN 〜 右端 PAN_MAX)、
 *                      縦がチルト (上端 TILT_MIN 〜 下端 TILT_MAX。USB 端子を下にして見る)
 *   色: 橙 = スマホとつながっていない / 水色 = つながっている / 黄緑 = うなずき・首振りの最中
 *   ATOM Lite (1 個): LED_COUNT を 1 にすると、色だけで状態を出す
 */

#include <Arduino.h>
#include <Adafruit_NeoPixel.h>
#include <freertos/message_buffer.h>
#include <soc/gpio_periph.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>

// ---- ビルド時の設定 (-D で渡せば、ここを書き換えなくても変えられる) -------------
// サーボの出し先: 0 = ATOM のピンから直接 PWM / 1 = Motion Base (I2C)
#ifndef USE_MOTION_BASE
#define USE_MOTION_BASE 0
#endif
// 直接 PWM のときの信号ピン
#ifndef PAN_PIN
#define PAN_PIN 22
#endif
#ifndef TILT_PIN
#define TILT_PIN 19
#endif
// 直接 PWM のときのパルス幅 [us]: 角度 0 度のとき / 180 度のとき。サーボの個体に合わせて調整する。
// 動きが足りなければ幅を広げ、端で唸るなら狭める。0 と 180 の値を入れ替えると向きが逆になる
#ifndef PAN_PULSE_0
#define PAN_PULSE_0 500
#endif
#ifndef PAN_PULSE_180
#define PAN_PULSE_180 2500
#endif
#ifndef TILT_PULSE_0
#define TILT_PULSE_0 500
#endif
#ifndef TILT_PULSE_180
#define TILT_PULSE_180 2500
#endif

#if USE_MOTION_BASE
#include <Wire.h>
#include <M5AtomicMotion.h>
M5AtomicMotion atomMotion;
const uint8_t PAN_CH = 0, TILT_CH = 1;  // 基板の ch1 / ch2 (ライブラリは 0 始まり)
#else
const int SERVO_HZ = 50, SERVO_BITS = 16;
// ATOM の外に出ているピンのうち、本体の LED (G27) と I2C (G21 / G25) を除いたもの
constexpr bool isServoPin(int pin) {
  return pin == 19 || pin == 22 || pin == 23 || pin == 33 || pin == 26 || pin == 32;
}
static_assert(isServoPin(PAN_PIN) && isServoPin(TILT_PIN) && PAN_PIN != TILT_PIN,
              "PAN_PIN / TILT_PIN は G19 G22 G23 G33 G26 G32 から、別々のものを選ぶ");
// TODO: パルス幅の設定が「正で、周期 (20000us) 未満」であることもビルド時に確かめる
#endif

const int LED_PIN = 27;
const int LED_COUNT = 25;           // ATOM Matrix は 25、ATOM Lite は 1
const uint8_t LED_BRIGHTNESS = 20;  // Matrix は明るくしすぎると熱で傷む。M5Stack の推奨値 (FastLED で 20) に合わせて抑える
Adafruit_NeoPixel leds(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);

#define SERVICE_UUID "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
#define RX_UUID "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
#define TX_UUID "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
#define DEVICE_NAME "HandAgent-Neck"

const int PAN_MIN = 10, PAN_MAX = 170;
const int TILT_MIN = 40, TILT_MAX = 140;
int panTarget = 90, tiltTarget = 90;
int panNow = 90, tiltNow = 90;
bool swayOn = true;
int gesture = 0;  // 0=なし 1=NOD 2=SHAKE
int gestureStep = 0;
unsigned long lastCommandAt = 0;
unsigned long lastStepAt = 0;

BLECharacteristic* txChar = nullptr;
volatile bool bleConnected = false;
volatile bool justConnected = false;
// BLE の受信は別タスクで呼ばれるので、loop() へはメッセージバッファで渡す。
// 1 回の書き込みが 1 メッセージ。満杯のときは書き込み単位で捨てる
// (途中まで入ったコマンドが次の行とつながらないように)
const size_t RX_MAX = 64;  // 1 回の書き込みで受ける最大バイト数
MessageBufferHandle_t rxMsgs = nullptr;
String rxBuffer = "";  // loop() だけが触る
String serialLine = "";  // USB シリアルから届いた、改行までの文字
bool serialOverflow = false;  // いまの行が長すぎた (改行まで読み捨てて、行ごと捨てる)
bool reportArrival = false;   // コマンドを受けたあと、目標に着いたら Serial に知らせる

int clampPan(int v) { return min(PAN_MAX, max(PAN_MIN, v)); }
int clampTilt(int v) { return min(TILT_MAX, max(TILT_MIN, v)); }

#if USE_MOTION_BASE
// いまの向きをサーボに出す (Motion Base 経由)
void writeServos() {
  atomMotion.setServoAngle(PAN_CH, (uint8_t)panNow);
  atomMotion.setServoAngle(TILT_CH, (uint8_t)tiltNow);
}
#else
// 角度をパルス幅 [us] に直す (pulse0 > pulse180 なら向きが逆になる)
int32_t angleToPulseUs(int angle, int32_t pulse0, int32_t pulse180) {
  return pulse0 + (pulse180 - pulse0) * angle / 180;
}

uint32_t pulseToDuty(int32_t us) {
  return (uint64_t)us * ((1u << SERVO_BITS) - 1) * SERVO_HZ / 1000000;
}

// PWM を出しているピンの HIGH の長さを測る。測れなければ 0。
// digitalRead() / pulseIn() は PWM に割り当てたピンを読めず、gpio_set_direction() で入力にすると
// PWM の出力が外れるので、入力だけ有効にして生の値を読む
unsigned long measurePulseUs(int pin) {
  PIN_INPUT_ENABLE(GPIO_PIN_MUX_REG[pin]);
  unsigned long start = micros();
  auto waitFor = [&](int level) {
    while (gpio_get_level((gpio_num_t)pin) != level) {
      if (micros() - start > 60000) return false;  // 50Hz の 3 周期ぶん待っても変わらない
    }
    return true;
  };
  if (!waitFor(0) || !waitFor(1)) return 0;
  unsigned long rise = micros();
  return waitFor(0) ? micros() - rise : 0;
}

// いまの向きをサーボに出す (ATOM のピンから直接 PWM)
void writeServos() {
  ledcWrite(PAN_PIN, pulseToDuty(angleToPulseUs(panNow, PAN_PULSE_0, PAN_PULSE_180)));
  ledcWrite(TILT_PIN, pulseToDuty(angleToPulseUs(tiltNow, TILT_PULSE_0, TILT_PULSE_180)));
}
#endif

// いまの向きと状態を LED に出す。変化がなければ何もしない
void drawNeck() {
  static int lastPan = -1, lastTilt = -1, lastState = -1;
  int state = !bleConnected ? 0 : (gesture ? 2 : 1);
  if (panNow == lastPan && tiltNow == lastTilt && state == lastState) return;
  lastPan = panNow; lastTilt = tiltNow; lastState = state;
  const uint8_t COLORS[3][3] = {{255, 90, 0}, {0, 160, 255}, {160, 255, 0}};  // 橙 / 水色 / 黄緑
  const uint8_t* c = COLORS[state];
  leds.clear();
  if (LED_COUNT < 25) {
    leds.setPixelColor(0, leds.Color(c[0], c[1], c[2]));
    leds.show();
    return;
  }
  // 点の位置を 0.0〜4.0 で求め、隣り合う LED に明るさを振り分ける (1 マスに満たない動きも見えるように)
  float x = 4.0f * (panNow - PAN_MIN) / (PAN_MAX - PAN_MIN);
  float y = 4.0f * (tiltNow - TILT_MIN) / (TILT_MAX - TILT_MIN);
  int x0 = (int)x, y0 = (int)y;
  for (int dy = 0; dy <= 1; dy++) {
    for (int dx = 0; dx <= 1; dx++) {
      int px = x0 + dx, py = y0 + dy;
      if (px > 4 || py > 4) continue;
      float w = (dx ? x - x0 : 1 - (x - x0)) * (dy ? y - y0 : 1 - (y - y0));
      leds.setPixelColor(py * 5 + px, leds.Color(c[0] * w, c[1] * w, c[2] * w));
    }
  }
  leds.show();
}

void notifyStatus() {
  if (!bleConnected || txChar == nullptr) return;
  String s = "ok pan=" + String(panNow) + " tilt=" + String(tiltNow);
  txChar->setValue(s.c_str());
  txChar->notify();
}

void handleCommand(String line) {
  line.trim();
  if (line.length() == 0) return;
  lastCommandAt = millis();
  Serial.println("neck: cmd " + line);
  int sp1 = line.indexOf(' ');
  String cmd = (sp1 < 0) ? line : line.substring(0, sp1);
  String rest = (sp1 < 0) ? "" : line.substring(sp1 + 1);
  if (cmd == "PAN") {
    panTarget = clampPan(rest.toInt());
  } else if (cmd == "TILT") {
    tiltTarget = clampTilt(rest.toInt());
  } else if (cmd == "LOOK") {
    int sp2 = rest.indexOf(' ');
    if (sp2 > 0) {
      panTarget = clampPan(rest.substring(0, sp2).toInt());
      tiltTarget = clampTilt(rest.substring(sp2 + 1).toInt());
    }
  } else if (cmd == "CENTER") {
    panTarget = 90; tiltTarget = 90;
  } else if (cmd == "NOD") {
    gesture = 1; gestureStep = 0;
  } else if (cmd == "SHAKE") {
    gesture = 2; gestureStep = 0;
  } else if (cmd == "SWAY") {
    swayOn = rest.startsWith("ON");
  }
  Serial.printf("neck: target pan=%d tilt=%d\n", panTarget, tiltTarget);
  reportArrival = true;
  notifyStatus();
}

class ServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer* server) override {
    bleConnected = true;
    justConnected = true;
    Serial.println("neck: BLE 接続");
  }
  void onDisconnect(BLEServer* server) override {
    bleConnected = false;
    Serial.println("neck: BLE 切断");
    BLEDevice::startAdvertising();  // 切れたら再び発見可能にする
  }
};

class RxCallbacks : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* ch) override {
    // 受信は貯めるだけ。行の処理は loop() 側で行う
    auto v = ch->getValue();
    if (v.length() <= RX_MAX) xMessageBufferSend(rxMsgs, v.c_str(), v.length(), 0);
  }
};

void setup() {
  Serial.begin(115200);
  leds.begin();
  leds.setBrightness(LED_BRIGHTNESS);
  drawNeck();
#if USE_MOTION_BASE
  bool found = atomMotion.begin(&Wire, M5_ATOMIC_MOTION_I2C_ADDR, 25, 21);
  Serial.printf("neck: サーボは Motion Base 経由 (I2C 0x38)%s\n", found ? "" : "。応答がない (接続と給電を確認)");
  writeServos();
#else
  bool panOk = ledcAttach(PAN_PIN, SERVO_HZ, SERVO_BITS);
  bool tiltOk = ledcAttach(TILT_PIN, SERVO_HZ, SERVO_BITS);
  Serial.printf("neck: サーボは直接 PWM。パン G%d (%d-%dus) / チルト G%d (%d-%dus)%s\n",
                PAN_PIN, PAN_PULSE_0, PAN_PULSE_180, TILT_PIN, TILT_PULSE_0, TILT_PULSE_180,
                panOk && tiltOk ? "" : " (設定に失敗)");
  writeServos();
  if (panOk && tiltOk) {  // ピンに出ている波形を自分で読み返して確かめる
    for (int pin : {PAN_PIN, TILT_PIN}) {
      Serial.printf("neck: G%d のパルス幅 %luus (設定 %luHz)\n", pin, measurePulseUs(pin),
                    (unsigned long)ledcReadFreq(pin));
    }
  }
#endif
  rxMsgs = xMessageBufferCreate(512);

  BLEDevice::init(DEVICE_NAME);
  BLEDevice::setMTU(64);  // 1回の書き込みで長めのコマンドも受けられるように
  BLEServer* server = BLEDevice::createServer();
  server->setCallbacks(new ServerCallbacks());
  BLEService* service = server->createService(SERVICE_UUID);

  BLECharacteristic* rxChar = service->createCharacteristic(
      RX_UUID, BLECharacteristic::PROPERTY_WRITE |
                   BLECharacteristic::PROPERTY_WRITE_NR);
  rxChar->setCallbacks(new RxCallbacks());

  txChar = service->createCharacteristic(TX_UUID,
                                         BLECharacteristic::PROPERTY_NOTIFY);
  txChar->addDescriptor(new BLE2902());

  service->start();
  BLEAdvertising* adv = BLEDevice::getAdvertising();
  adv->addServiceUUID(SERVICE_UUID);  // face.html の services フィルタに一致させる
  adv->setScanResponse(true);
  BLEDevice::startAdvertising();
  Serial.println("neck ready: BLE '" DEVICE_NAME "' advertising");

  lastCommandAt = millis();
}

void loop() {
  // 受信バッファから改行区切りでコマンドを取り出す
  char buf[RX_MAX];
  size_t n;
  while ((n = xMessageBufferReceive(rxMsgs, buf, sizeof(buf), 0)) > 0) {
    rxBuffer.concat(buf, n);
  }
  int nl;
  while ((nl = rxBuffer.indexOf('\n')) >= 0) {
    String line = rxBuffer.substring(0, nl);
    rxBuffer = rxBuffer.substring(nl + 1);
    handleCommand(line);
  }
  // USB シリアルからも同じコマンドを受ける (スマホなしでの動作確認用)
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (serialOverflow) Serial.println("neck: 長すぎる行を捨てた");
      else if (serialLine.length() > 0) handleCommand(serialLine);
      serialLine = "";
      serialOverflow = false;
    } else if (serialLine.length() < RX_MAX) {
      serialLine += c;
    } else {
      serialOverflow = true;  // 途中で切った命令を実行しない
    }
  }
  drawNeck();
  if (justConnected) {  // 接続の挨拶にうなずく
    justConnected = false;
    gesture = 1; gestureStep = 0;
  }

  unsigned long now = millis();
  if (now - lastStepAt < 20) return;
  lastStepAt = now;

  // ジェスチャは、前の目標に着いてから次の目標へ進める
  if (gesture == 1) {  // NOD: 下を向いて戻る x2
    const int seq[] = {115, 90, 115, 90};
    if (tiltNow == tiltTarget) {
      if (gestureStep >= 4) gesture = 0;
      else tiltTarget = seq[gestureStep++];
    }
  } else if (gesture == 2) {  // SHAKE: 左右 x2
    const int seq[] = {65, 115, 65, 115, 90};
    if (panNow == panTarget) {
      if (gestureStep >= 5) gesture = 0;
      else panTarget = seq[gestureStep++];
    }
  } else if (swayOn && now - lastCommandAt > 8000) {
    if (random(100) < 3) {
      panTarget = clampPan(90 + (int)random(-25, 26));
      tiltTarget = clampTilt(90 + (int)random(-8, 13));
    }
  }

  if (panNow < panTarget) panNow = min(panTarget, panNow + 2);
  if (panNow > panTarget) panNow = max(panTarget, panNow - 2);
  if (tiltNow < tiltTarget) tiltNow = min(tiltTarget, tiltNow + 1);
  if (tiltNow > tiltTarget) tiltNow = max(tiltTarget, tiltNow - 1);
  writeServos();
  // コマンドのあと、ジェスチャも終わって目標に着いたら知らせる (指令の上での到着。サーボの実位置は測っていない)
  if (reportArrival && gesture == 0 && panNow == panTarget && tiltNow == tiltTarget) {
    reportArrival = false;
    Serial.printf("neck: at pan=%d tilt=%d\n", panNow, tiltNow);
  }
}
