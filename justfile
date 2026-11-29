set dotenv-load := false

port     := env_var_or_default("BUDDY_PORT", "/dev/cu.usbmodem1101")
pio      := ".venv/bin/platformio"
python   := ".venv/bin/python3"
state    := env_var_or_default("HOME", "") / ".local/state/buddy"
launchd  := justfile_directory() / "launchd"
agents   := justfile_directory() / "launchd"

services := "agent-watch touch-bridge codex-watch hc-watch"
# log-rotate uses StartCalendarInterval, so it is excluded from start/stop loops

# ── default ──────────────────────────────────────────────────────────────────

[private]
default:
    @just --list

# ── Python environment ────────────────────────────────────────────────────────

# Create .venv if it does not exist
venv:
    @[ -d .venv ] || python3 -m venv .venv
    @echo "venv ready"

# Install / update Python dependencies
sync: venv
    {{ python }} -m pip install -q -r requirements.txt
    @echo "dependencies synced"

# ── Firmware ──────────────────────────────────────────────────────────────────

# Build the firmware
build: sync
    {{ pio }} run

# Flash the firmware to the device
flash: sync
    {{ pio }} run -t upload --upload-port {{ port }}

# Clean build artifacts and rebuild
rebuild: sync
    {{ pio }} run -t clean
    {{ pio }} run

# Restore the original factory firmware
restore: sync
    {{ python }} -m esptool --port {{ port }} erase-flash
    {{ python }} -m esptool --port {{ port }} --baud 460800 write-flash 0 backups/esp32s3-touch-lcd-1.69-factory-2026-05-29.bin

# ── Signal shortcuts ──────────────────────────────────────────────────────────

# Send a ping to the device
ping:
    {{ python }} tools/buddy_signal.py ping buddy

# Send busy / done / error / idle signals for quick testing
busy:
    {{ python }} tools/buddy_signal.py busy codex

done:
    {{ python }} tools/buddy_signal.py done codex

error:
    {{ python }} tools/buddy_signal.py error codex

idle:
    {{ python }} tools/buddy_signal.py idle

# Clear all sessions on the device
clear:
    {{ python }} tools/buddy_signal.py clear

# ── LaunchAgent management ────────────────────────────────────────────────────

_uid := `id -u`

# Copy plists and bootstrap all services (idempotent)
install: _install-log-rotate
    #!/usr/bin/env bash
    set -e
    for svc in {{ services }}; do
        plist="{{ launchd }}/com.jeff.buddy.${svc}.plist"
        dest="$HOME/Library/LaunchAgents/com.jeff.buddy.${svc}.plist"
        cp "$plist" "$dest"
        launchctl bootstrap gui/{{ _uid }} "$dest" 2>/dev/null || true
        echo "installed $svc"
    done

[private]
_install-log-rotate:
    #!/usr/bin/env bash
    plist="{{ launchd }}/com.jeff.buddy.log-rotate.plist"
    dest="$HOME/Library/LaunchAgents/com.jeff.buddy.log-rotate.plist"
    cp "$plist" "$dest"
    launchctl bootstrap gui/{{ _uid }} "$dest" 2>/dev/null || true
    echo "installed log-rotate"

# Stop and unregister all services
uninstall:
    #!/usr/bin/env bash
    for svc in {{ services }} log-rotate; do
        dest="$HOME/Library/LaunchAgents/com.jeff.buddy.${svc}.plist"
        launchctl bootout gui/{{ _uid }} "$dest" 2>/dev/null || true
        echo "uninstalled $svc"
    done

# Start all continuous services
start:
    #!/usr/bin/env bash
    for svc in {{ services }}; do
        dest="$HOME/Library/LaunchAgents/com.jeff.buddy.${svc}.plist"
        launchctl bootstrap gui/{{ _uid }} "$dest" 2>/dev/null || true
        echo "started $svc"
    done

# Stop all continuous services
stop:
    #!/usr/bin/env bash
    for svc in {{ services }}; do
        dest="$HOME/Library/LaunchAgents/com.jeff.buddy.${svc}.plist"
        launchctl bootout gui/{{ _uid }} "$dest" 2>/dev/null || true
        echo "stopped $svc"
    done

# Restart all continuous services
restart: stop
    #!/usr/bin/env bash
    sleep 1
    for svc in {{ services }}; do
        dest="$HOME/Library/LaunchAgents/com.jeff.buddy.${svc}.plist"
        launchctl bootstrap gui/{{ _uid }} "$dest" 2>/dev/null || true
        echo "restarted $svc"
    done

# Show the state of all services
status:
    #!/usr/bin/env bash
    for svc in {{ services }} log-rotate; do
        info=$(launchctl print gui/{{ _uid }}/com.jeff.buddy.${svc} 2>/dev/null)
        state=$(echo "$info" | grep -E "^\tstate = " | head -1 | sed 's/.*= //')
        pid=$(echo "$info"   | grep -E "^\tpid = "   | head -1 | awk '{print $3}')
        if [ -z "$state" ]; then
            echo "$svc: not registered"
        elif [ -n "$pid" ]; then
            echo "$svc: $state  pid=$pid"
        else
            echo "$svc: $state"
        fi
    done

# ── Logs ──────────────────────────────────────────────────────────────────────

# Tail all log files
logs:
    tail -f {{ state }}/*.log

# Show sizes of all state files
log-sizes:
    @ls -lh {{ state }}/

# Run log rotation now (dry run — prints what would be rotated)
log-rotate-dry:
    {{ python }} tools/buddy_log_rotate.py --dry-run

# Run log rotation now
log-rotate:
    {{ python }} tools/buddy_log_rotate.py
