#include <Arduino.h>
#include <Arduino_GFX_Library.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <HWCDC.h>
#include <Wire.h>
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"

#if defined(CONFIG_BLUEDROID_ENABLED)
#include <BLE2902.h>
#endif

#include "provider_logos.h"

#if ARDUINO_USB_CDC_ON_BOOT
#define BUDDY_SERIAL Serial
#else
#define BUDDY_SERIAL USBSerial
#endif

#ifndef BUDDY_ENABLE_BLE
#define BUDDY_ENABLE_BLE 1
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
static constexpr int SESSION_LIMIT = 25;
static constexpr int BANNER_H = 59;
static constexpr int NAV_H = 80;
static constexpr int DONE_NAV_TOP = LCD_HEIGHT - NAV_H;
static constexpr int DONE_NAV_MID = LCD_WIDTH / 2;
static constexpr int BODY_PAD_X = 17;
static constexpr int TITLE_TOP_PAD = 18;
static constexpr int TITLE_META_GAP = 12;
static constexpr int META_BOTTOM_PAD = 14;
static constexpr int TITLE_TEXT_SIZE_X = 3;
static constexpr int TITLE_TEXT_SIZE_Y = 3;
static constexpr int META_TEXT_SIZE = 2;
static constexpr int BANNER_LOGO_SIZE = 43;
static constexpr int BANNER_LOGO_CX = 36;
static constexpr int BANNER_CY = BANNER_H / 2;
static constexpr int BANNER_INDICATOR_CX = 207;
static constexpr int STATUS_INDICATOR_W = 24;
static constexpr size_t BLE_UART_CHUNK = 20;
static constexpr uint32_t TOUCH_TAP_DEBOUNCE_MS = 280;
static constexpr uint32_t TOUCH_TAP_MAX_MS = 900;
static constexpr uint32_t OPENING_TOAST_MS = 950;
static constexpr int16_t TOUCH_TAP_MAX_MOVE_PX = 28;
static constexpr int16_t TOUCH_SWIPE_MIN_PX = 46;
static constexpr uint8_t GESTURE_SWIPE_LEFT = 0x03;
static constexpr uint8_t GESTURE_SWIPE_RIGHT = 0x04;

Arduino_DataBus *bus = nullptr;
Arduino_GFX *gfx = nullptr;

#if BUDDY_ENABLE_BLE
static const char *BLE_DEVICE_NAME = "Buddy";
static const char *BLE_SERVICE_UUID = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E";
static const char *BLE_RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E";
static const char *BLE_TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E";

BLEServer *bleServer = nullptr;
BLECharacteristic *bleTxCharacteristic = nullptr;
QueueHandle_t bleRxQueue = nullptr;
String bleLine;
volatile bool bleConnected = false;
volatile bool bleWasConnected = false;
#endif

String line;
String state = "idle";
String agent = "BUDDY";
String projectFolder = "";
String branchName = "";
String screenTitle = "Waiting for an agent";
String focusPayload = "BUDDY||";
uint32_t lastIndicator = 0;
uint32_t lastTouchMs = 0;
uint32_t touchStartMs = 0;
uint32_t openingToastUntil = 0;
uint8_t indicatorFrame = 0;
bool muted = true;
bool touchReady = false;
bool touchActive = false;
bool touchHandled = false;
bool openingToast = false;
int16_t touchStartX = 0;
int16_t touchStartY = 0;
int16_t touchLastX = 0;
int16_t touchLastY = 0;
int16_t currentIndicatorX = 0;
int16_t currentIndicatorY = 0;

struct SessionEntry {
  String status;
  String agent;
  String project;
  String branch;
  String context;
  String focus;
  String title;
};

struct Palette {
  uint16_t bg;
  uint16_t fg;
  uint16_t accent;
  uint16_t panel;
  uint16_t soft;
};

SessionEntry sessions[SESSION_LIMIT];
int sessionCount = 0;
int sessionOffset = 0;

static void touchFeedback();
static void handleLine(String input);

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

static String cleanField(String text, int limit, const char *fallback, bool uppercase) {
  text.trim();
  String out;
  bool lastSpace = false;

  for (size_t i = 0; i < text.length() && int(out.length()) < limit; ++i) {
    char ch = text[i];
    if (uppercase && ch >= 'a' && ch <= 'z') {
      ch = char(ch - 'a' + 'A');
    }

    bool ok = ch >= 32 && ch <= 126 && ch != '|';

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
  return cleanField(text, limit, "AGENT", true);
}

static String cleanOptional(String text, int limit = 32) {
  return cleanField(text, limit, "", false);
}

static String cleanTitle(String text, int limit = 160) {
  return cleanField(text, limit, "", false);
}

static bool hasToken(const String &text, const char *token) {
  String upper = text;
  upper.toUpperCase();
  return upper.indexOf(token) >= 0;
}

static bool isCodexProvider(const String &text) {
  return hasToken(text, "CODEX") || hasToken(text, "OPENAI") || hasToken(text, "GPT");
}

static bool isClaudeCodeProvider(const String &text) {
  return hasToken(text, "CLAUDE-CODE") || hasToken(text, "CLAUDECODE") || hasToken(text, "CLAUDE_CODE");
}

static bool isHerdrProvider(const String &text) {
  return hasToken(text, "HERDR") || hasToken(text, " HC") || text.equalsIgnoreCase("hc");
}

static bool isClaudeProvider(const String &text) {
  return !isClaudeCodeProvider(text) && (hasToken(text, "CLAUDE") || hasToken(text, "ANTHROPIC"));
}

static bool isPiProvider(const String &text) {
  return hasToken(text, "PI") || hasToken(text, "RASPBERRY");
}

static String structuredPayload(const String &cleanAgent, const String &cleanProject, const String &cleanBranch, const String &contextId) {
  String payload = cleanAgent + "|" + cleanProject + "|" + cleanBranch;
  if (contextId.length()) {
    payload += "|" + contextId;
  }
  return payload;
}

static void parseLabel(const String &label, String &outAgent, String &outProject, String &outBranch, String &outContextId, String &outTitle) {
  String payload = label;
  payload.trim();

  int first = payload.indexOf('|');
  if (first < 0) {
    outAgent = cleanLabel(payload.length() ? payload : "AGENT", 12);
    outProject = "";
    outBranch = "";
    outContextId = "";
    outTitle = "";
    return;
  }

  int second = payload.indexOf('|', first + 1);
  int third = second < 0 ? -1 : payload.indexOf('|', second + 1);
  int fourth = third < 0 ? -1 : payload.indexOf('|', third + 1);
  String rawAgent = payload.substring(0, first);
  String rawProject = second < 0 ? payload.substring(first + 1) : payload.substring(first + 1, second);
  String rawBranch = second < 0 ? "" : (third < 0 ? payload.substring(second + 1) : payload.substring(second + 1, third));
  String rawContextId = third < 0 ? "" : (fourth < 0 ? payload.substring(third + 1) : payload.substring(third + 1, fourth));
  String rawTitle = fourth < 0 ? "" : payload.substring(fourth + 1);

  outAgent = cleanLabel(rawAgent.length() ? rawAgent : "AGENT", 12);
  outProject = cleanOptional(rawProject, 48);
  outBranch = cleanOptional(rawBranch, 72);
  outContextId = cleanOptional(rawContextId, 64);
  outTitle = cleanTitle(rawTitle, 160);
}

static Palette providerPalette(const String &provider) {
  if (isHerdrProvider(provider)) {
    return {
        RGB565(40, 42, 54),    // Dracula background #282a36
        RGB565(248, 248, 242), // Dracula foreground #f8f8f2
        RGB565(189, 147, 249), // Dracula accent/purple #bd93f9
        RGB565(68, 71, 90),    // Dracula selection #44475a
        RGB565(98, 114, 164),  // Dracula comment #6272a4
    };
  }
  if (isClaudeCodeProvider(provider)) {
    return {
        RGB565(20, 14, 10),
        RGB565(248, 243, 236),
        RGB565(217, 119, 87),
        RGB565(36, 26, 20),
        RGB565(180, 140, 120),
    };
  }
  if (isCodexProvider(provider)) {
    return {
        RGB565(10, 14, 22),
        RGB565(232, 235, 240),
        RGB565(28, 196, 150),
        RGB565(22, 30, 42),
        RGB565(136, 150, 164),
    };
  }
  if (isClaudeProvider(provider)) {
    return {
        RGB565(28, 22, 18),
        RGB565(245, 240, 232),
        RGB565(255, 143, 99),
        RGB565(42, 32, 26),
        RGB565(186, 150, 130),
    };
  }
  if (isPiProvider(provider)) {
    return {
        RGB565(6, 12, 30),
        RGB565(245, 248, 255),
        RGB565(37, 132, 216),
        RGB565(14, 22, 44),
        RGB565(88, 124, 170),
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
  } else if (newState == "approval") {
    palette.accent = RGB565(245, 158, 11);
    headline = "APPROVAL";
  } else if (newState == "question") {
    palette.accent = RGB565(99, 102, 241);
    headline = "QUESTION";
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

static int textPixelWidth(const String &text, int textSize) {
  return int(text.length()) * 6 * textSize;
}

static void drawTextRaw(int x, int y, const String &text, int textSize, uint16_t fg, uint16_t bg) {
  gfx->setTextSize(textSize);
  gfx->setTextColor(fg, bg);
  gfx->setCursor(x, y);
  gfx->print(text);
}

static void drawTextRaw(int x, int y, const String &text, int textSizeX, int textSizeY, uint16_t fg, uint16_t bg) {
  gfx->setTextSize(textSizeX, textSizeY);
  gfx->setTextColor(fg, bg);
  gfx->setCursor(x, y);
  gfx->print(text);
}

static void centeredRawText(const String &text, int y, int textSize, uint16_t fg, uint16_t bg) {
  int x = max(0, (LCD_WIDTH - textPixelWidth(text, textSize)) / 2);
  drawTextRaw(x, y, text, textSize, fg, bg);
}

static void drawTextBoldRaw(int x, int y, const String &text, int textSize, uint16_t fg, uint16_t bg) {
  drawTextRaw(x, y, text, textSize, fg, bg);
  gfx->setTextSize(textSize);
  gfx->setTextColor(fg);
  gfx->setCursor(x + 1, y);
  gfx->print(text);
}

static void centeredBoldRawText(const String &text, int y, int textSize, uint16_t fg, uint16_t bg) {
  int x = max(0, (LCD_WIDTH - textPixelWidth(text, textSize) - 1) / 2);
  drawTextBoldRaw(x, y, text, textSize, fg, bg);
}

static String truncateToChars(String text, int maxChars) {
  text.trim();
  if (maxChars <= 0 || int(text.length()) <= maxChars) {
    return text;
  }
  if (maxChars <= 3) {
    return text.substring(0, maxChars);
  }
  return text.substring(0, maxChars - 3) + "...";
}

static String addEllipsis(String text, int maxChars) {
  text.trim();
  if (maxChars <= 3) {
    return "...";
  }
  if (int(text.length()) + 3 > maxChars) {
    text = text.substring(0, maxChars - 3);
    text.trim();
  }
  return text + "...";
}

static String defaultTitleFor(const String &newState, const String &project) {
  if (project.length()) {
    return project;
  }
  if (newState == "idle") {
    return "Waiting for an agent";
  }
  if (newState == "busy") {
    return "Working";
  }
  if (newState == "done") {
    return "Finished";
  }
  if (newState == "approval") {
    return "Waiting for approval";
  }
  if (newState == "question") {
    return "Question pending";
  }
  if (newState == "error") {
    return "Something needs attention";
  }
  return "Waiting for an agent";
}

static bool pushWrappedLine(String lines[], int maxLines, int &lineCount, const String &line) {
  if (lineCount >= maxLines) {
    return false;
  }
  lines[lineCount++] = line;
  return true;
}

static int wrapTextLines(const String &text, int maxCharsPerLine, int maxLines, String lines[], bool &clipped) {
  clipped = false;
  int lineCount = 0;
  String value = text;
  value.trim();
  String current = "";
  int index = 0;

  while (index < int(value.length()) && !clipped) {
    while (index < int(value.length()) && value[index] == ' ') {
      index++;
    }
    if (index >= int(value.length())) {
      break;
    }

    int end = index;
    while (end < int(value.length()) && value[end] != ' ') {
      end++;
    }

    String word = value.substring(index, end);
    index = end + 1;

    while (int(word.length()) > maxCharsPerLine && !clipped) {
      if (current.length()) {
        clipped = !pushWrappedLine(lines, maxLines, lineCount, current);
        current = "";
        if (clipped) {
          break;
        }
      }
      String chunk = word.substring(0, maxCharsPerLine);
      clipped = !pushWrappedLine(lines, maxLines, lineCount, chunk);
      word = word.substring(maxCharsPerLine);
    }

    if (clipped || !word.length()) {
      continue;
    }

    String candidate = current.length() ? current + " " + word : word;
    if (int(candidate.length()) <= maxCharsPerLine) {
      current = candidate;
    } else {
      clipped = !pushWrappedLine(lines, maxLines, lineCount, current);
      current = word;
    }
  }

  if (!clipped && current.length()) {
    clipped = !pushWrappedLine(lines, maxLines, lineCount, current);
  }

  if (clipped && lineCount > 0) {
    lines[lineCount - 1] = addEllipsis(lines[lineCount - 1], maxCharsPerLine);
  }

  return lineCount;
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

static bool bitmapBit(const uint8_t *bitmap, int srcW, int sx, int sy) {
  const int bytesPerRow = (srcW + 7) / 8;
  uint8_t value = pgm_read_byte(bitmap + sy * bytesPerRow + sx / 8);
  return value & (0x80 >> (sx & 7));
}

static void drawScaledBitmap1(const uint8_t *bitmap, int srcW, int srcH, int x, int y, int dstW, int dstH, uint16_t color) {
  for (int dy = 0; dy < dstH; ++dy) {
    int sy = dy * srcH / dstH;
    for (int dx = 0; dx < dstW; ++dx) {
      int sx = dx * srcW / dstW;
      if (bitmapBit(bitmap, srcW, sx, sy)) {
        gfx->drawPixel(x + dx, y + dy, color);
      }
    }
  }
}

static void drawBannerProviderLogo(const String &provider, int cx, int cy, const Palette &palette) {
  const int x = cx - BANNER_LOGO_SIZE / 2;
  const int y = cy - BANNER_LOGO_SIZE / 2;
  if (isHerdrProvider(provider)) {
    drawScaledBitmap1(HERDR_BITMAP, HERDR_W, HERDR_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.bg);
  } else if (isClaudeCodeProvider(provider)) {
    drawScaledBitmap1(CLAUDE_BITMAP, CLAUDE_W, CLAUDE_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.bg);
    drawScaledBitmap1(CLAUDE_DETAIL_BITMAP, CLAUDE_DETAIL_W, CLAUDE_DETAIL_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.accent);
  } else if (isCodexProvider(provider)) {
    drawScaledBitmap1(OPENAI_BITMAP, OPENAI_W, OPENAI_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.bg);
  } else if (isClaudeProvider(provider)) {
    drawScaledBitmap1(CLAUDE_BITMAP, CLAUDE_W, CLAUDE_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.bg);
    drawScaledBitmap1(CLAUDE_DETAIL_BITMAP, CLAUDE_DETAIL_W, CLAUDE_DETAIL_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.accent);
  } else if (isPiProvider(provider)) {
    drawScaledBitmap1(PI_BITMAP, PI_W, PI_H, x, y, BANNER_LOGO_SIZE, BANNER_LOGO_SIZE, palette.bg);
  } else {
    gfx->fillCircle(cx, cy, BANNER_LOGO_SIZE / 2 - 4, palette.bg);
  }
}

static void drawStatusIndicatorAt(const String &status, int cx, int cy, uint16_t clearColor, uint16_t inactiveColor, uint16_t accentColor, uint16_t softColor) {
  gfx->fillRect(cx - STATUS_INDICATOR_W / 2 - 2, cy - 11, STATUS_INDICATOR_W + 4, 22, clearColor);

  if (status == "busy") {
    for (int i = 0; i < 3; ++i) {
      bool active = i == indicatorFrame % 3;
      gfx->fillCircle(cx - 8 + i * 8, cy, active ? 3 : 2, active ? accentColor : inactiveColor);
    }
    return;
  }

  if (status == "done") {
    uint16_t color = indicatorFrame % 2 ? accentColor : softColor;
    gfx->drawLine(cx - 8, cy + 1, cx - 3, cy + 6, color);
    gfx->drawLine(cx - 3, cy + 6, cx + 8, cy - 7, color);
    gfx->drawLine(cx - 8, cy + 2, cx - 3, cy + 7, color);
    gfx->drawLine(cx - 3, cy + 7, cx + 8, cy - 6, color);
    return;
  }

  if (status == "approval") {
    uint16_t color = indicatorFrame % 2 ? accentColor : softColor;
    gfx->drawLine(cx, cy - 8, cx + 9, cy, color);
    gfx->drawLine(cx + 9, cy, cx, cy + 8, color);
    gfx->drawLine(cx, cy + 8, cx - 9, cy, color);
    gfx->drawLine(cx - 9, cy, cx, cy - 8, color);
    gfx->fillRect(cx - 1, cy - 4, 3, 8, color);
    return;
  }

  if (status == "question") {
    gfx->setTextSize(2);
    gfx->setTextColor(indicatorFrame % 2 ? accentColor : softColor, clearColor);
    gfx->setCursor(cx - 5, cy - 8);
    gfx->print("?");
    return;
  }

  if (status == "error") {
    uint16_t color = indicatorFrame % 2 ? accentColor : softColor;
    for (int t = -1; t <= 1; ++t) {
      gfx->drawLine(cx - 7 + t, cy - 7, cx + 7 + t, cy + 7, color);
      gfx->drawLine(cx - 7 + t, cy + 7, cx + 7 + t, cy - 7, color);
    }
    return;
  }

  gfx->fillCircle(cx, cy, 3, accentColor);
}

static void drawBannerIndicator(const String &status, const Palette &palette) {
  drawStatusIndicatorAt(status, BANNER_INDICATOR_CX, BANNER_CY, palette.accent, palette.bg, palette.bg, palette.bg);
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
  const int chevronY = top + NAV_H / 2;
  bool canPrev = sessionCount > 1 && sessionOffset > 0;
  bool canNext = sessionCount > 1 && sessionOffset < sessionCount - 1;

  for (int x = 0; x < LCD_WIDTH; ++x) {
    gfx->drawPixel(x, top, palette.panel);
  }

  drawChevron(48, chevronY, 12, -1, canPrev ? palette.accent : palette.panel);
  drawChevron(LCD_WIDTH - 48, chevronY, 12, +1, canNext ? palette.accent : palette.panel);

  for (int y = top + 14; y < LCD_HEIGHT - 8; ++y) {
    gfx->drawPixel(DONE_NAV_MID, y, palette.panel);
  }

  if (sessionCount > 0) {
    String counter = String(sessionOffset + 1) + "/" + String(sessionCount);
    int counterW = textPixelWidth(counter, 1);
    int counterX = DONE_NAV_MID - counterW / 2;
    gfx->fillRect(counterX - 2, chevronY - 4, counterW + 4, 9, palette.bg);
    drawTextRaw(counterX, chevronY - 3, counter, 1, palette.soft, palette.bg);
  }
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

static void drawTitleBlock(const String &title, const Palette &palette) {
  const int bodyTop = BANNER_H + TITLE_TOP_PAD;
  const int bodyBottom = LCD_HEIGHT - NAV_H;
  const int innerW = LCD_WIDTH - 2 * BODY_PAD_X;
  const int titleLineH = 8 * TITLE_TEXT_SIZE_Y;
  const int titleCharW = 6 * TITLE_TEXT_SIZE_X;
  const int maxCharsPerLine = innerW / titleCharW;
  const int metaLineH = 8 * META_TEXT_SIZE;
  const int metaY = bodyBottom - META_BOTTOM_PAD - metaLineH;
  const int titleAreaH = metaY - TITLE_META_GAP - bodyTop;
  const int maxLines = max(1, titleAreaH / titleLineH);
  String lines[6];
  bool clipped = false;
  int lineCount = wrapTextLines(title, maxCharsPerLine, min(maxLines, 6), lines, clipped);

  for (int i = 0; i < lineCount; ++i) {
    drawTextRaw(BODY_PAD_X, bodyTop + i * titleLineH, lines[i], TITLE_TEXT_SIZE_X, TITLE_TEXT_SIZE_Y, palette.fg, palette.bg);
  }
}

static void drawMetaLine(const String &project, const String &branch, const Palette &palette) {
  const int bodyBottom = LCD_HEIGHT - NAV_H;
  const int innerW = LCD_WIDTH - 2 * BODY_PAD_X;
  const int metaLineH = 8 * META_TEXT_SIZE;
  const int metaCharW = 6 * META_TEXT_SIZE;
  const int metaMaxChars = innerW / metaCharW;
  const int metaY = bodyBottom - META_BOTTOM_PAD - metaLineH;
  String meta = project.length() ? project : String("USB/BLE");

  if (branch.length()) {
    meta += "  ";
    meta += char(7);
    meta += "  ";
    meta += branch;
  }

  drawTextRaw(BODY_PAD_X, metaY, truncateToChars(meta, metaMaxChars), META_TEXT_SIZE, palette.soft, palette.bg);
}

static void render(const String &newState, const String &label, const String &project, const String &branch, const String &title) {
  String headline;
  Palette palette = statePalette(newState, label, headline);
  String displayTitle = title.length() ? title : defaultTitleFor(newState, project);

  openingToast = false;
  gfx->fillScreen(palette.bg);
  gfx->fillRect(0, 0, LCD_WIDTH, BANNER_H, palette.accent);

  drawBannerProviderLogo(label, BANNER_LOGO_CX, BANNER_CY, palette);
  centeredBoldRawText(headline, (BANNER_H - 16) / 2, 2, palette.bg, palette.accent);
  drawBannerIndicator(newState, palette);
  currentIndicatorX = BANNER_INDICATOR_CX;
  currentIndicatorY = BANNER_CY;

  drawTitleBlock(displayTitle, palette);
  drawMetaLine(project, branch, palette);
  drawDoneControls(palette);
}

static void showSession(int offset) {
  if (sessionCount <= 0) {
    return;
  }

  sessionOffset = constrain(offset, 0, sessionCount - 1);
  SessionEntry &entry = sessions[sessionOffset];
  state = entry.status;
  agent = entry.agent;
  projectFolder = entry.project;
  branchName = entry.branch;
  focusPayload = entry.focus;
  screenTitle = entry.title;
  render(state, agent, projectFolder, branchName, screenTitle);
}

static bool sameSession(const SessionEntry &entry, const String &entryAgent, const String &entryProject, const String &entryBranch, const String &entryContext) {
  if (entry.context.length() || entryContext.length()) {
    return entry.agent == entryAgent && entry.context == entryContext;
  }
  return entry.agent == entryAgent && entry.project == entryProject && entry.branch == entryBranch;
}

static void upsertSession(const String &entryStatus, const String &entryAgent, const String &entryProject, const String &entryBranch, const String &entryContext, const String &entryFocus, const String &entryTitle) {
  int existing = -1;
  for (int i = 0; i < sessionCount; ++i) {
    if (sameSession(sessions[i], entryAgent, entryProject, entryBranch, entryContext)) {
      existing = i;
      break;
    }
  }

  SessionEntry next = {entryStatus, entryAgent, entryProject, entryBranch, entryContext, entryFocus, entryTitle};
  int last = min(sessionCount, SESSION_LIMIT - 1);
  if (existing >= 0) {
    for (int i = existing; i > 0; --i) {
      sessions[i] = sessions[i - 1];
    }
  } else {
    for (int i = last; i > 0; --i) {
      sessions[i] = sessions[i - 1];
    }
    if (sessionCount < SESSION_LIMIT) {
      sessionCount++;
    }
  }

  sessions[0] = next;
  sessionOffset = 0;
}

static void historyTone(bool moved) {
  if (muted) return;
  tone(BUZZER, moved ? 1397 : 440, moved ? 35 : 55);
}

static bool moveSessionHistory(int direction) {
  if (sessionCount <= 0) {
    return false;
  }

  int nextOffset = sessionOffset + direction;
  if (nextOffset < 0 || nextOffset >= sessionCount) {
    historyTone(false);
    return true;
  }

  showSession(nextOffset);
  historyTone(true);
  BUDDY_SERIAL.printf(
      "buddy: session %d/%d %s %s %s %s\n",
      sessionOffset + 1,
      sessionCount,
      state.c_str(),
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
    return moveSessionHistory(1);
  }
  if (gesture == GESTURE_SWIPE_RIGHT) {
    return moveSessionHistory(-1);
  }

  if (abs(dx) >= TOUCH_SWIPE_MIN_PX && abs(dx) > abs(dy)) {
    return moveSessionHistory(dx < 0 ? 1 : -1);
  }

  return false;
}

#if BUDDY_ENABLE_BLE
class BuddyBleServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer *) override {
    bleConnected = true;
  }

  void onDisconnect(BLEServer *) override {
    bleConnected = false;
  }
};

class BuddyBleRxCallbacks : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic *characteristic) override {
    if (!bleRxQueue) {
      return;
    }

    String value = characteristic->getValue();
    for (size_t i = 0; i < value.length(); ++i) {
      char ch = value[i];
      xQueueSend(bleRxQueue, &ch, 0);
    }
  }
};

static void notifyBleLine(const String &output) {
  if (!bleConnected || !bleTxCharacteristic) {
    return;
  }

  String wire = output + "\n";
  const uint8_t *bytes = reinterpret_cast<const uint8_t *>(wire.c_str());
  size_t length = wire.length();
  size_t offset = 0;

  while (offset < length) {
    size_t chunk = min(BLE_UART_CHUNK, length - offset);
    bleTxCharacteristic->setValue(bytes + offset, chunk);
    bleTxCharacteristic->notify();
    offset += chunk;
    delay(6);
  }
}

static void startBle() {
  bleRxQueue = xQueueCreate(768, sizeof(char));
  if (!bleRxQueue) {
    BUDDY_SERIAL.println("buddy: BLE queue unavailable");
    return;
  }

  if (!BLEDevice::init(BLE_DEVICE_NAME)) {
    BUDDY_SERIAL.println("buddy: BLE init failed");
    return;
  }

  BLEDevice::setMTU(185);
  bleServer = BLEDevice::createServer();
  bleServer->setCallbacks(new BuddyBleServerCallbacks());

  BLEService *service = bleServer->createService(BLE_SERVICE_UUID);
  bleTxCharacteristic = service->createCharacteristic(BLE_TX_UUID, BLECharacteristic::PROPERTY_NOTIFY);
#if defined(CONFIG_BLUEDROID_ENABLED)
  bleTxCharacteristic->addDescriptor(new BLE2902());
#endif

  BLECharacteristic *rxCharacteristic = service->createCharacteristic(
      BLE_RX_UUID,
      BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  rxCharacteristic->setCallbacks(new BuddyBleRxCallbacks());

  service->start();
  BLEAdvertising *advertising = BLEDevice::getAdvertising();
  advertising->addServiceUUID(BLE_SERVICE_UUID);
  advertising->setScanResponse(true);
  advertising->setMinPreferred(0x06);
  advertising->setMaxPreferred(0x12);
  BLEDevice::startAdvertising();
  BUDDY_SERIAL.println("buddy: BLE advertising Buddy");
}

static void maintainBleConnection() {
  if (!bleConnected && bleWasConnected) {
    delay(50);
    if (bleServer) {
      bleServer->startAdvertising();
    }
    bleWasConnected = false;
    BUDDY_SERIAL.println("buddy: BLE disconnected");
    BUDDY_SERIAL.flush();
  }

  if (bleConnected && !bleWasConnected) {
    bleWasConnected = true;
    BUDDY_SERIAL.println("buddy: BLE connected");
    BUDDY_SERIAL.flush();
  }
}
#endif

static void emitHostLine(const String &output) {
  BUDDY_SERIAL.println(output);
  BUDDY_SERIAL.flush();
#if BUDDY_ENABLE_BLE
  notifyBleLine(output);
#endif
}

static void focusCurrentSession() {
  touchFeedback();
  if (!muted) {
    tone(BUZZER, 1976, 60);
    delay(70);
    noTone(BUZZER);
  }
  emitHostLine(String("focus ") + state + "|" + focusPayload);
}

static bool handleSessionTap(int16_t x, int16_t y) {
  if (sessionCount <= 0) {
    BUDDY_SERIAL.printf("buddy: touch ignored %s %d %d\n", state.c_str(), x, y);
    BUDDY_SERIAL.flush();
    return true;
  }

  if (isDoneNavZone(y)) {
    if (x < DONE_NAV_MID) {
      // Left "<" → previous entry (back toward 1/N, the newest)
      return moveSessionHistory(-1);
    }
    // Right ">" → next entry (advance 1 → 2 → 3, toward older)
    return moveSessionHistory(1);
  }

  focusCurrentSession();
  return true;
}

static void signalState(String newState, String label) {
  String nextAgent;
  String nextProject;
  String nextBranch;
  String nextContextId;
  String nextTitle;
  parseLabel(label, nextAgent, nextProject, nextBranch, nextContextId, nextTitle);

  String nextFocusPayload = structuredPayload(nextAgent, nextProject, nextBranch, nextContextId);

  state = newState;
  agent = nextAgent;
  projectFolder = nextProject;
  branchName = nextBranch;
  screenTitle = nextTitle.length() ? nextTitle : defaultTitleFor(newState, nextProject);
  focusPayload = nextFocusPayload;

  if (isHerdrProvider(agent) || isClaudeCodeProvider(agent) || isCodexProvider(agent) || isClaudeProvider(agent) || isPiProvider(agent)) {
    upsertSession(state, agent, projectFolder, branchName, nextContextId, focusPayload, screenTitle);
    showSession(0);
  } else {
    render(state, agent, projectFolder, branchName, screenTitle);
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
  if (sessionCount > 0) {
    showSession(sessionOffset);
  } else {
    render(state, agent, projectFolder, branchName, screenTitle);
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
      if (!touchHandled && sessionCount > 0) {
        touchHandled = handleSwipeGesture(0, dx, dy, touchStartY);
      }

      bool tap = !touchHandled &&
                 abs(dx) <= TOUCH_TAP_MAX_MOVE_PX &&
                 abs(dy) <= TOUCH_TAP_MAX_MOVE_PX &&
                 now - touchStartMs <= TOUCH_TAP_MAX_MS;

      if (tap && now - lastTouchMs >= TOUCH_TAP_DEBOUNCE_MS) {
        lastTouchMs = now;

        handleSessionTap(touchLastX, touchLastY);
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

  if (!touchHandled && sessionCount > 0) {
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
  } else if (command == "approval" || command == "approve" || command == "waiting" ||
             command == "wait" || command == "needs-approval" || command == "needs_approval") {
    signalState("approval", label);
  } else if (command == "question" || command == "ask" || command == "input") {
    signalState("question", label);
  } else if (command == "error" || command == "fail" || command == "failed") {
    signalState("error", label);
  } else if (command == "ping" || command == "test") {
    signalState("ping", label);
  } else if (command == "idle" || command == "ready") {
    signalState("idle", label.length() ? label : "BUDDY");
  } else if (command == "clear" || command == "reset") {
    sessionCount = 0;
    sessionOffset = 0;
    signalState("idle", "BUDDY");
    BUDDY_SERIAL.println("buddy: cleared");
  } else {
    BUDDY_SERIAL.printf("buddy: unknown command %s\n", command.c_str());
  }

  BUDDY_SERIAL.flush();
}

static void handleTransportChar(char ch, String &input) {
  if (ch == '\n' || ch == '\r') {
    handleLine(input);
    input = "";
  } else if (isPrintable(ch)) {
    input += ch;
    if (input.length() > 384) {
      input.remove(0, input.length() - 384);
    }
  }
}

static void pollBleInput() {
#if BUDDY_ENABLE_BLE
  if (!bleRxQueue) {
    return;
  }

  char ch;
  while (xQueueReceive(bleRxQueue, &ch, 0) == pdTRUE) {
    handleTransportChar(ch, bleLine);
  }
#endif
}

static void animateStatusIndicator() {
  if (openingToast || millis() - lastIndicator < 125) {
    return;
  }

  lastIndicator = millis();
  indicatorFrame = (indicatorFrame + 1) % 6;
  String headline;
  Palette palette = statePalette(state, agent, headline);
  if (currentIndicatorX > 0 && currentIndicatorY > 0) {
    drawBannerIndicator(state, palette);
  }
}

void setup() {
  holdPower();
  bootDiagnostic();
  BUDDY_SERIAL.begin(115200);
#if BUDDY_ENABLE_BLE
  startBle();
#endif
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
    handleTransportChar(ch, line);
  }

  pollBleInput();
#if BUDDY_ENABLE_BLE
  maintainBleConnection();
#endif
  handleTouch();
  clearOpeningToast();
  animateStatusIndicator();
  delay(20);
}
