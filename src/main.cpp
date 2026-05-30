#include <Arduino.h>
#include <Arduino_GFX_Library.h>
#include <HWCDC.h>
#include <Wire.h>

#if ARDUINO_USB_CDC_ON_BOOT
#define BUDDY_SERIAL Serial
#else
#define BUDDY_SERIAL USBSerial
#endif

static constexpr int LCD_DC = 4;
static constexpr int LCD_CS = 5;
static constexpr int LCD_SCK = 6;
static constexpr int LCD_MOSI = 7;
static constexpr int LCD_RST = 8;
static constexpr int LCD_BL = 15;
static constexpr int IIC_SCL = 10;
static constexpr int IIC_SDA = 11;
static constexpr int TP_RST = 13;
static constexpr int TP_INT = 14;

static constexpr int SYS_OUT = 40;
static constexpr int SYS_EN = 41;
static constexpr int BUZZER = 42;

static constexpr int LCD_WIDTH = 240;
static constexpr int LCD_HEIGHT = 280;
static constexpr uint8_t CST816T_ADDR = 0x15;
static constexpr uint32_t TOUCH_DEBOUNCE_MS = 650;

Arduino_DataBus *bus = nullptr;
Arduino_GFX *gfx = nullptr;

String line;
String state = "idle";
String agent = "BUDDY";
String projectFolder = "";
String branchName = "";
String focusPayload = "BUDDY||";
uint32_t lastAnim = 0;
uint32_t lastTouchMs = 0;
int busyPos = 0;
bool muted = false;
bool touchReady = false;
bool touchDown = false;

static void holdPower() {
  pinMode(SYS_EN, OUTPUT);
  digitalWrite(SYS_EN, HIGH);
  pinMode(SYS_OUT, INPUT_PULLUP);
}

static void bootDiagnostic() {
  pinMode(LCD_BL, OUTPUT);
  pinMode(BUZZER, OUTPUT);
  digitalWrite(BUZZER, LOW);

  for (int i = 0; i < 3; ++i) {
    digitalWrite(LCD_BL, HIGH);
    tone(BUZZER, 1760, 90);
    delay(140);
    noTone(BUZZER);
    digitalWrite(LCD_BL, LOW);
    delay(180);
  }

  digitalWrite(LCD_BL, HIGH);
}

static String cleanField(String text, int limit, const char *fallback) {
  text.trim();
  text.toUpperCase();
  String out;
  bool lastSpace = false;

  for (size_t i = 0; i < text.length() && int(out.length()) < limit; ++i) {
    char ch = text[i];
    bool ok = (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') ||
              ch == '-' || ch == '_' || ch == '.' || ch == ':' ||
              ch == '/' || ch == '?' || ch == '!';

    if (ok) {
      out += ch;
      lastSpace = false;
    } else if (!lastSpace && out.length() > 0) {
      out += ' ';
      lastSpace = true;
    }
  }

  out.trim();
  return out.length() ? out : String(fallback);
}

static String cleanLabel(String text, int limit = 16) {
  return cleanField(text, limit, "AGENT");
}

static String cleanOptional(String text, int limit = 16) {
  return cleanField(text, limit, "");
}

static String structuredPayload(const String &label, const String &cleanAgent, const String &cleanProject, const String &cleanBranch) {
  String payload = label;
  payload.trim();
  if (payload.indexOf('|') >= 0) {
    return payload;
  }
  return cleanAgent + "|" + cleanProject + "|" + cleanBranch;
}

static void parseLabel(const String &label, String &outAgent, String &outProject, String &outBranch) {
  String payload = label;
  payload.trim();

  int first = payload.indexOf('|');
  if (first < 0) {
    outAgent = cleanLabel(payload.length() ? payload : "AGENT", 12);
    outProject = "";
    outBranch = "";
    return;
  }

  int second = payload.indexOf('|', first + 1);
  String rawAgent = payload.substring(0, first);
  String rawProject = second < 0 ? payload.substring(first + 1) : payload.substring(first + 1, second);
  String rawBranch = second < 0 ? "" : payload.substring(second + 1);

  outAgent = cleanLabel(rawAgent.length() ? rawAgent : "AGENT", 12);
  outProject = cleanOptional(rawProject, 17);
  outBranch = cleanOptional(rawBranch, 18);
}

static void theme(const String &newState, uint16_t &bg, uint16_t &fg, uint16_t &accent, String &headline) {
  if (newState == "busy") {
    bg = RGB565_ORANGE;
    fg = RGB565_BLACK;
    accent = RGB565_WHITE;
    headline = "WORKING";
  } else if (newState == "done") {
    bg = RGB565_GREEN;
    fg = RGB565_BLACK;
    accent = RGB565_WHITE;
    headline = "DONE";
  } else if (newState == "error") {
    bg = RGB565_RED;
    fg = RGB565_WHITE;
    accent = RGB565_MAGENTA;
    headline = "ERROR";
  } else if (newState == "ping") {
    bg = RGB565_CYAN;
    fg = RGB565_BLACK;
    accent = RGB565_WHITE;
    headline = "PING";
  } else {
    bg = RGB565_NAVY;
    fg = RGB565_WHITE;
    accent = RGB565_CYAN;
    headline = "READY";
  }
}

static void centeredText(const String &text, int y, int textSize, uint16_t fg, uint16_t bg) {
  String value = cleanLabel(text, 24);
  int16_t x1;
  int16_t y1;
  uint16_t w;
  uint16_t h;

  gfx->setTextSize(textSize);
  gfx->setTextColor(fg, bg);
  gfx->getTextBounds(value, 0, y, &x1, &y1, &w, &h);

  while (textSize > 1 && w > LCD_WIDTH - 12) {
    textSize--;
    gfx->setTextSize(textSize);
    gfx->getTextBounds(value, 0, y, &x1, &y1, &w, &h);
  }

  int x = max(0, (LCD_WIDTH - int(w)) / 2);
  gfx->setCursor(x, y);
  gfx->print(value);
}

static void chirp(const String &newState) {
  if (muted) return;

  if (newState == "done") {
    tone(BUZZER, 1568, 80);
    delay(115);
    tone(BUZZER, 2093, 120);
    delay(140);
  } else if (newState == "error") {
    tone(BUZZER, 220, 160);
    delay(220);
    tone(BUZZER, 220, 220);
    delay(250);
  } else if (newState == "busy") {
    tone(BUZZER, 880, 60);
    delay(80);
  } else if (newState == "ping") {
    tone(BUZZER, 1319, 70);
    delay(95);
    tone(BUZZER, 1760, 70);
    delay(90);
  }
}

static void render(const String &newState, const String &label, const String &project, const String &branch) {
  uint16_t bg;
  uint16_t fg;
  uint16_t accent;
  String headline;
  theme(newState, bg, fg, accent, headline);

  gfx->fillScreen(bg);
  gfx->fillRect(0, 0, LCD_WIDTH, 12, accent);
  gfx->fillRect(0, LCD_HEIGHT - 12, LCD_WIDTH, 12, accent);
  centeredText(headline, 44, 5, fg, bg);
  centeredText(label, 122, 3, fg, bg);

  if (project.length()) {
    centeredText(String("DIR ") + project, 178, 2, fg, bg);
  }

  if (branch.length()) {
    centeredText(String("BR ") + branch, 214, 2, fg, bg);
  } else if (newState == "idle") {
    centeredText("USB SERIAL", 224, 2, fg, bg);
  }
}

static void signalState(String newState, String label) {
  String nextAgent;
  String nextProject;
  String nextBranch;
  parseLabel(label, nextAgent, nextProject, nextBranch);

  state = newState;
  agent = nextAgent;
  projectFolder = nextProject;
  branchName = nextBranch;
  focusPayload = structuredPayload(label, agent, projectFolder, branchName);
  busyPos = 0;
  render(state, agent, projectFolder, branchName);
  chirp(state);
  BUDDY_SERIAL.printf(
      "buddy: %s %s %s %s\n",
      state.c_str(),
      agent.c_str(),
      projectFolder.c_str(),
      branchName.c_str());
  BUDDY_SERIAL.flush();
}

static bool readTouchRegister(uint8_t reg, uint8_t *buffer, uint8_t length) {
  Wire.beginTransmission(CST816T_ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) {
    return false;
  }

  uint8_t read = Wire.requestFrom(CST816T_ADDR, length);
  if (read != length) {
    return false;
  }

  for (uint8_t i = 0; i < length; ++i) {
    buffer[i] = Wire.read();
  }
  return true;
}

static void initializeTouch() {
  pinMode(TP_INT, INPUT_PULLUP);
  pinMode(TP_RST, OUTPUT);
  digitalWrite(TP_RST, LOW);
  delay(8);
  digitalWrite(TP_RST, HIGH);
  delay(60);

  Wire.begin(IIC_SDA, IIC_SCL);
  Wire.setClock(400000);

  Wire.beginTransmission(CST816T_ADDR);
  touchReady = Wire.endTransmission() == 0;
  BUDDY_SERIAL.println(touchReady ? "buddy: touch ready" : "buddy: touch unavailable");
}

static bool readTouchPoint(int16_t &touchX, int16_t &touchY) {
  if (!touchReady) {
    return false;
  }

  if (digitalRead(TP_INT) == HIGH) {
    return false;
  }

  uint8_t data[5] = {0};
  if (!readTouchRegister(0x02, data, sizeof(data))) {
    return false;
  }

  uint8_t fingers = data[0] & 0x0F;
  if (fingers == 0) {
    return false;
  }

  touchX = constrain(int16_t(((data[1] & 0x0F) << 8) | data[2]), 0, LCD_WIDTH - 1);
  touchY = constrain(int16_t(((data[3] & 0x0F) << 8) | data[4]), 0, LCD_HEIGHT - 1);
  return true;
}

static void touchFeedback() {
  uint16_t bg;
  uint16_t fg;
  uint16_t accent;
  String headline;
  theme(state, bg, fg, accent, headline);

  gfx->fillRect(0, LCD_HEIGHT - 42, LCD_WIDTH, 30, accent);
  centeredText("OPENING MAC", LCD_HEIGHT - 36, 2, bg, accent);
}

static void handleTouch() {
  int16_t touchX = 0;
  int16_t touchY = 0;
  if (!readTouchPoint(touchX, touchY)) {
    touchDown = false;
    return;
  }

  if (touchDown) {
    return;
  }
  touchDown = true;

  uint32_t now = millis();
  if (now - lastTouchMs < TOUCH_DEBOUNCE_MS) {
    return;
  }
  lastTouchMs = now;

  if (state != "done") {
    BUDDY_SERIAL.printf("buddy: touch ignored %s %d %d\n", state.c_str(), touchX, touchY);
    BUDDY_SERIAL.flush();
    return;
  }

  touchFeedback();
  tone(BUZZER, 1976, 60);
  delay(70);
  noTone(BUZZER);
  BUDDY_SERIAL.printf("focus %s|%s\n", state.c_str(), focusPayload.c_str());
  BUDDY_SERIAL.flush();
}

static void handleLine(String input) {
  input.trim();
  if (!input.length()) return;

  int split = input.indexOf(' ');
  String command = split < 0 ? input : input.substring(0, split);
  String label = split < 0 ? agent : input.substring(split + 1);
  command.toLowerCase();

  if (command == "mute" || command == "quiet") {
    muted = true;
    BUDDY_SERIAL.println("buddy: muted");
  } else if (command == "unmute" || command == "sound") {
    muted = false;
    BUDDY_SERIAL.println("buddy: sound on");
  } else if (command == "busy" || command == "start" || command == "working") {
    signalState("busy", label);
  } else if (command == "done" || command == "finish" || command == "finished" ||
             command == "success" || command == "ok") {
    signalState("done", label);
  } else if (command == "error" || command == "fail" || command == "failed") {
    signalState("error", label);
  } else if (command == "ping" || command == "test") {
    signalState("ping", label);
  } else if (command == "idle" || command == "ready") {
    signalState("idle", label.length() ? label : "BUDDY");
  } else {
    BUDDY_SERIAL.printf("buddy: unknown command %s\n", command.c_str());
  }

  BUDDY_SERIAL.flush();
}

static void animateBusy() {
  if (state != "busy" || millis() - lastAnim < 180) return;
  lastAnim = millis();
  gfx->fillRect(0, LCD_HEIGHT - 28, LCD_WIDTH, 8, RGB565_ORANGE);
  gfx->fillRect(busyPos, LCD_HEIGHT - 28, 44, 8, RGB565_WHITE);
  if (busyPos + 44 > LCD_WIDTH) {
    gfx->fillRect(0, LCD_HEIGHT - 28, busyPos + 44 - LCD_WIDTH, 8, RGB565_WHITE);
  }
  busyPos = (busyPos + 12) % LCD_WIDTH;
}

void setup() {
  holdPower();
  bootDiagnostic();
  BUDDY_SERIAL.begin(115200);
  initializeTouch();

  bus = new Arduino_ESP32SPI(LCD_DC, LCD_CS, LCD_SCK, LCD_MOSI);
  gfx = new Arduino_ST7789(
      bus,
      LCD_RST,
      0,
      true,
      LCD_WIDTH,
      LCD_HEIGHT,
      0,
      20,
      0,
      0);

  if (!gfx->begin()) {
    BUDDY_SERIAL.println("buddy: gfx begin failed");
  }

  pinMode(LCD_BL, OUTPUT);
  digitalWrite(LCD_BL, HIGH);

  // Obvious startup splash so display failures are easy to spot.
  gfx->fillScreen(RGB565_BLUE);
  gfx->setTextColor(RGB565_WHITE, RGB565_BLUE);
  gfx->setTextSize(3);
  gfx->setCursor(24, 112);
  gfx->print("BUDDY");
  delay(800);

  signalState("idle", "BUDDY");
  BUDDY_SERIAL.println("buddy: ready");
  BUDDY_SERIAL.flush();
}

void loop() {
  holdPower();

  while (BUDDY_SERIAL.available()) {
    char ch = BUDDY_SERIAL.read();
    if (ch == '\n' || ch == '\r') {
      handleLine(line);
      line = "";
    } else if (isPrintable(ch)) {
      line += ch;
      if (line.length() > 80) {
        line.remove(0, line.length() - 80);
      }
    }
  }

  animateBusy();
  handleTouch();
  delay(20);
}
