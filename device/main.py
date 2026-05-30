from machine import Pin, PWM, SPI
import gc
import select
import sys
import time


WIDTH = 240
HEIGHT = 280
X_OFFSET = 0
Y_OFFSET = 20

LCD_DC = 4
LCD_CS = 5
LCD_CLK = 6
LCD_DIN = 7
LCD_RST = 8
LCD_BL = 15
SYS_EN_OLD = 35
SYS_OUT = 40
SYS_EN = 41
BUZZER = 42


BLACK = 0x0000
WHITE = 0xFFFF
NAVY = 0x018C
CYAN = 0x07FF
GREEN = 0x07E0
AMBER = 0xFDA0
RED = 0xF800
PINK = 0xF81F


# The Waveshare board uses a soft power latch. Assert this before doing
# display work, or the board can turn itself off after reset. Older board
# revisions use GPIO35 for SYS_EN; newer boards use GPIO41.
POWER_HOLD_OLD = Pin(SYS_EN_OLD, Pin.OUT, value=1)
POWER_HOLD = Pin(SYS_EN, Pin.OUT, value=1)
POWER_BUTTON = Pin(SYS_OUT, Pin.IN, Pin.PULL_UP)


FONT = {
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
    "!": ["00100", "00100", "00100", "00100", "00100", "00000", "00100"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "?": ["01110", "10001", "00001", "00010", "00100", "00000", "00100"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "10000", "11110", "00001", "00001", "11110"],
    "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "10101", "01010"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
}


def color565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


class ST7789:
    def __init__(self):
        self.dc = Pin(LCD_DC, Pin.OUT, value=0)
        self.cs = Pin(LCD_CS, Pin.OUT, value=1)
        self.rst = Pin(LCD_RST, Pin.OUT, value=1)
        self.bl = Pin(LCD_BL, Pin.OUT, value=1)
        try:
            self.spi = SPI(
                2,
                baudrate=40_000_000,
                polarity=0,
                phase=0,
                sck=Pin(LCD_CLK),
                mosi=Pin(LCD_DIN),
            )
        except Exception:
            self.spi = SPI(
                1,
                baudrate=40_000_000,
                polarity=0,
                phase=0,
                sck=Pin(LCD_CLK),
                mosi=Pin(LCD_DIN),
            )
        self.init()

    def cmd(self, command, data=None):
        self.dc(0)
        self.cs(0)
        self.spi.write(bytes([command]))
        self.cs(1)
        if data is not None:
            self.data(data)

    def data(self, data):
        self.dc(1)
        self.cs(0)
        self.spi.write(data)
        self.cs(1)

    def init(self):
        self.bl(1)
        self.rst(0)
        time.sleep_ms(40)
        self.rst(1)
        time.sleep_ms(120)
        self.cmd(0x01)
        time.sleep_ms(150)
        self.cmd(0x11)
        time.sleep_ms(120)
        self.cmd(0x3A, b"\x55")
        self.cmd(0x36, b"\x00")
        self.cmd(0x21)
        self.cmd(0x13)
        self.cmd(0x29)
        time.sleep_ms(20)

    def window(self, x0, y0, x1, y1):
        x0 += X_OFFSET
        x1 += X_OFFSET
        y0 += Y_OFFSET
        y1 += Y_OFFSET
        self.cmd(0x2A, bytes([x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF]))
        self.cmd(0x2B, bytes([y0 >> 8, y0 & 0xFF, y1 >> 8, y1 & 0xFF]))
        self.cmd(0x2C)

    def fill_rect(self, x, y, w, h, color):
        if w <= 0 or h <= 0:
            return
        if x < 0:
            w += x
            x = 0
        if y < 0:
            h += y
            y = 0
        if x + w > WIDTH:
            w = WIDTH - x
        if y + h > HEIGHT:
            h = HEIGHT - y
        if w <= 0 or h <= 0:
            return

        self.window(x, y, x + w - 1, y + h - 1)
        pair = bytes([color >> 8, color & 0xFF])
        chunk_pixels = min(w * h, 512)
        chunk = pair * chunk_pixels
        remaining = w * h
        self.dc(1)
        self.cs(0)
        while remaining:
            n = min(remaining, chunk_pixels)
            if n == chunk_pixels:
                self.spi.write(chunk)
            else:
                self.spi.write(pair * n)
            remaining -= n
        self.cs(1)

    def fill(self, color):
        self.fill_rect(0, 0, WIDTH, HEIGHT, color)

    def char(self, ch, x, y, scale, color):
        glyph = FONT.get(ch, FONT["?"])
        for row, bits in enumerate(glyph):
            yy = y + row * scale
            for col, bit in enumerate(bits):
                if bit == "1":
                    self.fill_rect(x + col * scale, yy, scale, scale, color)

    def text(self, text, x, y, scale, color):
        text = text.upper()
        for i, ch in enumerate(text):
            self.char(ch, x + i * 6 * scale, y, scale, color)

    def centered(self, text, y, max_scale, color):
        text = clean_label(text, 22)
        scale = max_scale
        while scale > 1 and len(text) * 6 * scale > WIDTH - 14:
            scale -= 1
        x = max(0, (WIDTH - len(text) * 6 * scale) // 2)
        self.text(text, x, y, scale, color)


def clean_label(text, limit=16):
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_.:?!"
    out = ""
    for ch in str(text).upper():
        out += ch if ch in allowed else " "
    out = " ".join(out.split())
    return (out or "AGENT")[:limit]


lcd = ST7789()
buzzer_pin = Pin(BUZZER, Pin.OUT, value=0)
muted = False
state = "idle"
agent = "BUDDY"
busy_pos = 0
last_anim = time.ticks_ms()


THEME = {
    "idle": (NAVY, WHITE, CYAN, "READY"),
    "busy": (AMBER, BLACK, color565(255, 255, 255), "WORKING"),
    "done": (GREEN, BLACK, WHITE, "DONE"),
    "error": (RED, WHITE, PINK, "ERROR"),
    "ping": (CYAN, BLACK, WHITE, "PING"),
}


def chirp(pattern):
    if muted:
        return
    pwm = PWM(buzzer_pin)
    try:
        for freq, ms in pattern:
            if freq:
                pwm.freq(freq)
                pwm.duty_u16(22000)
            else:
                pwm.duty_u16(0)
            time.sleep_ms(ms)
    finally:
        pwm.duty_u16(0)
        pwm.deinit()
        buzzer_pin(0)


def render(new_state, label):
    bg, fg, accent, headline = THEME.get(new_state, THEME["idle"])
    lcd.fill(bg)
    lcd.fill_rect(0, 0, WIDTH, 12, accent)
    lcd.fill_rect(0, HEIGHT - 12, WIDTH, 12, accent)
    lcd.centered(headline, 72, 6, fg)
    lcd.centered(clean_label(label), 166, 4, fg)
    if new_state == "idle":
        lcd.centered("USB SERIAL", 226, 2, fg)
    gc.collect()


def signal(new_state, label):
    global state, agent, busy_pos
    state = new_state
    agent = clean_label(label)
    busy_pos = 0
    render(state, agent)
    if state == "done":
        chirp([(1568, 80), (0, 35), (2093, 120)])
    elif state == "error":
        chirp([(220, 160), (0, 60), (220, 220)])
    elif state == "busy":
        chirp([(880, 60)])
    elif state == "ping":
        chirp([(1319, 70), (0, 25), (1760, 70)])


def animate_busy():
    global busy_pos, last_anim
    if state != "busy":
        return
    now = time.ticks_ms()
    if time.ticks_diff(now, last_anim) < 180:
        return
    last_anim = now
    bg, _, accent, _ = THEME["busy"]
    y = HEIGHT - 28
    lcd.fill_rect(0, y, WIDTH, 8, bg)
    lcd.fill_rect(busy_pos, y, 44, 8, accent)
    if busy_pos + 44 > WIDTH:
        lcd.fill_rect(0, y, busy_pos + 44 - WIDTH, 8, accent)
    busy_pos = (busy_pos + 12) % WIDTH


def input_poller():
    try:
        poller = select.poll()
        poller.register(sys.stdin, select.POLLIN)
        return lambda: bool(poller.poll(0))
    except Exception:
        return lambda: bool(select.select([sys.stdin], [], [], 0)[0])


def handle(line):
    global muted
    parts = line.strip().replace(":", " ").split()
    if not parts:
        return
    command = parts[0].lower()
    label = " ".join(parts[1:]) if len(parts) > 1 else agent
    if command in ("mute", "quiet"):
        muted = True
        print("buddy: muted")
        return
    if command in ("unmute", "sound"):
        muted = False
        print("buddy: sound on")
        return
    if command in ("idle", "ready"):
        signal("idle", label or "BUDDY")
    elif command in ("busy", "start", "working"):
        signal("busy", label or "AGENT")
    elif command in ("done", "finish", "finished", "success", "ok"):
        signal("done", label or "AGENT")
    elif command in ("error", "fail", "failed"):
        signal("error", label or "AGENT")
    elif command in ("ping", "test"):
        signal("ping", label or "BUDDY")
    else:
        print("buddy: unknown command", command)
        return
    print("buddy:", state, agent)


def main():
    ready = input_poller()
    line = ""
    signal("idle", "BUDDY")
    print("buddy: ready")
    while True:
        if ready():
            ch = sys.stdin.read(1)
            if ch in ("\n", "\r"):
                handle(line)
                line = ""
            elif ch:
                line = (line + ch)[-80:]
        animate_busy()
        time.sleep_ms(20)


main()
