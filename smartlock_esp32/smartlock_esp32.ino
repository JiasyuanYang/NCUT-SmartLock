/*
 * 智慧安全鎖 - ESP32 端（含 AS608 指紋，多部位註冊版）
 *
 * 開鎖：/unlock /lock /status /beep?n=3
 * 指紋：/finger/info
 *       /finger/scan                      取得指紋結果（ESP32 在背景持續掃描，這裡只取結果）
 *       /finger/enroll?id=1&dup=1         註冊一個樣本（按兩次）；dup=1 時第一次按壓會檢查是否已被註冊
 *       /finger/enroll_status             註冊進度
 *       /finger/cancel                    取消註冊
 *       /finger/delete?id=1               刪除樣本
 *
 * WiFi：/wifi/info                        門鎖 WiFi 與上網熱點的狀態
 *       /wifi/set?ssid=..&password=..     設定門鎖要連的上網熱點（存在 ESP32 內，連不上會自動退回上一個）
 *       /wifi/set?off=1                   不連任何熱點（只用門鎖自己的 WiFi）
 *
 * 連線方式（v6 起）：
 *   1. 門鎖自己會發出 WiFi「SmartLock」（一直開著）。任何電腦連上它，就能用 http://192.168.4.1 控制，
 *      不用手機熱點、不用改程式重燒。
 *   2. 熱點變成「選填」：只有要讓電腦透過門鎖上網（Telegram 驗證碼）時才需要設定。
 *      Arduino ESP32 核心 3.x 會把熱點的網路分享給連上 SmartLock 的電腦（NAPT）。
 *
 * 所有網址都要加 token=xxx
 */
#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <ESP32Servo.h>
#include <Adafruit_Fingerprint.h>

// ===== 只需要改這裡 =====
// 門鎖自己的 WiFi：電腦連上這個就能用（密碼至少 8 個字元）
const char* AP_SSID   = "SmartLock";
const char* AP_PASS   = "REPLACE_AP_PASS";
// 預設上網熱點（選填，Telegram 用）。燒錄後也可以在電腦的「系統設定」直接改，不用重燒
const char* WIFI_SSID = "REPLACE_WIFI_SSID";
const char* WIFI_PASS = "REPLACE_WIFI_PASS";
const char* API_TOKEN = "REPLACE_API_TOKEN";
// ========================
const IPAddress AP_IP(192, 168, 4, 1);

const int SERVO_PIN  = 13;
const int BUZZER_PIN = 25;   // 低電平觸發
const int LED_PIN    = 2;
const int FP_RX_PIN  = 16;   // 接 AS608 的 TX
const int FP_TX_PIN  = 17;   // 接 AS608 的 RX

const int LOCK_ANGLE   = 0;
const int UNLOCK_ANGLE = 90;
const unsigned long UNLOCK_MS = 5000;    // 開鎖後保持幾毫秒才自動上鎖（5 秒）

WebServer server(80);
Servo lockServo;
bool isUnlocked = false;
unsigned long unlockAt = 0;

HardwareSerial fpSerial(2);
Adafruit_Fingerprint finger(&fpSerial);
bool fpReady = false;

// ---------- 指紋註冊狀態機 ----------
// LIFT0：等手指先離開（避免沿用上一輪還壓著的手指）
enum EnrollState { EN_IDLE, EN_LIFT0, EN_WAIT1, EN_REMOVE, EN_WAIT2, EN_DONE, EN_ERROR };
EnrollState enState = EN_IDLE;
int enrollId = 0;
int enrollDup = -1;          // 第一次按壓時比對到的既有編號（-1 = 沒有）
bool enrollCheckDup = false;
String enrollMsg = "";
unsigned long enrollStart = 0;
unsigned long lastTick = 0;
const unsigned long ENROLL_TIMEOUT = 30000;   // 每完成一個動作會重新計時
const unsigned long ENROLL_TICK_MS = 60;      // 註冊時多久讀一次感測器（原本 150，反應較慢）
unsigned long enTouchAt = 0;                  // 註冊：手指碰到的時間（等壓平再拍）
const int ENROLL_MAX_MISMATCH = 3;            // 兩次按壓對不上時，可以重按第二次幾回
int enrollMismatch = 0;
String enrollHint = "";                       // 給電腦顯示的提示：weak（面積太小）/ mismatch（位置差太多）
unsigned long enrollPauseUntil = 0;

// ---------- 背景掃描（驗證用）----------
// 以前：電腦每 0.3 秒透過 WiFi 問一次「有沒有手指」，網路一慢就漏掉，按了像沒反應
// 現在：電腦問過之後的 3 秒內，ESP32 自己每 60ms 掃一次，結果先存著等電腦來拿
const unsigned long SCAN_ARM_MS   = 3000;   // 電腦最後一次詢問後，持續掃描多久
const unsigned long SCAN_EVERY_MS = 60;     // 掃描間隔
// 手指剛碰到玻璃時還沒壓平，接觸面積小，拍下來常常比對失敗（第一次不過、第二次才過）
// 所以碰到後先等一下再拍；一次按壓最多比對幾張，全部不符才算失敗
const unsigned long SETTLE_MS = 200;        // 碰到後等多久再拍（讓手指壓平）
const int TRIES_PER_PRESS = 3;              // 一次按壓最多比對幾張
const unsigned long RETRY_GAP_MS = 120;     // 同一次按壓，兩張之間間隔
unsigned long scanTouchAt = 0;              // 這次按壓什麼時候碰到（0 = 沒有手指）
int scanTries = 0;
const unsigned long EVENT_KEEP_MS = 2000;   // 結果保留多久（太舊就丟掉，避免誤用舊結果）
unsigned long scanArmedAt = 0;
unsigned long lastScan = 0;
unsigned long scanPauseUntil = 0;           // 讀取不清楚時暫停一下再拍
bool scanWaitLift = false;                  // 比對完要等手指移開，才會再比對下一次
String scanEvent = "";                      // 還沒被電腦取走的結果（JSON）
unsigned long scanEventAt = 0;

// ---------- 共用 ----------
void sendJson(int code, const String& body) {
  server.send(code, "application/json; charset=utf-8", body);
}

void buzzerOff() { digitalWrite(BUZZER_PIN, HIGH); }

void beep(int times, int onMs = 100, int offMs = 100) {
  for (int i = 0; i < times; i++) {
    digitalWrite(BUZZER_PIN, LOW);
    delay(onMs);
    buzzerOff();
    if (i < times - 1) delay(offMs);
  }
}

bool authorized() {
  if (server.hasArg("token") && server.arg("token") == API_TOKEN) return true;
  sendJson(403, "{\"ok\":false,\"error\":\"bad token\"}");
  return false;
}

// ---------- 鎖 ----------
void doUnlock() {
  lockServo.write(UNLOCK_ANGLE);
  digitalWrite(LED_PIN, HIGH);
  isUnlocked = true;
  unlockAt = millis();
  Serial.println("UNLOCK");
}

void doLock() {
  lockServo.write(LOCK_ANGLE);
  digitalWrite(LED_PIN, LOW);
  isUnlocked = false;
  Serial.println("LOCK");
}

void sendState() {
  String j = "{\"ok\":true,\"state\":\"";
  j += isUnlocked ? "unlocked" : "locked";
  j += "\",\"ip\":\"" + WiFi.localIP().toString() + "\"";
  j += ",\"ap_ip\":\"" + WiFi.softAPIP().toString() + "\"";
  j += ",\"sta\":" + String(WiFi.status() == WL_CONNECTED ? "true" : "false");
  j += ",\"clients\":" + String(WiFi.softAPgetStationNum());
  j += ",\"rssi\":" + String(WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0);
  j += ",\"finger\":" + String(fpReady ? "true" : "false") + "}";
  sendJson(200, j);
}

void handleUnlock() { if (!authorized()) return; doUnlock(); sendState(); beep(1, 150); }
void handleLock()   { if (!authorized()) return; doLock();   sendState(); }
void handleStatus() { if (!authorized()) return; sendState(); }

void handleBeep() {
  if (!authorized()) return;
  int n = server.hasArg("n") ? constrain(server.arg("n").toInt(), 1, 10) : 1;
  sendState();
  beep(n, 120, 120);
}

// ---------- 指紋 ----------
void initFingerprint() {
  fpSerial.begin(57600, SERIAL_8N1, FP_RX_PIN, FP_TX_PIN);
  finger.begin(57600);
  delay(200);
  if (finger.verifyPassword()) {
    fpReady = true;
    finger.getParameters();
    finger.getTemplateCount();
    Serial.printf("指紋模組 OK：容量 %d，已存 %d 枚\n",
                  finger.capacity, finger.templateCount);
  } else {
    Serial.println("找不到指紋模組！檢查：1.電源 2.TX/RX 是否交叉接");
  }
}

// 開機時沒找到指紋模組的話，之後每次要用指紋都再找一次（接線較晚或鬆脫後重新插好也能恢復）
unsigned long lastFpProbe = 0;
bool ensureFinger() {
  if (fpReady) return true;
  if (millis() - lastFpProbe < 1500) return false;   // 避免輪詢時一直重找
  lastFpProbe = millis();
  initFingerprint();
  return fpReady;
}

bool enrolling() {
  return enState == EN_LIFT0 || enState == EN_WAIT1 ||
         enState == EN_REMOVE || enState == EN_WAIT2;
}

const char* enrollStateName() {
  switch (enState) {
    case EN_LIFT0:  return "lift";
    case EN_WAIT1:  return "place1";
    case EN_REMOVE: return "remove";
    case EN_WAIT2:  return "place2";
    case EN_DONE:   return "done";
    case EN_ERROR:  return "error";
    default:        return "idle";
  }
}

void handleFingerInfo() {
  if (!authorized()) return;
  if (!ensureFinger()) { sendJson(503, "{\"ok\":false,\"error\":\"no_sensor\"}"); return; }
  finger.getTemplateCount();
  String j = "{\"ok\":true,\"capacity\":" + String(finger.capacity);
  j += ",\"count\":" + String(finger.templateCount) + "}";
  sendJson(200, j);
}

void setScanEvent(const String& json, bool needLift) {
  scanEvent = json;
  scanEventAt = millis();
  scanWaitLift = needLift;
}

// 在 loop() 裡呼叫：電腦正在等指紋時，ESP32 自己持續掃描
void scanTick() {
  if (!fpReady || enrolling()) return;
  if (millis() - scanArmedAt > SCAN_ARM_MS) {       // 電腦沒在等了：停止並清掉結果
    scanEvent = "";
    scanWaitLift = false;
    scanTouchAt = 0;
    scanTries = 0;
    return;
  }
  if (scanEvent.length() > 0) return;               // 上一個結果還沒被取走
  if (millis() - lastScan < SCAN_EVERY_MS) return;
  if ((long)(millis() - scanPauseUntil) < 0) return;
  lastScan = millis();

  int p = finger.getImage();
  if (scanWaitLift) {                               // 等手指移開
    if (p == FINGERPRINT_NOFINGER) scanWaitLift = false;
    return;
  }
  if (p == FINGERPRINT_NOFINGER) {
    if (scanTries > 0) {                            // 比對到一半就移開了：提示重按
      setScanEvent("{\"ok\":true,\"result\":\"bad_image\"}", false);
    }
    scanTouchAt = 0;
    scanTries = 0;
    return;
  }
  if (p != FINGERPRINT_OK) return;                  // 影像沒拍好，下一輪再拍

  if (scanTouchAt == 0) {                           // 剛碰到：先不要拍，等手指壓平
    scanTouchAt = millis();
    return;
  }
  if (millis() - scanTouchAt < SETTLE_MS) return;

  // 手指已經壓穩，這一輪 getImage 拍到的就是要比對的影像
  bool found = false;
  bool readable = finger.image2Tz() == FINGERPRINT_OK;
  if (readable) {
    p = finger.fingerFastSearch();
    if (p == FINGERPRINT_OK) found = true;
  }
  if (found) {
    String j = "{\"ok\":true,\"result\":\"match\",\"id\":" + String(finger.fingerID);
    j += ",\"confidence\":" + String(finger.confidence) + "}";
    setScanEvent(j, true);
    beep(1, 80);
    Serial.printf("指紋比對成功：ID %d，信心 %d（第 %d 張）\n",
                  finger.fingerID, finger.confidence, scanTries + 1);
    scanTouchAt = 0;
    scanTries = 0;
    return;
  }
  scanTries++;
  if (scanTries < TRIES_PER_PRESS) {                // 同一次按壓再拍一張
    scanPauseUntil = millis() + RETRY_GAP_MS;
    return;
  }
  // 連拍幾張都不行，才算這次按壓失敗
  if (readable) {
    setScanEvent("{\"ok\":true,\"result\":\"no_match\"}", true);  // 要移開才會再比對
    Serial.println("指紋不符");
  } else {
    setScanEvent("{\"ok\":true,\"result\":\"bad_image\"}", true);
  }
  scanTouchAt = 0;
  scanTries = 0;
}

void handleFingerScan() {
  if (!authorized()) return;
  if (!ensureFinger()) { sendJson(503, "{\"ok\":false,\"result\":\"no_sensor\"}"); return; }
  if (enrolling()) { sendJson(200, "{\"ok\":true,\"result\":\"busy\"}"); return; }

  bool wasIdle = millis() - scanArmedAt > SCAN_ARM_MS;
  scanArmedAt = millis();
  if (wasIdle) {                                    // 剛開始等：不沿用之前的狀態
    scanEvent = "";
    scanWaitLift = false;
  }
  if (scanEvent.length() > 0 && millis() - scanEventAt <= EVENT_KEEP_MS) {
    String j = scanEvent;
    scanEvent = "";
    sendJson(200, j);
    return;
  }
  scanEvent = "";
  sendJson(200, scanWaitLift ? "{\"ok\":true,\"result\":\"lift\"}"
                             : "{\"ok\":true,\"result\":\"no_finger\"}");
}

void handleEnroll() {
  if (!authorized()) return;
  if (!ensureFinger()) { sendJson(503, "{\"ok\":false,\"error\":\"no_sensor\"}"); return; }
  int id = server.hasArg("id") ? server.arg("id").toInt() : 0;
  int cap = finger.capacity > 0 ? finger.capacity : 162;
  if (id < 1 || id > cap) { sendJson(400, "{\"ok\":false,\"error\":\"bad_id\"}"); return; }

  enrollId = id;
  enrollDup = -1;
  enrollMismatch = 0;
  enrollHint = "";
  enTouchAt = 0;
  enrollCheckDup = server.hasArg("dup") && server.arg("dup") == "1";
  enState = EN_LIFT0;
  enrollMsg = "請先移開手指";
  enrollStart = millis();
  Serial.printf("開始註冊指紋 ID %d（檢查重複：%s）\n", id, enrollCheckDup ? "是" : "否");
  sendJson(200, "{\"ok\":true,\"state\":\"lift\"}");
}

void handleEnrollStatus() {
  if (!authorized()) return;
  String j = "{\"ok\":true,\"state\":\"" + String(enrollStateName()) + "\"";
  j += ",\"hint\":\"" + enrollHint + "\"";
  j += ",\"id\":" + String(enrollId);
  j += ",\"dup\":" + String(enrollDup);
  j += ",\"msg\":\"" + enrollMsg + "\"}";
  sendJson(200, j);
}

void handleEnrollCancel() {
  if (!authorized()) return;
  enState = EN_IDLE;
  enrollMsg = "已取消";
  sendJson(200, "{\"ok\":true}");
}

void handleFingerDelete() {
  if (!authorized()) return;
  if (!ensureFinger()) { sendJson(503, "{\"ok\":false,\"error\":\"no_sensor\"}"); return; }
  int id = server.hasArg("id") ? server.arg("id").toInt() : 0;
  bool ok = (id > 0) && (finger.deleteModel(id) == FINGERPRINT_OK);
  sendJson(200, ok ? "{\"ok\":true}" : "{\"ok\":false}");
}

// 註冊流程在 loop 裡逐步推進（每 0.15 秒檢查一次）
void enrollTick() {
  if (!enrolling()) return;
  if (millis() - lastTick < ENROLL_TICK_MS) return;
  if ((long)(millis() - enrollPauseUntil) < 0) return;
  lastTick = millis();

  if (millis() - enrollStart > ENROLL_TIMEOUT) {
    enState = EN_ERROR;
    enrollMsg = "逾時，請重新操作";
    beep(3, 80, 80);
    return;
  }

  int p = finger.getImage();

  // 等手指壓平再拍（和驗證一樣）：剛碰到的那一刻接觸面積小，紋路不完整
  if (p == FINGERPRINT_OK && (enState == EN_WAIT1 || enState == EN_WAIT2)) {
    if (enTouchAt == 0) { enTouchAt = millis(); return; }
    if (millis() - enTouchAt < SETTLE_MS) return;
  } else if (p == FINGERPRINT_NOFINGER) {
    enTouchAt = 0;
  }

  if (enState == EN_LIFT0) {
    if (p == FINGERPRINT_NOFINGER) {
      enState = EN_WAIT1;
      enrollMsg = "請放上手指";
      enrollStart = millis();
    }
  } else if (enState == EN_WAIT1 && p == FINGERPRINT_OK) {
    if (finger.image2Tz(1) == FINGERPRINT_OK) {
      if (enrollCheckDup && finger.fingerFastSearch() == FINGERPRINT_OK) {
        enrollDup = finger.fingerID;
        Serial.printf("注意：這隻手指已存在於 ID %d\n", enrollDup);
      }
      enState = EN_REMOVE;
      enrollMsg = "請移開手指";
      enrollHint = "";
      enrollStart = millis();
      beep(1, 80);
    } else {
      // 紋路太少（按到的面積太小、太輕或手指太乾）：不算失敗，停一下繼續讀
      enrollMsg = "影像不清楚，請重放";
      enrollHint = "weak";
      enrollPauseUntil = millis() + 300;
    }
  } else if (enState == EN_REMOVE && p == FINGERPRINT_NOFINGER) {
    enState = EN_WAIT2;
    enrollMsg = "請再放同一隻手指";
    enrollStart = millis();
  } else if (enState == EN_WAIT2 && p == FINGERPRINT_OK) {
    if (finger.image2Tz(2) != FINGERPRINT_OK) {
      enrollMsg = "影像不清楚，請重放";
      enrollHint = "weak";
      enrollPauseUntil = millis() + 300;
      return;
    }
    if (finger.createModel() != FINGERPRINT_OK) {
      // 兩次位置差太多：以前直接整輪失敗，現在保留第一次的結果，只要重按第二次
      enrollMismatch++;
      if (enrollMismatch >= ENROLL_MAX_MISMATCH) {
        enState = EN_ERROR;
        enrollMsg = "兩次按壓差太多，請重新操作";
        beep(3, 80, 80);
        return;
      }
      enState = EN_REMOVE;
      enrollMsg = "兩次位置差太多，請移開後再按一次";
      enrollHint = "mismatch";
      enrollStart = millis();
      beep(2, 40, 60);
      return;
    }
    if (finger.storeModel(enrollId) != FINGERPRINT_OK) {
      enState = EN_ERROR;
      enrollMsg = "儲存失敗";
      beep(3, 80, 80);
      return;
    }
    enState = EN_DONE;
    enrollMsg = "完成";
    finger.getTemplateCount();
    beep(2, 80, 80);
    Serial.printf("指紋 ID %d 註冊完成\n", enrollId);
  }
}

// ---------- WiFi ----------
// 門鎖 WiFi（AP）一直開著；上網熱點（STA）在背景慢慢試，不會卡住門鎖
// 熱點順序：介面設定的 → 上一個 → 程式裡寫的預設，先掃描看得到哪個才連（避免一直掃描干擾門鎖 WiFi）
Preferences prefs;
String wifiSsid[3], wifiPass[3];
bool staOff = false;                 // 使用者選了「不連熱點」
bool wifiSwitchPending = false;
unsigned long wifiSwitchAt = 0;

enum StaState { LK_WAIT, LK_SCANNING, LK_CONNECTING, LK_UP };
StaState staState = LK_WAIT;
unsigned long staNextAt = 0;         // LK_WAIT：什麼時候再掃描
unsigned long staT0 = 0;
int staIdx = -1;
uint8_t staBad = 0;                  // 連過但失敗（多半是密碼錯）的熱點，下一輪先跳過
const unsigned long STA_CONNECT_MS   = 15000;
const unsigned long STA_RETRY_IDLE   = 20000;   // 沒有電腦連著門鎖 WiFi：20 秒再試
const unsigned long STA_RETRY_BUSY   = 120000;  // 有電腦連著：2 分鐘起跳，找不到就 4、8、10 分鐘（掃描會讓門鎖 WiFi 卡一下）
const unsigned long STA_RETRY_MAX    = 600000;
uint8_t staMiss = 0;                 // 連續幾次找不到熱點

void loadWifiList() {
  prefs.begin("wifi", true);
  wifiSsid[0] = prefs.getString("ssid", "");
  wifiPass[0] = prefs.getString("pass", "");
  wifiSsid[1] = prefs.getString("prev_ssid", "");
  wifiPass[1] = prefs.getString("prev_pass", "");
  staOff = prefs.getBool("sta_off", false);
  prefs.end();
  wifiSsid[2] = WIFI_SSID;
  wifiPass[2] = WIFI_PASS;
  for (int i = 1; i < 3; i++)                      // 重複的熱點只留第一個
    for (int k = 0; k < i; k++)
      if (wifiSsid[i].length() && wifiSsid[k] == wifiSsid[i] && wifiPass[k] == wifiPass[i])
        wifiSsid[i] = "";
}

void setNapt(bool on) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  WiFi.AP.enableNAPT(on);
  Serial.printf("網路分享（NAPT）：%s\n", on ? "開啟，連上 SmartLock 的電腦可以上網" : "關閉");
#else
  (void)on;                                        // 核心 2.x 沒有這個功能
#endif
}

void startAP() {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  // DNS 給 8.8.8.8：熱點有網路時，電腦經由門鎖上網才查得到網址
  WiFi.softAPConfig(AP_IP, AP_IP, IPAddress(255, 255, 255, 0),
                    IPAddress(192, 168, 4, 2), IPAddress(8, 8, 8, 8));
#else
  WiFi.softAPConfig(AP_IP, AP_IP, IPAddress(255, 255, 255, 0));
#endif
  if (WiFi.softAP(AP_SSID, AP_PASS, 6, 0, 4)) {
    Serial.printf("門鎖 WiFi：[%s]  密碼：%s  →  http://%s\n",
                  AP_SSID, AP_PASS, WiFi.softAPIP().toString().c_str());
  } else {
    Serial.println("門鎖 WiFi 啟動失敗（密碼要 8 個字元以上）");
  }
}

void staSchedule(unsigned long ms) {
  staState = LK_WAIT;
  staNextAt = millis() + ms;
}

void staRetryLater() {
  if (staMiss < 8) staMiss++;
  if (WiFi.softAPgetStationNum() > 0) {
    unsigned long ms = STA_RETRY_BUSY << (staMiss > 3 ? 3 : staMiss - 1);
    staSchedule(ms > STA_RETRY_MAX ? STA_RETRY_MAX : ms);
  } else {
    staSchedule(STA_RETRY_IDLE);
  }
}

void staTick() {
  if (staOff) return;
  switch (staState) {
    case LK_WAIT: {
      if ((long)(millis() - staNextAt) < 0) return;
      bool any = false;
      for (int i = 0; i < 3; i++) if (wifiSsid[i].length()) any = true;
      if (!any) { staSchedule(60000); return; }
      WiFi.scanDelete();
      WiFi.scanNetworks(true, false, false, 80);   // 背景掃描；每個頻道只停 80ms，門鎖 WiFi 比較不會卡
      staState = LK_SCANNING;
      staT0 = millis();
      return;
    }
    case LK_SCANNING: {
      int n = WiFi.scanComplete();
      if (n == WIFI_SCAN_RUNNING) {
        if (millis() - staT0 > 10000) { WiFi.scanDelete(); staRetryLater(); }
        return;
      }
      if (n < 0) { staRetryLater(); return; }
      int pick = -1;
      for (int pass = 0; pass < 2 && pick < 0; pass++) {
        for (int i = 0; i < 3 && pick < 0; i++) {
          if (!wifiSsid[i].length()) continue;
          if (pass == 0 && (staBad & (1 << i))) continue;   // 第一輪先跳過失敗過的
          for (int k = 0; k < n; k++)
            if (WiFi.SSID(k) == wifiSsid[i]) { pick = i; break; }
        }
      }
      WiFi.scanDelete();
      if (pick < 0) {
        Serial.println("附近沒有設定的上網熱點（門鎖 WiFi 照常可以用）");
        staRetryLater();
        return;
      }
      Serial.printf("連線上網熱點：[%s]\n", wifiSsid[pick].c_str());
      staIdx = pick;
      WiFi.begin(wifiSsid[pick].c_str(), wifiPass[pick].c_str());
      staState = LK_CONNECTING;
      staT0 = millis();
      return;
    }
    case LK_CONNECTING:
      if (WiFi.status() == WL_CONNECTED) {
        staState = LK_UP;
        staMiss = 0;
        staBad &= ~(1 << staIdx);
        Serial.printf("已連上熱點 [%s]，IP：%s（門鎖 WiFi 頻道會跟著熱點切換，電腦可能會斷線一下再自動連回）\n",
                      WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());
        MDNS.end();
        if (MDNS.begin("smartlock")) Serial.println("同一個熱點的電腦也可以用 http://smartlock.local");
        setNapt(true);
      } else if (millis() - staT0 > STA_CONNECT_MS) {
        Serial.printf("連不上 [%s]，狀態碼：%d（4/6=密碼錯）\n",
                      wifiSsid[staIdx].c_str(), WiFi.status());
        staBad |= (1 << staIdx);
        WiFi.disconnect();
        staSchedule(1000);                         // 馬上換下一個看得到的熱點
        bool allBad = true;
        for (int i = 0; i < 3; i++)
          if (wifiSsid[i].length() && !(staBad & (1 << i))) allBad = false;
        if (allBad) { staBad = 0; staRetryLater(); }
      }
      return;
    case LK_UP:
      if (WiFi.status() != WL_CONNECTED) {
        Serial.println("上網熱點斷線，稍後重試（門鎖 WiFi 照常可以用）");
        setNapt(false);
        WiFi.disconnect();
        staSchedule(3000);
      }
      return;
  }
}

void setupWiFi() {
  WiFi.persistent(false);                          // 設定自己存在 Preferences，不用 SDK 的
  WiFi.setHostname("smartlock");
  WiFi.mode(WIFI_AP_STA);
  WiFi.setAutoReconnect(false);                    // 重連由 staTick 控制，避免一直掃描
  WiFi.setSleep(false);
  startAP();
  if (MDNS.begin("smartlock")) Serial.println("mDNS：smartlock.local");
  loadWifiList();
  if (staOff) Serial.println("已設定不連上網熱點，只用門鎖 WiFi");
  staSchedule(500);
}

String jsonEsc(String v) {
  v.replace("\\", "\\\\");
  v.replace("\"", "\\\"");
  return v;
}

void handleWifiInfo() {
  if (!authorized()) return;
  bool up = WiFi.status() == WL_CONNECTED;
  String j = "{\"ok\":true";
  j += ",\"ssid\":\"" + jsonEsc(up ? WiFi.SSID() : String("")) + "\"";
  j += ",\"rssi\":" + String(up ? WiFi.RSSI() : 0);
  j += ",\"sta\":" + String(up ? "true" : "false");
  j += ",\"sta_ip\":\"" + (up ? WiFi.localIP().toString() : String("")) + "\"";
  j += ",\"sta_off\":" + String(staOff ? "true" : "false");
  j += ",\"target\":\"" + jsonEsc(wifiSsid[0].length() ? wifiSsid[0] : String(WIFI_SSID)) + "\"";
  j += ",\"ap_ssid\":\"" + jsonEsc(String(AP_SSID)) + "\"";
  j += ",\"ap_ip\":\"" + WiFi.softAPIP().toString() + "\"";
  j += ",\"clients\":" + String(WiFi.softAPgetStationNum());
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  j += ",\"napt\":true";
#else
  j += ",\"napt\":false";
#endif
  j += "}";
  sendJson(200, j);
}

void handleWifiSet() {
  if (!authorized()) return;
  if (server.arg("off") == "1") {                  // 只用門鎖 WiFi
    prefs.begin("wifi", false);
    prefs.putBool("sta_off", true);
    prefs.end();
    Serial.println("收到設定：不連上網熱點");
    sendJson(200, "{\"ok\":true}");
    wifiSwitchPending = true;
    wifiSwitchAt = millis() + 800;
    return;
  }
  String ssid = server.arg("ssid"), pass = server.arg("password");
  if (ssid.length() < 1 || ssid.length() > 32 ||
      (pass.length() > 0 && (pass.length() < 8 || pass.length() > 63))) {
    sendJson(400, "{\"ok\":false,\"error\":\"bad_wifi\"}");
    return;
  }
  prefs.begin("wifi", false);
  if (WiFi.status() == WL_CONNECTED && WiFi.SSID() != ssid) {
    prefs.putString("prev_ssid", WiFi.SSID());     // 記住現在這個，新的連不上可以退回來
    prefs.putString("prev_pass", WiFi.psk());
  }
  prefs.putString("ssid", ssid);
  prefs.putString("pass", pass);
  prefs.putBool("sta_off", false);
  prefs.end();
  Serial.printf("收到新的上網熱點：[%s]\n", ssid.c_str());
  sendJson(200, "{\"ok\":true}");
  wifiSwitchPending = true;                        // 先把回應送完再切換
  wifiSwitchAt = millis() + 800;
}

void applyWifiSwitch() {
  setNapt(false);
  WiFi.disconnect();
  WiFi.scanDelete();
  loadWifiList();
  staBad = 0;
  staMiss = 0;
  staSchedule(300);
}

void setup() {
  pinMode(BUZZER_PIN, OUTPUT);
  buzzerOff();
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  Serial.begin(115200);

  lockServo.setPeriodHertz(50);
  lockServo.attach(SERVO_PIN, 500, 2400);
  lockServo.write(LOCK_ANGLE);

  initFingerprint();
  setupWiFi();

  server.on("/unlock", handleUnlock);
  server.on("/lock",   handleLock);
  server.on("/status", handleStatus);
  server.on("/beep",   handleBeep);
  server.on("/wifi/info", handleWifiInfo);
  server.on("/wifi/set",  handleWifiSet);
  server.on("/finger/info",          handleFingerInfo);
  server.on("/finger/scan",          handleFingerScan);
  server.on("/finger/enroll",        handleEnroll);
  server.on("/finger/enroll_status", handleEnrollStatus);
  server.on("/finger/cancel",        handleEnrollCancel);
  server.on("/finger/delete",        handleFingerDelete);
  server.begin();

  beep(2, 60, 60);
}

void loop() {
  server.handleClient();
  enrollTick();
  scanTick();

  if (isUnlocked && millis() - unlockAt >= UNLOCK_MS) doLock();
  if (wifiSwitchPending && (long)(millis() - wifiSwitchAt) >= 0) {
    wifiSwitchPending = false;
    applyWifiSwitch();
  }
  staTick();
}
