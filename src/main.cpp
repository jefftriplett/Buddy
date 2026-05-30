#include <Arduino.h>
#include <Arduino_GFX_Library.h>
#include <HWCDC.h>
#include <Wire.h>

#include "provider_logos.h"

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
static constexpr int DONE_HISTORY_LIMIT = 25;
static constexpr int DONE_NAV_TOP = 218;
static constexpr int DONE_NAV_MID = LCD_WIDTH / 2;
static constexpr int LOGO_CY = 56;
static constexpr int LOGO_R = 26;
static constexpr int LABEL_Y = 96;
static constexpr int HEADLINE_Y = 120;
static constexpr int META_TOP = 164;
static constexpr int META_H = 46;
static constexpr int META_X = 16;
static constexpr int META_W = LCD_WIDTH - 32;
static constexpr uint32_t TOUCH_TAP_DEBOUNCE_MS = 280;
static constexpr uint32_t TOUCH_TAP_MAX_MS = 900;
static constexpr uint32_t OPENING_TOAST_MS = 950;
static constexpr int16_t TOUCH_TAP_MAX_MOVE_PX = 28;
static constexpr int16_t TOUCH_SWIPE_MIN_PX = 46;
static constexpr uint8_t GESTURE_SWIPE_LEFT = 0x03;
static constexpr uint8_t GESTURE_SWIPE_RIGHT = 0x04;

Arduino_DataBus *bus = nullptr;
Arduino_GFX *gfx = nullptr;

String line;
String state = "idle";
String agent = "BUDDY";
String projectFolder = "";
String branchName = "";
String focusPayload = "BUDDY||";
uint32_t lastTouchMs = 0;
uint32_t touchStartMs = 0;
uint32_t openingToastUntil = 0;
bool muted = true;
bool touchReady = false;
bool touchActive = false;
bool touchHandled = false;
bool openingToast = false;
int16_t touchStartX = 0;
int16_t touchStartY = 0;
int16_t touchLastX = 0;
int16_t touchLastY = 0;

struct DoneEntry {
  String agent;
  String project;
  String branch;
  String focus;
};

struct Palette {
  uint16_t bg;
  uint16_t fg;
  uint16_t accent;
  uint16_t panel;
  uint16_t soft;
};

DoneEntry doneHistory[DONE_HISTORY_LIMIT];
int doneCount = 0;
int historyOffset = 0;

static void touchFeedback();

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
    if (!muted) {
      tone(BUZZER, 1760, 90);
    }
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

static bool hasToken(const String &text, const char *token) {
  String upper = text;
  upper.toUpperCase();
  return upper.indexOf(token) >= 0;
}

static bool isCodexProvider(const String &text) {
  return hasToken(text, "CODEX") || hasToken(text, "OPENAI") || hasToken(text, "GPT");
}

static bool isClaudeProvider(const String &text) {
  return hasToken(text, "CLAUDE") || hasToken(text, "ANTHROPIC");
}

static bool isPiProvider(const String &text) {
  return hasToken(text, "PI") || hasToken(text, "RASPBERRY");
}

static String structuredPayload(const String &label, const String &cleanAgent, const String &cleanProject, const String &cleanBranch, const String &contextId) {
  String payload = label;
  payload.trim();
  if (payload.indexOf('|') >= 0) {
    return payload;
  }

  payload = cleanAgent + "|" + cleanProject + "|" + cleanBranch;
  if (contextId.length()) {
    payload += "|" + contextId;
  }
  return payload;
}

static void parseLabel(const String &label, String &outAgent, String &outProject, String &outBranch, String &outContextId) {
  String payload = label;
  payload.trim();

  int first = payload.indexOf('|');
  if (first < 0) {
    outAgent = cleanLabel(payload.length() ? payload : "AGENT", 12);
    outProject = "";
    outBranch = "";
    outContextId = "";
    return;
  }

  int second = payload.indexOf('|', first + 1);
  int third = second < 0 ? -1 : payload.indexOf('|', second + 1);
  String rawAgent = payload.substring(0, first);
  String rawProject = second < 0 ? payload.substring(first + 1) : payload.substring(first + 1, second);
  String rawBranch = second < 0 ? "" : (third < 0 ? payload.substring(second + 1) : payload.substring(second + 1, third));
  String rawContextId = third < 0 ? "" : payload.substring(third + 1);

  outAgent = cleanLabel(rawAgent.length() ? rawAgent : "AGENT", 12);
  outProject = cleanOptional(rawProject, 17);
  outBranch = cleanOptional(rawBranch, 18);
  outContextId = cleanOptional(rawContextId, 24);
}

static Palette providerPalette(const String &provider) {
  if (isCodexProvider(provider)) {
    return {
        RGB565(250, 250, 248),
        RGB565(28, 30, 38),
        RGB565(16, 163, 127),
        RGB565(238, 240, 234),
        RGB565(132, 138, 152),
    };
  }
  if (isClaudeProvider(provider)) {
    return {
        RGB565(250, 248, 242),
        RGB565(28, 25, 23),
        RGB565(217, 119, 87),
        RGB565(238, 232, 222),
        RGB565(150, 142, 130),
    };
  }
  if (isPiProvider(provider)) {
    return {
        RGB565(14, 20, 32),
        RGB565(232, 244, 255),
        RGB565(58, 174, 247),
        RGB565(24, 36, 56),
        RGB565(110, 146, 188),
    };
  }
  return {
      RGB565(10, 16, 28),
      RGB565(240, 245, 255),
      RGB565(94, 234, 212),
      RGB565(22, 32, 52),
      RGB565(124, 148, 176),
  };
}

static Palette statePalette(const String &newState, const String &provider, String &headline) {
  Palette palette = providerPalette(provider);

  if (newState == "busy") {
    headline = "WORKING";
  } else if (newState == "done") {
    headline = "DONE";
  } else if (newState == "error") {
    palette.bg = RGB565(40, 12, 20);
    palette.fg = RGB565(255, 245, 248);
    palette.accent = RGB565(244, 63, 94);
    palette.panel = RGB565(64, 20, 32);
    palette.soft = RGB565(252, 165, 175);
    headline = "ERROR";
  } else if (newState == "ping") {
    palette.bg = RGB565(8, 51, 68);
    palette.fg = RGB565(236, 254, 255);
    palette.accent = RGB565(34, 211, 238);
    palette.panel = RGB565(14, 74, 95);
    palette.soft = RGB565(165, 243, 252);
    headline = "PING";
  } else {
    palette = providerPalette("BUDDY");
    headline = "READY";
  }

  return palette;
}

static void theme(const String &newState, const String &provider, uint16_t &bg, uint16_t &fg, uint16_t &accent, String &headline) {
  Palette palette = statePalette(newState, provider, headline);
  bg = palette.bg;
  fg = palette.fg;
  accent = palette.accent;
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

static void rightText(const String &text, int y, int textSize, uint16_t fg, uint16_t bg) {
  int16_t x1;
  int16_t y1;
  uint16_t w;
  uint16_t h;

  gfx->setTextSize(textSize);
  gfx->setTextColor(fg, bg);
  gfx->getTextBounds(text, 0, y, &x1, &y1, &w, &h);
  int x = max(0, LCD_WIDTH - int(w) - 8);
  gfx->setCursor(x, y);
  gfx->print(text);
}

static void textWithin(const String &text, int x, int y, int maxWidth, int textSize, uint16_t fg, uint16_t bg) {
  String value = cleanLabel(text, 24);
  int16_t x1;
  int16_t y1;
  uint16_t w;
  uint16_t h;

  gfx->setTextSize(textSize);
  gfx->setTextColor(fg, bg);
  gfx->getTextBounds(value, x, y, &x1, &y1, &w, &h);

  while (textSize > 1 && w > maxWidth) {
    textSize--;
    gfx->setTextSize(textSize);
    gfx->getTextBounds(value, x, y, &x1, &y1, &w, &h);
  }

  gfx->setCursor(x, y);
  gfx->print(value);
}

static void drawSvgBitmap(int cx, int cy, int w, int h, const uint8_t *bitmap, uint16_t color) {
  gfx->drawBitmap(cx - w / 2, cy - h / 2, bitmap, w, h, color);
}

static void drawOpenAILogo(int cx, int cy, int /*r*/, const Palette &palette) {
  drawSvgBitmap(cx, cy, OPENAI_W, OPENAI_H, OPENAI_BITMAP, palette.accent);
}

static void drawClaudeLogo(int cx, int cy, int /*r*/, const Palette &palette) {
  drawSvgBitmap(cx, cy, CLAUDE_W, CLAUDE_H, CLAUDE_BITMAP, palette.accent);
}

static void drawPiLogo(int cx, int cy, int /*r*/, const Palette &palette) {
  drawSvgBitmap(cx, cy, RASPBERRYPI_W, RASPBERRYPI_H, RASPBERRYPI_BITMAP, palette.accent);
}

static void drawBuddyLogo(int cx, int cy, int r, const Palette &palette) {
  gfx->fillCircle(cx, cy, r, palette.panel);
  gfx->drawCircle(cx, cy, r, palette.accent);
  // Subtle eyes — flat dots
  gfx->fillCircle(cx - 9, cy - 5, 2, palette.accent);
  gfx->fillCircle(cx + 9, cy - 5, 2, palette.accent);
  // Crisp smile arc, two-pixel thick
  for (int t = 0; t < 2; ++t) {
    gfx->drawLine(cx - 9, cy + 6 + t, cx - 3, cy + 10 + t, palette.soft);
    gfx->drawLine(cx - 3, cy + 10 + t, cx + 3, cy + 10 + t, palette.soft);
    gfx->drawLine(cx + 3, cy + 10 + t, cx + 9, cy + 6 + t, palette.soft);
  }
}

static void drawProviderLogo(const String &provider, int cx, int cy, int r, const Palette &palette) {
  if (isCodexProvider(provider)) {
    drawOpenAILogo(cx, cy, r, palette);
  } else if (isClaudeProvider(provider)) {
    drawClaudeLogo(cx, cy, r, palette);
  } else if (isPiProvider(provider)) {
    drawPiLogo(cx, cy, r, palette);
  } else {
    drawBuddyLogo(cx, cy, r, palette);
  }
}

static void drawStatusBands(const Palette &palette) {
  // Single hairline accent across the top — no overlapping marker bars
  gfx->fillRect(0, 0, LCD_WIDTH, 2, palette.accent);
}

static void drawMetaPanel(const String &project, const String &branch, const String &newState, const Palette &palette) {
  // No card fill — just labels and values directly on the screen bg
  String rowOne = project.length() ? project : String("USB SERIAL");
  String rowTwo = branch.length() ? branch : (newState == "idle" ? String("READY") : String("NO BRANCH"));

  const int labelX = META_X;
  const int valueX = META_X + 28;
  const int valueMax = META_W - 28;
  const int rowOneY = META_TOP + 4;
  const int rowTwoY = META_TOP + META_H / 2 + 2;

  gfx->setTextSize(1);
  gfx->setTextColor(palette.soft, palette.bg);
  gfx->setCursor(labelX, rowOneY + 4);
  gfx->print(project.length() ? "DIR" : "USB");
  gfx->setCursor(labelX, rowTwoY + 4);
  gfx->print(branch.length() ? "BR" : "STATE");

  textWithin(rowOne, valueX, rowOneY, valueMax, 2, palette.fg, palette.bg);
  textWithin(rowTwo, valueX, rowTwoY, valueMax, 2, palette.fg, palette.bg);
}

static void drawChevron(int cx, int cy, int size, int direction, uint16_t color) {
  // direction: -1 → pointing left "<", +1 → pointing right ">"
  int tipX = cx + direction * size;
  int armX = cx - direction * size;
  for (int t = -1; t <= 1; ++t) {
    gfx->drawLine(armX, cy - size + t, tipX, cy + t, color);
    gfx->drawLine(armX, cy + size + t, tipX, cy + t, color);
  }
}

static void drawDoneControls(const Palette &palette) {
  const int top = DONE_NAV_TOP;
  const int height = LCD_HEIGHT - top;

  // Blends with the main background; just a hairline separator on top
  gfx->fillRect(0, top, LCD_WIDTH, height, palette.bg);
  gfx->drawLine(0, top, LCD_WIDTH, top, palette.panel);

  // Sleek progress bar — thin, with an accent segment marking the current entry
  const int barY = top + 8;
  const int barH = 2;
  const int barX = 20;
  const int barW = LCD_WIDTH - 40;
  gfx->fillRect(barX, barY, barW, barH, palette.panel);

  int segW = max(10, barW / max(1, doneCount));
  int travel = max(0, barW - segW);
  int segX = doneCount <= 1 ? barX : barX + (travel * historyOffset) / (doneCount - 1);
  gfx->fillRect(segX, barY - 1, segW, barH + 2, palette.accent);

  // Custom chevrons centered in remaining space, brighter when nav direction is possible
  const int chevronY = top + 34;
  bool canOlder = doneCount > 1 && historyOffset < doneCount - 1;
  bool canNewer = doneCount > 1 && historyOffset > 0;
  drawChevron(60, chevronY, 12, -1, canOlder ? palette.accent : palette.panel);
  drawChevron(LCD_WIDTH - 60, chevronY, 12, +1, canNewer ? palette.accent : palette.panel);

  // Hairline vertical divider between the two tap zones
  gfx->drawLine(DONE_NAV_MID, top + 18, DONE_NAV_MID, LCD_HEIGHT - 10, palette.panel);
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
  String headline;
  Palette palette = statePalette(newState, label, headline);

  openingToast = false;
  gfx->fillScreen(palette.bg);
  drawStatusBands(palette);

  // Small state dot in the top-left — quick visual sign-of-life
  gfx->fillCircle(14, 18, 3, palette.accent);

  // History counter sits subtly top-right; small + soft, not loud
  if (newState == "done" && doneCount > 0) {
    String counter = String(historyOffset + 1) + " / " + String(doneCount);
    rightText(counter, 14, 1, palette.soft, palette.bg);
  }

  drawProviderLogo(label, LCD_WIDTH / 2, LOGO_CY, LOGO_R, palette);
  centeredText(label, LABEL_Y, 2, palette.soft, palette.bg);
  centeredText(headline, HEADLINE_Y, newState == "done" ? 4 : 3, palette.fg, palette.bg);
  drawMetaPanel(project, branch, newState, palette);

  if (newState == "done" && doneCount > 0) {
    drawDoneControls(palette);
  } else {
    // Slim footer accent — was a chunky 20px stripe, now a refined hairline + thin band
    gfx->fillRect(0, LCD_HEIGHT - 3, LCD_WIDTH, 3, palette.accent);
  }
}

static void showDoneHistory(int offset) {
  if (doneCount <= 0) {
    return;
  }

  historyOffset = constrain(offset, 0, doneCount - 1);
  DoneEntry &entry = doneHistory[historyOffset];
  state = "done";
  agent = entry.agent;
  projectFolder = entry.project;
  branchName = entry.branch;
  focusPayload = entry.focus;
  render(state, agent, projectFolder, branchName);
}

static void pushDoneHistory(const String &entryAgent, const String &entryProject, const String &entryBranch, const String &entryFocus) {
  int last = min(doneCount, DONE_HISTORY_LIMIT - 1);
  for (int i = last; i > 0; --i) {
    doneHistory[i] = doneHistory[i - 1];
  }

  doneHistory[0] = {entryAgent, entryProject, entryBranch, entryFocus};
  if (doneCount < DONE_HISTORY_LIMIT) {
    doneCount++;
  }
  historyOffset = 0;
}

static void historyTone(bool moved) {
  if (muted) return;
  tone(BUZZER, moved ? 1397 : 440, moved ? 35 : 55);
}

static bool moveDoneHistory(int direction) {
  if (state != "done" || doneCount <= 0) {
    return false;
  }

  int nextOffset = historyOffset + direction;
  if (nextOffset < 0 || nextOffset >= doneCount) {
    historyTone(false);
    return true;
  }

  showDoneHistory(nextOffset);
  historyTone(true);
  BUDDY_SERIAL.printf(
      "buddy: history %d/%d %s %s %s\n",
      historyOffset + 1,
      doneCount,
      agent.c_str(),
      projectFolder.c_str(),
      branchName.c_str());
  BUDDY_SERIAL.flush();
  return true;
}

static bool isDoneNavZone(int16_t y) {
  return y >= DONE_NAV_TOP;
}

static bool handleSwipeGesture(uint8_t gesture, int16_t dx, int16_t dy, int16_t startY) {
  if (!isDoneNavZone(startY)) {
    return false;
  }

  if (gesture == GESTURE_SWIPE_LEFT) {
    return moveDoneHistory(1);
  }
  if (gesture == GESTURE_SWIPE_RIGHT) {
    return moveDoneHistory(-1);
  }

  if (abs(dx) >= TOUCH_SWIPE_MIN_PX && abs(dx) > abs(dy)) {
    return moveDoneHistory(dx < 0 ? 1 : -1);
  }

  return false;
}

static void focusCurrentDone() {
  touchFeedback();
  if (!muted) {
    tone(BUZZER, 1976, 60);
    delay(70);
    noTone(BUZZER);
  }
  BUDDY_SERIAL.printf("focus %s|%s\n", state.c_str(), focusPayload.c_str());
  BUDDY_SERIAL.flush();
}

static bool handleDoneTap(int16_t x, int16_t y) {
  if (state != "done") {
    BUDDY_SERIAL.printf("buddy: touch ignored %s %d %d\n", state.c_str(), x, y);
    BUDDY_SERIAL.flush();
    return true;
  }

  if (isDoneNavZone(y)) {
    if (x < DONE_NAV_MID) {
      return moveDoneHistory(1);
    }
    return moveDoneHistory(-1);
  }

  focusCurrentDone();
  return true;
}

static void signalState(String newState, String label) {
  String nextAgent;
  String nextProject;
  String nextBranch;
  String nextContextId;
  parseLabel(label, nextAgent, nextProject, nextBranch, nextContextId);

  String nextFocusPayload = structuredPayload(label, nextAgent, nextProject, nextBranch, nextContextId);

  state = newState;
  agent = nextAgent;
  projectFolder = nextProject;
  branchName = nextBranch;
  focusPayload = nextFocusPayload;

  if (state == "done") {
    pushDoneHistory(agent, projectFolder, branchName, focusPayload);
    showDoneHistory(0);
  } else {
    render(state, agent, projectFolder, branchName);
  }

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

static bool readTouchEvent(int16_t &touchX, int16_t &touchY, uint8_t &gesture) {
  if (!touchReady) {
    return false;
  }

  if (digitalRead(TP_INT) == HIGH) {
    return false;
  }

  uint8_t data[6] = {0};
  if (!readTouchRegister(0x01, data, sizeof(data))) {
    return false;
  }

  gesture = data[0];
  uint8_t fingers = data[1] & 0x0F;
  if (fingers == 0) {
    return false;
  }

  touchX = constrain(int16_t(((data[2] & 0x0F) << 8) | data[3]), 0, LCD_WIDTH - 1);
  touchY = constrain(int16_t(((data[4] & 0x0F) << 8) | data[5]), 0, LCD_HEIGHT - 1);
  return true;
}

static void touchFeedback() {
  String headline;
  Palette palette = statePalette(state, agent, headline);

  openingToast = true;
  openingToastUntil = millis() + OPENING_TOAST_MS;

  const int top = DONE_NAV_TOP;
  const int height = LCD_HEIGHT - top;
  gfx->fillRect(0, top, LCD_WIDTH, height, palette.accent);

  // Two-line confirmation, large + small, both centered on accent fill
  centeredText("OPENING", top + 12, 2, palette.bg, palette.accent);
  centeredText("MAC", top + 34, 3, palette.bg, palette.accent);
}

static void clearOpeningToast() {
  if (!openingToast || millis() < openingToastUntil) {
    return;
  }

  openingToast = false;
  if (state == "done" && doneCount > 0) {
    showDoneHistory(historyOffset);
  } else {
    render(state, agent, projectFolder, branchName);
  }
}

static void handleTouch() {
  int16_t touchX = 0;
  int16_t touchY = 0;
  uint8_t gesture = 0;
  uint32_t now = millis();

  if (!readTouchEvent(touchX, touchY, gesture)) {
    if (touchActive) {
      int16_t dx = touchLastX - touchStartX;
      int16_t dy = touchLastY - touchStartY;
      if (!touchHandled && state == "done") {
        touchHandled = handleSwipeGesture(0, dx, dy, touchStartY);
      }

      bool tap = !touchHandled &&
                 abs(dx) <= TOUCH_TAP_MAX_MOVE_PX &&
                 abs(dy) <= TOUCH_TAP_MAX_MOVE_PX &&
                 now - touchStartMs <= TOUCH_TAP_MAX_MS;

      if (tap && now - lastTouchMs >= TOUCH_TAP_DEBOUNCE_MS) {
        lastTouchMs = now;

        handleDoneTap(touchLastX, touchLastY);
      }
    }

    touchActive = false;
    touchHandled = false;
    return;
  }

  if (!touchActive) {
    touchActive = true;
    touchHandled = false;
    touchStartMs = now;
    touchStartX = touchX;
    touchStartY = touchY;
  }

  touchLastX = touchX;
  touchLastY = touchY;

  if (!touchHandled && state == "done") {
    int16_t dx = touchLastX - touchStartX;
    int16_t dy = touchLastY - touchStartY;
    touchHandled = handleSwipeGesture(gesture, dx, dy, touchStartY);
  }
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

  // Branded startup splash — same look-and-feel as the running app so display
  // failures still show clearly, but no more harsh blue page.
  {
    Palette splash = providerPalette("BUDDY");
    gfx->fillScreen(splash.bg);
    gfx->fillRect(0, 0, LCD_WIDTH, 2, splash.accent);
    drawBuddyLogo(LCD_WIDTH / 2, 110, 32, splash);
    centeredText("BUDDY", 158, 3, splash.fg, splash.bg);
    centeredText("BOOTING", 196, 1, splash.soft, splash.bg);
    gfx->fillRect(0, LCD_HEIGHT - 3, LCD_WIDTH, 3, splash.accent);
  }
  delay(700);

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
      if (line.length() > 128) {
        line.remove(0, line.length() - 128);
      }
    }
  }

  handleTouch();
  clearOpeningToast();
  delay(20);
}
