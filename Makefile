PORT ?= /dev/cu.usbmodem2101
PY ?= python3
PIO ?= platformio
MICROPYTHON_BIN ?= firmware/ESP32_GENERIC_S3-SPIRAM_OCT-20260406-v1.28.0.bin
FACTORY_BACKUP ?= backups/esp32s3-touch-lcd-1.69-factory-2026-05-29.bin

.PHONY: build flash flash-micropython upload-micropython test busy done error idle clear restore

build:
	$(PIO) run

flash:
	$(PIO) run -t upload --upload-port $(PORT)

flash-micropython:
	$(PY) -m esptool --port $(PORT) erase-flash
	$(PY) -m esptool --port $(PORT) --baud 460800 write-flash 0 $(MICROPYTHON_BIN)

upload-micropython:
	$(PY) -m mpremote connect $(PORT) fs cp device/main.py :/main.py
	$(PY) -m mpremote connect $(PORT) reset

test:
	$(PY) tools/buddy_signal.py --port $(PORT) ping codex

busy:
	$(PY) tools/buddy_signal.py --port $(PORT) busy codex

done:
	$(PY) tools/buddy_signal.py --port $(PORT) done codex

error:
	$(PY) tools/buddy_signal.py --port $(PORT) error codex

idle:
	$(PY) tools/buddy_signal.py --port $(PORT) idle buddy

# Clear all sessions/notifications on the device (auto-detects port, or uses BUDDY_PORT).
clear:
	$(PY) tools/buddy_signal.py clear

restore:
	$(PY) -m esptool --port $(PORT) erase-flash
	$(PY) -m esptool --port $(PORT) --baud 460800 write-flash 0 $(FACTORY_BACKUP)
