#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Convert ASCII PBM (P1) files into Arduino_GFX PROGMEM bitmap arrays."""
import sys
from pathlib import Path


def load_pbm(path: Path):
    lines = []
    for raw in path.read_text().splitlines():
        s = raw.strip()
        if not s or s.startswith('#'):
            continue
        lines.append(s)
    assert lines[0] == 'P1', f'{path}: not an ASCII PBM'
    w, h = map(int, lines[1].split())
    pixels = ' '.join(lines[2:]).split()
    assert len(pixels) == w * h, f'{path}: pixel count mismatch'
    return w, h, [int(p) for p in pixels]


def pack_rows(w, h, pixels):
    row_bytes = (w + 7) // 8
    out = []
    for y in range(h):
        for bx in range(row_bytes):
            byte = 0
            for bit in range(8):
                x = bx * 8 + bit
                if x < w and pixels[y * w + x]:
                    byte |= 1 << (7 - bit)
            out.append(byte)
    return out, row_bytes


def emit(name, w, h, packed):
    lines = []
    lines.append(f'static const uint8_t {name}_BITMAP[] PROGMEM = {{')
    row_bytes = (w + 7) // 8
    for y in range(h):
        row = packed[y * row_bytes : (y + 1) * row_bytes]
        lines.append('    ' + ', '.join(f'0x{b:02X}' for b in row) + ',')
    lines.append('};')
    lines.append(f'static constexpr int {name}_W = {w};')
    lines.append(f'static constexpr int {name}_H = {h};')
    return '\n'.join(lines)


def main(argv):
    assets = [
        ('OPENAI', 'openai.pbm'),
        ('CLAUDE', 'claude.pbm'),
        ('CLAUDE_DETAIL', 'claude_detail.pbm'),
        ('PI', 'pi.pbm'),
    ]
    root = Path(__file__).parent / 'logo_assets'
    chunks = []
    for name, fname in assets:
        w, h, px = load_pbm(root / fname)
        packed, _ = pack_rows(w, h, px)
        chunks.append(emit(name, w, h, packed))
    print('\n\n'.join(chunks))


if __name__ == '__main__':
    main(sys.argv)
