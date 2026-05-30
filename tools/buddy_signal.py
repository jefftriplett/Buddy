#!/usr/bin/env python3
"""Send a status command to the Buddy ESP32 signal board."""

from __future__ import annotations

import argparse
import glob
import os
import platform
import sys
import time


DEFAULT_BAUD = 115200
DEFAULT_PATTERNS = (
    "/dev/cu.usbmodem*",
    "/dev/tty.usbmodem*",
    "/dev/ttyACM*",
    "/dev/ttyUSB*",
)


def find_port(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    env_port = os.environ.get("BUDDY_PORT")
    if env_port:
        return env_port
    for pattern in DEFAULT_PATTERNS:
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    raise SystemExit("No Buddy serial port found. Set BUDDY_PORT=/dev/your-port.")


def send_with_pyserial(port: str, baud: int, payload: bytes, timeout: float) -> bool:
    try:
        import serial  # type: ignore
    except ImportError:
        return False

    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = timeout
    ser.write_timeout = timeout
    ser.rtscts = False
    ser.dsrdtr = False
    ser.dtr = False
    ser.rts = False
    ser.open()
    try:
        time.sleep(0.2)
        ser.write(payload)
        ser.flush()
        time.sleep(0.05)
    finally:
        ser.close()
    return True


def send_with_posix(port: str, baud: int, payload: bytes) -> None:
    import termios

    baud_const = getattr(termios, f"B{baud}", termios.B115200)
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = baud_const | termios.CS8 | termios.CLOCAL | termios.CREAD
        attrs[3] = 0
        attrs[4] = baud_const
        attrs[5] = baud_const
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        time.sleep(0.2)
        os.write(fd, payload)
        time.sleep(0.05)
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "status",
        choices=("idle", "busy", "done", "approval", "waiting", "question", "error", "ping", "mute", "unmute"),
        help="Status to show on the Buddy board.",
    )
    parser.add_argument("agent", nargs="*", help="Optional label, such as codex or pi.")
    parser.add_argument("--port", help="Serial port. Defaults to BUDDY_PORT or auto-detect.")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("--timeout", type=float, default=1.0)
    args = parser.parse_args(argv)

    port = find_port(args.port)
    label = " ".join(args.agent).strip()
    line = args.status if not label else f"{args.status} {label}"
    payload = (line + "\n").encode("utf-8")

    prefer_posix = platform.system() == "Darwin" and port.startswith("/dev/cu.")
    if prefer_posix:
        send_with_posix(port, args.baud, payload)
    elif not send_with_pyserial(port, args.baud, payload, args.timeout):
        send_with_posix(port, args.baud, payload)

    print(f"sent to {port}: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
