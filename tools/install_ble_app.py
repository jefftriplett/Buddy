#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Create a tiny macOS app wrapper so CoreBluetooth grants Buddy BLE access."""

from __future__ import annotations

import argparse
import os
import plistlib
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_APP = Path.home() / "Applications" / "BuddyBLE.app"


def write_app(app_path: Path) -> Path:
    contents = app_path / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)

    executable = macos / "BuddyBLE"
    info = contents / "Info.plist"

    plist = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "BuddyBLE",
        "CFBundleIdentifier": "com.tom.buddy.ble-bridge",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "BuddyBLE",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSUIElement": True,
        "NSBluetoothAlwaysUsageDescription": "Buddy uses Bluetooth to communicate with the ESP32 signal display.",
        "NSBluetoothPeripheralUsageDescription": "Buddy uses Bluetooth to communicate with the ESP32 signal display.",
    }
    info.write_bytes(plistlib.dumps(plist))

    log_dir = Path.home() / ".local" / "state" / "buddy"
    script = f"""#!/bin/zsh
mkdir -p {log_dir}
cd {PROJECT_ROOT}
exec {PROJECT_ROOT / ".venv/bin/python"} {PROJECT_ROOT / "tools/buddy_ble_bridge.py"} "$@" >> {log_dir / "ble-bridge.log"} 2>> {log_dir / "ble-bridge.err"}
"""
    executable.write_text(script)
    executable.chmod(0o755)
    return executable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=DEFAULT_APP)
    args = parser.parse_args()

    executable = write_app(args.app.expanduser())
    print(executable)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
