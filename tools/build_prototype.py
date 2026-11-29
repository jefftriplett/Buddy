#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Generate a pixel-perfect HTML prototype of the Buddy screen.

Renders to an HTML5 canvas at the device's native 240×280 resolution (then
CSS-scaled 2× for inspection) using:
  * the exact Adafruit / Arduino_GFX 5×7 bitmap font extracted from
    lib/GFX_Library_for_Arduino/src/font/glcdfont.h
  * the actual 48×48 1-bit provider bitmaps used by the firmware
    (PROGMEM arrays in src/provider_logos.h)
  * the same color palettes and layout constants the firmware uses
"""
import base64
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / 'tools' / 'logo_assets'
FONT_H = ROOT / 'lib' / 'GFX_Library_for_Arduino' / 'src' / 'font' / 'glcdfont.h'
LOGOS_H = ROOT / 'src' / 'provider_logos.h'
OUT = ROOT / 'prototypes-b2-final.html'


def extract_glcd_font() -> list[int]:
    """Parse the Adafruit 5×7 font header → flat list of bytes (256 chars × 5 cols)."""
    text = FONT_H.read_text()
    bytes_ = []
    for m in re.finditer(r'0x([0-9A-Fa-f]{2})', text):
        bytes_.append(int(m.group(1), 16))
    assert len(bytes_) == 256 * 5, f"expected 1280 bytes, got {len(bytes_)}"
    return bytes_


def extract_logo(name: str) -> tuple[int, int, list[int]]:
    """Pull a single bitmap from provider_logos.h → (w, h, packed bytes)."""
    text = LOGOS_H.read_text()
    arr_match = re.search(
        rf'{name}_BITMAP\[\]\s*PROGMEM\s*=\s*\{{([^}}]+)\}}',
        text,
        re.DOTALL,
    )
    w_match = re.search(rf'{name}_W\s*=\s*(\d+)', text)
    h_match = re.search(rf'{name}_H\s*=\s*(\d+)', text)
    assert arr_match and w_match and h_match, f"could not find {name} in provider_logos.h"
    bytes_ = [int(b, 16) for b in re.findall(r'0x([0-9A-Fa-f]{2})', arr_match.group(1))]
    return int(w_match.group(1)), int(h_match.group(1)), bytes_


# A simple inline-svg Buddy smiley, rasterized client-side. For the canvas
# render we'd want a real 48×48 1-bit bitmap, so we draw the smiley
# procedurally in JS instead — see the renderer.

FONT_DATA = extract_glcd_font()
OPENAI_W, OPENAI_H, OPENAI_DATA = extract_logo('OPENAI')
CLAUDE_W, CLAUDE_H, CLAUDE_DATA = extract_logo('CLAUDE')
CLAUDE_DETAIL_W, CLAUDE_DETAIL_H, CLAUDE_DETAIL_DATA = extract_logo('CLAUDE_DETAIL')
PI_W, PI_H, PI_DATA = extract_logo('PI')


def js_uint8(name: str, data: list[int]) -> str:
    hex_ = ','.join(f'0x{b:02x}' for b in data)
    return f"const {name} = new Uint8Array([{hex_}]);"


HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Buddy redesign — B2.2 pixel-accurate</title>
<style>
  :root {{
    --doc-bg:#0f1117; --doc-fg:#e7ecf3; --doc-mute:#8b94a4;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; background: var(--doc-bg); color: var(--doc-fg); font: 14px/1.5 -apple-system, BlinkMacSystemFont, sans-serif; }}
  header {{ padding: 48px 48px 24px; }}
  header h1 {{ margin: 0 0 8px; font-size: 26px; font-weight: 600; }}
  header p {{ margin: 0; color: var(--doc-mute); max-width: 820px; }}
  header p + p {{ margin-top: 8px; }}
  .prototype {{ padding: 40px 48px 24px; border-top: 1px solid #1f2530; }}
  .prototype h2 {{ margin: 0 0 18px; font-size: 18px; font-weight: 600; }}
  .screens {{ display: flex; gap: 32px; flex-wrap: wrap; align-items: flex-start; }}
  .screen-wrap {{ display: flex; flex-direction: column; align-items: center; gap: 10px; }}
  .screen-label {{ font-size: 12px; color: var(--doc-mute); font-family: "SF Mono", Menlo, monospace; }}
  /* Native device resolution, displayed 2× for inspection. No antialiasing — every
     CSS pixel maps to one device pixel, just bigger so a human can see them. */
  canvas.screen {{
    width: 480px; height: 560px;
    image-rendering: pixelated;
    image-rendering: -moz-crisp-edges;
    border-radius: 14px;
    display: block;
  }}
  code.snip {{ color:#e7ecf3; background:#1a1f2a; padding: 1px 5px; border-radius: 3px; }}
</style>
</head>
<body>

<header>
  <h1>B2.2 — pixel-accurate <span style="color:var(--doc-mute);font-weight:400;font-size:18px;">(rendered as the ST7789V2 will draw it)</span></h1>
  <p>
    Now drawn to an HTML5 canvas at the native <b>240×280</b> resolution with no antialiasing — every CSS pixel maps to exactly one device pixel. The CSS scales the canvas 2× so each device pixel becomes a 2×2 block, big enough to inspect but otherwise identical to what the ST7789V2 will draw.
  </p>
  <p style="margin-top:8px;">
    Latest tweaks: <b>provider name removed</b> — the logo alone identifies the provider. <b>State text centered horizontally</b> in the banner, with the indicator pinned at the right edge. Logo / centered state / indicator share the banner's vertical centerline at y=28.
  </p>
  <p>
    Font: the actual Adafruit / Arduino_GFX 5×7 bitmap, extracted from <code class="snip">lib/GFX_Library_for_Arduino/src/font/glcdfont.h</code>.
    Provider logos: the same 48×48 1-bit PROGMEM bitmaps the firmware draws (<code class="snip">OPENAI_BITMAP</code>, <code class="snip">CLAUDE_BITMAP</code> + <code class="snip">CLAUDE_DETAIL_BITMAP</code>, <code class="snip">PI_BITMAP</code>).
    Animations driven by <code class="snip">requestAnimationFrame</code> with the same frame-cadence (≈8 Hz) the firmware uses.
  </p>
</header>

<section class="prototype">
  <h2>Active sessions</h2>
  <div class="screens" id="screens-active"></div>
</section>

<section class="prototype">
  <h2>Edge cases — error, idle, long title + long branch</h2>
  <div class="screens" id="screens-edge"></div>
</section>

<footer style="padding: 32px 48px 64px; color: var(--doc-mute); font-size: 13px;">
  Confirm and I'll port to <code class="snip">src/main.cpp</code>.
</footer>

<script>
// ─────────────────────── DEVICE CONSTANTS ───────────────────────
const W = 240, H = 280;
const SCALE = 2;

// Adafruit 5×7 glyphs: 256 chars × 5 columns. Each byte = 8 vertical pixels (LSB top).
{FONT_DATA_JS}

// 48×48 1-bit provider bitmaps, row-major MSB-first (Adafruit drawBitmap layout)
{OPENAI_DATA_JS}
{CLAUDE_DATA_JS}
{CLAUDE_DETAIL_DATA_JS}
{PI_DATA_JS}

// ─────────────────────── PALETTES (match firmware) ───────────────────────
const PALETTES = {{
  codex:  {{ bg: 'rgb(10,14,22)',  fg: 'rgb(232,235,240)', accent: 'rgb(16,163,127)',  panel: 'rgb(22,30,42)',  soft: 'rgb(118,128,144)' }},
  claude: {{ bg: 'rgb(28,22,18)',  fg: 'rgb(245,240,232)', accent: 'rgb(217,119,87)',  panel: 'rgb(42,32,26)',  soft: 'rgb(160,140,120)' }},
  pi:     {{ bg: 'rgb(6,12,30)',   fg: 'rgb(245,248,255)', accent: 'rgb(58,174,247)',  panel: 'rgb(14,22,44)',  soft: 'rgb(110,146,188)' }},
  buddy:  {{ bg: 'rgb(10,16,28)',  fg: 'rgb(240,245,255)', accent: 'rgb(94,234,212)',  panel: 'rgb(22,32,52)',  soft: 'rgb(124,148,176)' }},
}};

const STATE_OVERRIDES = {{
  approval: {{ accent: 'rgb(245,158,11)' }},
  question: {{ accent: 'rgb(99,102,241)' }},
  error:    {{ bg: 'rgb(40,12,20)', fg: 'rgb(255,245,248)', accent: 'rgb(244,63,94)', panel: 'rgb(64,20,32)', soft: 'rgb(252,165,175)' }},
}};

function paletteFor(provider, status) {{
  const base = {{ ...PALETTES[provider] }};
  const override = STATE_OVERRIDES[status] || {{}};
  return {{ ...base, ...override }};
}}

// ─────────────────────── GFX-STYLE RENDERER ───────────────────────
class GFX {{
  constructor(canvas) {{
    canvas.width = W; canvas.height = H;
    this.ctx = canvas.getContext('2d');
    this.ctx.imageSmoothingEnabled = false;
  }}
  fillScreen(c) {{ this.ctx.fillStyle = c; this.ctx.fillRect(0, 0, W, H); }}
  fillRect(x, y, w, h, c) {{ this.ctx.fillStyle = c; this.ctx.fillRect(x, y, w, h); }}
  drawPixel(x, y, c) {{ this.ctx.fillStyle = c; this.ctx.fillRect(x, y, 1, 1); }}
  drawLine(x0, y0, x1, y1, c) {{
    // Bresenham — matches what GFX draws on the device
    const dx = Math.abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
    const dy = -Math.abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
    let err = dx + dy;
    while (true) {{
      this.drawPixel(x0, y0, c);
      if (x0 === x1 && y0 === y1) break;
      const e2 = 2 * err;
      if (e2 >= dy) {{ err += dy; x0 += sx; }}
      if (e2 <= dx) {{ err += dx; y0 += sy; }}
    }}
  }}
  fillCircle(cx, cy, r, c) {{
    // Midpoint algorithm filled, matches Adafruit GFX
    for (let y = -r; y <= r; y++) {{
      for (let x = -r; x <= r; x++) {{
        if (x*x + y*y <= r*r) this.drawPixel(cx + x, cy + y, c);
      }}
    }}
  }}
  drawChar(x, y, ch, color, size = 1) {{
    // Adafruit classic font: 5 columns × 7 rows (LSB-top). Renders into a
    // 5*size × 8*size cell. Each font "pixel" becomes a size×size block.
    const code = ch.charCodeAt(0) & 0xFF;
    const offset = code * 5;
    for (let col = 0; col < 5; col++) {{
      const colBits = FONT[offset + col];
      for (let row = 0; row < 8; row++) {{
        if ((colBits >> row) & 1) {{
          this.fillRect(x + col * size, y + row * size, size, size, color);
        }}
      }}
    }}
  }}
  drawText(x, y, text, color, size = 1) {{
    let cx = x;
    for (const ch of text) {{
      this.drawChar(cx, y, ch, color, size);
      cx += 6 * size; // 5 cols + 1 col spacing
    }}
  }}
  textWidth(text, size = 1) {{ return text.length * 6 * size; }}
  drawTextRight(x, y, text, color, size = 1) {{
    this.drawText(x - this.textWidth(text, size), y, text, color, size);
  }}
  drawBitmap(x, y, bitmap, bw, bh, color) {{
    const rowBytes = Math.ceil(bw / 8);
    for (let row = 0; row < bh; row++) {{
      for (let col = 0; col < bw; col++) {{
        const byte = bitmap[row * rowBytes + Math.floor(col / 8)];
        if (byte & (0x80 >> (col % 8))) {{
          this.drawPixel(x + col, y + row, color);
        }}
      }}
    }}
  }}
  drawChevron(cx, cy, size, direction, color) {{
    // Same shape the firmware draws (drawChevron in main.cpp)
    const tipX = cx + direction * size;
    const armX = cx - direction * size;
    for (let t = -1; t <= 1; t++) {{
      this.drawLine(armX, cy - size + t, tipX, cy + t, color);
      this.drawLine(armX, cy + size + t, tipX, cy + t, color);
    }}
  }}
}}

// ─────────────────────── ANIMATED STATUS INDICATOR ───────────────────────
function drawIndicator(gfx, status, cx, cy, color, accent, soft, frame) {{
  // Mirrors drawStatusIndicatorAt() in src/main.cpp
  if (status === 'busy') {{
    const active = frame % 3;
    for (let i = 0; i < 3; i++) {{
      const x = cx - 8 + i * 8;
      const isActive = i === active;
      gfx.fillCircle(x, cy, isActive ? 3 : 2, isActive ? accent : color);
    }}
    return;
  }}
  if (status === 'done') {{
    const c = frame % 2 ? accent : soft;
    gfx.drawLine(cx - 8, cy + 1, cx - 3, cy + 6, c);
    gfx.drawLine(cx - 3, cy + 6, cx + 8, cy - 7, c);
    gfx.drawLine(cx - 8, cy + 2, cx - 3, cy + 7, c);
    gfx.drawLine(cx - 3, cy + 7, cx + 8, cy - 6, c);
    return;
  }}
  if (status === 'approval') {{
    const c = frame % 2 ? accent : soft;
    gfx.drawLine(cx, cy - 8, cx + 9, cy, c);
    gfx.drawLine(cx + 9, cy, cx, cy + 8, c);
    gfx.drawLine(cx, cy + 8, cx - 9, cy, c);
    gfx.drawLine(cx - 9, cy, cx, cy - 8, c);
    gfx.fillRect(cx - 1, cy - 4, 3, 8, c);
    return;
  }}
  if (status === 'question') {{
    const c = frame % 2 ? accent : soft;
    gfx.drawText(cx - 5, cy - 7, '?', c, 2);
    return;
  }}
  if (status === 'error') {{
    // X cross — pulses accent/soft
    const c = frame % 2 ? accent : soft;
    for (let t = -1; t <= 1; t++) {{
      gfx.drawLine(cx - 7 + t, cy - 7, cx + 7 + t, cy + 7, c);
      gfx.drawLine(cx - 7 + t, cy + 7, cx + 7 + t, cy - 7, c);
    }}
    return;
  }}
  // default: a single accent dot
  gfx.fillCircle(cx, cy, 3, accent);
}}

// ─────────────────────── LOGO DRAWING ───────────────────────
function drawProviderLogo(gfx, provider, cx, cy, palette) {{
  const tlx = cx - 24, tly = cy - 24;
  if (provider === 'codex') {{
    gfx.drawBitmap(tlx, tly, OPENAI_BITMAP, 48, 48, palette.bg);
  }} else if (provider === 'claude') {{
    gfx.drawBitmap(tlx, tly, CLAUDE_BITMAP, 48, 48, palette.bg);
    gfx.drawBitmap(tlx, tly, CLAUDE_DETAIL_BITMAP, 48, 48, palette.accent);
  }} else if (provider === 'pi') {{
    gfx.drawBitmap(tlx, tly, PI_BITMAP, 48, 48, palette.bg);
  }} else {{
    // Buddy: procedural smiley like the firmware does
    gfx.fillCircle(cx, cy, 20, palette.bg);
    gfx.drawChar(cx - 22, cy - 22, ' ', palette.bg); // no-op placeholder
    // Outline ring
    for (let a = 0; a < 360; a += 4) {{
      const rad = a * Math.PI / 180;
      gfx.drawPixel(Math.round(cx + Math.cos(rad) * 20), Math.round(cy + Math.sin(rad) * 20), palette.bg);
    }}
    gfx.fillCircle(cx - 7, cy - 4, 2, palette.bg);
    gfx.fillCircle(cx + 7, cy - 4, 2, palette.bg);
    gfx.drawLine(cx - 7, cy + 5, cx - 2, cy + 9, palette.bg);
    gfx.drawLine(cx - 2, cy + 9, cx + 2, cy + 9, palette.bg);
    gfx.drawLine(cx + 2, cy + 9, cx + 7, cy + 5, palette.bg);
  }}
}}

// ─────────────────────── TEXT WRAP (for the title) ───────────────────────
function wrapText(text, maxCharsPerLine) {{
  // Greedy word-wrap that breaks long single words at maxCharsPerLine boundary.
  const words = text.split(/\s+/);
  const lines = [];
  let cur = '';
  for (const w of words) {{
    if (w.length > maxCharsPerLine) {{
      if (cur) {{ lines.push(cur); cur = ''; }}
      let rest = w;
      while (rest.length > maxCharsPerLine) {{
        lines.push(rest.slice(0, maxCharsPerLine));
        rest = rest.slice(maxCharsPerLine);
      }}
      cur = rest;
      continue;
    }}
    const candidate = cur ? cur + ' ' + w : w;
    if (candidate.length <= maxCharsPerLine) cur = candidate;
    else {{ lines.push(cur); cur = w; }}
  }}
  if (cur) lines.push(cur);
  return lines;
}}

function clampLines(lines, max) {{
  if (lines.length <= max) return lines;
  const clipped = lines.slice(0, max);
  // append ellipsis dots to last line, trim chars if necessary
  let last = clipped[max - 1];
  const ellipsis = '...';
  // The font has \x7F as a horizontal ellipsis (single-char) in Adafruit's classic.
  // Three dots is universally safe though.
  if (last.length + ellipsis.length > 40) {{ // bigger than any line will be
    last = last.slice(0, 40 - ellipsis.length);
  }}
  // We always want to fit on the line; we'll truncate by what the caller passed.
  clipped[max - 1] = last + ellipsis;
  return clipped;
}}

function truncateToWidth(text, maxChars) {{
  if (text.length <= maxChars) return text;
  return text.slice(0, Math.max(0, maxChars - 3)) + '...';
}}

// ─────────────────────── B2.2 LAYOUT ───────────────────────
const LAYOUT = {{
  bannerH: 56,
  navH: 80,
  bodyPadX: 8,
  titleTopPad: 18,     // padding between banner bottom and first title line
  titleMetaGap: 12,    // gap between title block and meta line
  metaBottomPad: 14,   // padding between meta and nav top
  titleSize: 2,        // 12 px char w × 16 px line h
  metaSize: 2,         // bumped from 1 → 2 for readability
  // Banner is split into a vertical text stack and a fixed-position indicator
  // anchored to the right so it sits in the same place across all state lengths
  bannerIndCx: 220,    // fixed right-edge anchor for the animated icon
}};

function drawScreen(gfx, opts, frame) {{
  const {{ provider, status, agent, stateText, title, dir, branch, position, total }} = opts;
  const palette = paletteFor(provider, status);

  // bg
  gfx.fillScreen(palette.bg);

  // ─── Banner (accent fill, 56 px tall) ───
  gfx.fillRect(0, 0, W, LAYOUT.bannerH, palette.accent);
  // Logo: 48×48 vertically centered (top y=4, center y=28 = banner middle).
  // The logo alone identifies the provider — no separate agent label.
  drawProviderLogo(gfx, provider, 4 + 24, LAYOUT.bannerH / 2, palette);

  // State text — horizontally CENTERED, vertically centered with the logo (y=28)
  const stateW = gfx.textWidth(stateText, 2);
  const stateX = Math.floor((W - stateW) / 2);
  const stateY = (LAYOUT.bannerH - 16) / 2; // size 2 = 16 px tall → top y=20, center y=28
  gfx.drawText(stateX, stateY, stateText, palette.bg, 2);

  // Animated indicator pinned at the right edge of the banner → consistent
  // position regardless of state-text length (logo / state / indicator triangle).
  drawIndicator(gfx, status, LAYOUT.bannerIndCx, LAYOUT.bannerH / 2,
                palette.bg, palette.bg, palette.bg, frame);

  // ─── Body (title + meta) ───
  const bodyTop = LAYOUT.bannerH + LAYOUT.titleTopPad;
  const bodyBottom = H - LAYOUT.navH;
  const innerW = W - 2 * LAYOUT.bodyPadX;

  const titleLineH = 8 * LAYOUT.titleSize;
  const titleCharW = 6 * LAYOUT.titleSize;
  const titleMaxCharsPerLine = Math.floor(innerW / titleCharW);

  const metaLineH = 8 * LAYOUT.metaSize;
  const metaCharW = 6 * LAYOUT.metaSize;
  const metaMaxChars = Math.floor(innerW / metaCharW);
  const metaY = bodyBottom - LAYOUT.metaBottomPad - metaLineH;

  // Title gets everything from bodyTop down to (metaY - titleMetaGap)
  const titleAreaH = metaY - LAYOUT.titleMetaGap - bodyTop;
  const titleMaxLines = Math.max(1, Math.floor(titleAreaH / titleLineH));
  let titleLines = wrapText(title, titleMaxCharsPerLine);
  titleLines = clampLines(titleLines, titleMaxLines);
  for (let i = 0; i < titleLines.length; i++) {{
    gfx.drawText(LAYOUT.bodyPadX, bodyTop + i * titleLineH, titleLines[i], palette.fg, LAYOUT.titleSize);
  }}

  // Meta line — size 2, single line, ellipsized to fit
  const metaParts = [];
  if (dir) metaParts.push(dir);
  if (branch) {{ metaParts.push('\x07'); metaParts.push(branch); }} // \x07 = small dot
  const metaFull = metaParts.join('  ');
  const metaText = truncateToWidth(metaFull, metaMaxChars);
  gfx.drawText(LAYOUT.bodyPadX, metaY, metaText, palette.soft, LAYOUT.metaSize);

  // ─── Nav strip (80 px tall, chevrons + counter centered) ───
  const navTop = H - LAYOUT.navH;
  // top hairline divider
  for (let x = 0; x < W; x++) gfx.drawPixel(x, navTop, palette.panel);
  // chevrons at left/right thirds
  const chevronCy = navTop + LAYOUT.navH / 2;
  const canPrev = total > 1 && position > 1;
  const canNext = total > 1 && position < total;
  gfx.drawChevron(48, chevronCy, 12, -1, canPrev ? palette.accent : palette.panel);
  gfx.drawChevron(W - 48, chevronCy, 12, +1, canNext ? palette.accent : palette.panel);
  // central divider
  for (let y = navTop + 14; y < H - 8; y++) gfx.drawPixel(W / 2, y, palette.panel);
  // counter centered between chevrons (size 1)
  if (total > 0) {{
    const counterText = `${{position}}/${{total}}`;
    const cw = gfx.textWidth(counterText, 1);
    const ch = 7;
    // small bg patch so the counter reads cleanly over the divider
    gfx.fillRect(W/2 - cw/2 - 2, chevronCy - 4, cw + 4, ch + 2, palette.bg);
    gfx.drawText(W/2 - cw/2, chevronCy - 3, counterText, palette.soft, 1);
  }}
}}

// ─────────────────────── DRIVE LOOP ───────────────────────
const SCREENS = {{
  active: [
    {{ label: 'claude — done',                provider: 'claude', status: 'done',     agent: 'CLAUDE', stateText: 'DONE',     title: 'Fix login bug in auth middleware',                            dir: 'buddy', branch: 'feature/auth-fix',  position: 1, total: 3 }},
    {{ label: 'codex — busy (dots cycle)',    provider: 'codex',  status: 'busy',     agent: 'CODEX',  stateText: 'WORKING',  title: 'Refactor user service to use new auth flow',                  dir: 'buddy', branch: 'main',              position: 2, total: 3 }},
    {{ label: 'pi — approval (pulses)',       provider: 'pi',     status: 'approval', agent: 'PI',     stateText: 'APPROVAL', title: 'Deploy v2.3.0 to staging',                                    dir: 'buddy', branch: 'release/v2.3',      position: 3, total: 3 }},
    {{ label: 'claude — question (pulses)',   provider: 'claude', status: 'question', agent: 'CLAUDE', stateText: 'QUESTION', title: 'Should the cron run hourly or every 15 minutes?',             dir: 'buddy', branch: 'infra/cron',        position: 4, total: 4 }},
  ],
  edge: [
    {{ label: 'codex — error (X pulses)',     provider: 'codex',  status: 'error',    agent: 'CODEX',  stateText: 'ERROR',    title: 'Migration 0042 failed: column already exists',                dir: 'buddy', branch: 'db/0042',           position: 1, total: 1 }},
    {{ label: 'buddy — ready (idle)',         provider: 'buddy',  status: 'idle',     agent: 'BUDDY',  stateText: 'READY',    title: 'Waiting for an agent',                                        dir: 'USB SERIAL', branch: '',          position: 0, total: 0 }},
    {{ label: 'codex — long title + branch',  provider: 'codex',  status: 'busy',     agent: 'CODEX',  stateText: 'WORKING',  title: 'Refactor user service to use the new authentication flow with PKCE rotation and refresh-token revocation hooks plus migrations', dir: 'buddy', branch: 'feature/auth-pkce-rotation-with-refresh-token-revocation-hooks', position: 2, total: 9 }},
  ],
}};

function makeScreen(parent, opts) {{
  const wrap = document.createElement('div'); wrap.className = 'screen-wrap';
  const canvas = document.createElement('canvas'); canvas.className = 'screen';
  const label = document.createElement('div'); label.className = 'screen-label'; label.textContent = opts.label;
  wrap.appendChild(canvas); wrap.appendChild(label); parent.appendChild(wrap);
  return new GFX(canvas);
}}

const gfxs = [];
for (const [section, items] of Object.entries(SCREENS)) {{
  const parent = document.getElementById('screens-' + section);
  for (const opts of items) {{
    gfxs.push({{ gfx: makeScreen(parent, opts), opts }});
  }}
}}

let startTime = performance.now();
function tick() {{
  const ms = performance.now() - startTime;
  // Indicator advances ~8 frames/sec (same as firmware's animation cadence)
  const frame = Math.floor(ms / 125);
  for (const {{ gfx, opts }} of gfxs) drawScreen(gfx, opts, frame);
  requestAnimationFrame(tick);
}}
tick();
</script>

</body>
</html>
"""


def js_array(name: str, data: list[int]) -> str:
    """Render bytes as a hex Uint8Array initializer, line-wrapped for readability."""
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i+16]
        lines.append('  ' + ', '.join(f'0x{b:02x}' for b in chunk))
    return f"const {name} = new Uint8Array([\n" + ',\n'.join(lines) + '\n]);'


html = HTML.format(
    FONT_DATA_JS=js_array('FONT', FONT_DATA),
    OPENAI_DATA_JS=js_array('OPENAI_BITMAP', OPENAI_DATA),
    CLAUDE_DATA_JS=js_array('CLAUDE_BITMAP', CLAUDE_DATA),
    CLAUDE_DETAIL_DATA_JS=js_array('CLAUDE_DETAIL_BITMAP', CLAUDE_DETAIL_DATA),
    PI_DATA_JS=js_array('PI_BITMAP', PI_DATA),
)

OUT.write_text(html)
print(f"Wrote {OUT} ({len(html)} bytes)")
