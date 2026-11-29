# Buddy ESP32 Signal

This folder turns the attached Waveshare ESP32-S3-Touch-LCD-1.69 into a small USB/BLE-controlled signal for local agents and scripts.

## Hardware Found

- USB serial port: usually `/dev/cu.usbmodem101` or another `/dev/cu.usbmodem*`
- Chip: ESP32-S3, native USB Serial/JTAG
- Wireless transport: Bluetooth LE UART-style GATT service named `Buddy`
- MAC: `dc:b4:d9:23:17:94`
- Board app identified the hardware as `ESP32-S3-Touch-LCD-1.69`
- Flash: 16 MB
- Display: ST7789V2, 240x280
- Buzzer: GPIO42
- Backlight: GPIO15
- Power latch: SYS_EN GPIO41 on new boards, GPIO35 on old boards

The original factory image is backed up at:

```sh
backups/esp32s3-touch-lcd-1.69-factory-2026-05-29.bin
```

## Commands

Once flashed, send status over USB serial, or over BLE when the BLE bridge is running:

```sh
python3 tools/buddy_signal.py busy codex
python3 tools/buddy_signal.py done codex
python3 tools/buddy_signal.py approval codex
python3 tools/buddy_signal.py question claude
python3 tools/buddy_signal.py error pi
python3 tools/buddy_signal.py ping claude
python3 tools/buddy_signal.py idle
python3 tools/buddy_signal.py clear  # drop all sessions, back to idle (or: make clear)
```

For agent notifications with project context, prefer `buddy_notify.py`:

```sh
python3 tools/buddy_notify.py done --agent codex --cwd "$PWD"
python3 tools/buddy_notify.py approval --agent codex --cwd "$PWD"
python3 tools/buddy_notify.py question --agent claude --cwd "$PWD"
python3 tools/buddy_notify.py error --agent claude --cwd "$PWD"
python3 tools/buddy_notify.py ping --agent pi --cwd "$PWD"
python3 tools/buddy_notify.py busy --agent codex --cwd "$PWD" --title "Refactor auth middleware"
```

That sends a structured payload:

```text
done codex|ProjectFolder|branch-name|focus-key|optional title
```

The optional fourth field is a stable focus key. The optional fifth field is the title Buddy wraps in the main body of the B2 screen. The automation scripts add the focus key so multiple sessions in the same project and branch stay separate on Buddy and tap back to the right Mac session.

Set a port explicitly if needed:

```sh
BUDDY_PORT=/dev/cu.usbmodem101 python3 tools/buddy_notify.py done --agent codex --cwd "$PWD"
```

Force BLE through the local bridge:

```sh
BUDDY_TRANSPORT=ble python3 tools/buddy_notify.py done --agent codex --cwd "$PWD"
python3 tools/buddy_signal.py ping codex --transport ble
```

The default transport is `auto`: if the BLE bridge socket exists, the tools try BLE first; otherwise they use USB serial.

## Automation

Codex Desktop is handled by a LaunchAgent that tails `~/.codex/sessions`. It sends `busy` on `task_started`, `done` on normal `task_complete`, `question` when a completed turn appears to be asking for user input, and `approval` for explicit suggested action requests. Each Codex session log gets its own focus key:

```sh
launchctl print gui/$(id -u)/com.tom.buddy.codex-watch
```

Claude and Pi are handled by a second LaunchAgent that tails their local session JSONL logs. It sends `busy` while tool-use turns are active, `done` for normal final assistant turns, `approval` when a turn asks for permission, `question` for final assistant turns that appear to ask for user input, and `error` for failed/aborted Pi turns. When a Ghostty wrapper started the agent, the watcher reuses that terminal's focus key:

```sh
launchctl print gui/$(id -u)/com.tom.buddy.agent-watch
```

Touch-to-focus is handled by a third LaunchAgent that listens for `focus ...` events from the ESP32 touchscreen:

```sh
launchctl print gui/$(id -u)/com.tom.buddy.touch-bridge
```

Wireless BLE mode uses `buddy_ble_bridge.py` instead. It keeps one persistent BLE connection to Buddy, exposes a local Unix socket for `buddy_notify.py`, and handles `focus ...` notifications from taps:

```sh
launchctl print gui/$(id -u)/com.tom.buddy.ble-bridge
```

Run either the serial touch bridge or the BLE bridge for tap-to-focus. Running both while USB is attached can focus the same session twice, because Buddy emits tap events on both transports.

Copies of the LaunchAgent definitions are kept in `launchd/`; the active copies live in `~/Library/LaunchAgents/`.

When Buddy is showing `DONE`, tap the display to activate the matching Mac app:

- Codex Desktop turns activate `Codex`.
- Ghostty-launched `codex`, `claude`, and `pi` sessions activate `Ghostty`.
- The terminal wrapper records the active Ghostty window/tab/terminal ids when an agent starts, so the bridge can select the exact tab on completion. It also keeps the Ghostty title useful as a fallback.

Buddy keeps the last 25 Codex, Claude, and Pi sessions on the device, not just completed turns. A session can be `WORKING`, `DONE`, `APPROVAL`, `QUESTION`, or `ERROR`. Everything above the bottom control strip opens the session currently shown. The bottom strip is a tall two-zone target for finger-friendly navigation: left half is `<`, right half is `>`. Horizontal swipes only count when they start in that bottom strip. The `1 / 25` style marker shows where you are.

The display uses provider-themed palettes and static firmware-drawn marks:

- `codex`, `openai`, or `gpt`: OpenAI-inspired light neutral surface, monochrome Blossom-like geometry, and green action accents.
- `claude` or `anthropic`: Anthropic/Claude-style warm ivory, near-black, and terracotta.
- `pi` or `raspberry`: Pi terminal-style dark surface, cyan accents, and the block mark from the Pi press kit.
- Anything else: Buddy cyan on dark.

The `OPENING MAC` banner after a tap is a short toast; it returns to the selected session automatically.

Buddy is quiet by default. Send `unmute` manually if you want sounds for a debugging session.

macOS can activate apps without extra permission. Ghostty tab selection uses Ghostty's scripting API. Raising an exact Codex window through System Events still needs Accessibility permission for `/usr/bin/osascript` in System Settings -> Privacy & Security -> Accessibility.

Ghostty shells source `~/.config/buddy/agent-hooks.zsh`. The hook wraps:

- `codex`: sends `busy` on start; the Codex watcher sends `done`, `approval`, `question`, or `error` per observed turn.
- `claude`: sends `busy` on start; the agent watcher sends `busy`, `done`, `approval`, or `question` per observed turn, and the wrapper still sends `error` on failed process exit.
- `pi`: sends `busy` on start; the agent watcher sends `busy`, `done`, `approval`, `question`, or `error` per observed turn, and the wrapper still sends `error` on failed process exit.

Disable the shell hooks for one command with:

```sh
BUDDY_DISABLE=1 claude
```

## Manual Hook Shape

Wrap a long job like this:

```sh
python3 tools/buddy_notify.py busy --agent codex --cwd "$PWD"
if your_long_command_here; then
  python3 tools/buddy_notify.py done --agent codex --cwd "$PWD"
else
  python3 tools/buddy_notify.py error --agent codex --cwd "$PWD"
fi
```

## Development

The working firmware is native Arduino/PlatformIO, because the Waveshare power latch needs to be asserted early during boot.

Use a virtualenv with:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
```

The BLE bridge depends on `bleak`. On macOS, CoreBluetooth also needs a small app wrapper with a Bluetooth usage description; otherwise command-line Python can abort before macOS shows the permission prompt.

Build and flash the native firmware:

```sh
make PIO=.venv/bin/platformio build
make PIO=.venv/bin/platformio PORT=/dev/cu.usbmodem101 flash
```

Start the BLE bridge manually for testing:

```sh
python3 tools/install_ble_app.py
open -W -n -a /Users/tom/Applications/BuddyBLE.app --args --scan
tail -f ~/.local/state/buddy/ble-bridge.log
```

Install the BLE LaunchAgent:

```sh
cp launchd/com.tom.buddy.ble-bridge.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.tom.buddy.ble-bridge.plist
```

If the touch bridge is holding the serial device while you flash, stop it first:

```sh
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.tom.buddy.touch-bridge.plist
```

If the board is not already running a healthy firmware, enter forced download mode before flashing:

1. Unplug USB.
2. Hold `BOOT`.
3. Plug USB back in.
4. Hold `PWR/Key2` until flashing starts.
5. Release `BOOT`; keep `PWR/Key2` held until the upload finishes.

The old MicroPython experiment is left in `device/main.py`, but native firmware in `src/main.cpp` is the reliable path for this board.

Flash MicroPython manually, only if needed:

```sh
make PY=.venv/bin/python PORT=/dev/cu.usbmodem101 flash-micropython
make PY=.venv/bin/python PORT=/dev/cu.usbmodem101 upload-micropython
```

Restore the original factory firmware:

```sh
make PY=.venv/bin/python PORT=/dev/cu.usbmodem101 restore
```
