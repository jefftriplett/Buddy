#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "bleak",
# ]
# ///
"""Keep a persistent BLE link to Buddy and bridge it to local scripts."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from buddy_touch_bridge import DEFAULT_CONTEXT_STATE, focus_event, parse_focus


DEFAULT_SOCKET = Path.home() / ".local" / "state" / "buddy" / "ble-bridge.sock"
DEFAULT_SERVICE_UUID = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
DEFAULT_RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
DEFAULT_TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
DEFAULT_DEVICE_NAME = "Buddy"
DEFAULT_CHUNK_SIZE = 20


def log(message: str) -> None:
    print(f"buddy-ble: {message}", flush=True)


def normalized_uuid(value: str) -> str:
    return value.strip().lower()


def load_bleak() -> tuple[Any, Any]:
    try:
        from bleak import BleakClient, BleakScanner  # type: ignore
    except ImportError as exc:
        raise SystemExit(
            "buddy-ble: bleak is required. Install with: python3 -m pip install -r requirements.txt"
        ) from exc
    return BleakClient, BleakScanner


def device_label(device: Any, advertisement: Any | None = None) -> str:
    local_name = getattr(advertisement, "local_name", "") if advertisement is not None else ""
    name = local_name or getattr(device, "name", "") or ""
    address = getattr(device, "address", "") or ""
    return f"{name or 'unnamed'} [{address}]"


def device_matches(device: Any, advertisement: Any | None, args: argparse.Namespace) -> bool:
    service_uuid = normalized_uuid(args.service_uuid)
    service_uuids = getattr(advertisement, "service_uuids", []) if advertisement is not None else []
    advertised_services = {normalized_uuid(value) for value in service_uuids or []}
    name = (getattr(advertisement, "local_name", "") if advertisement is not None else "") or getattr(device, "name", "") or ""

    return service_uuid in advertised_services or name == args.name or name.startswith(f"{args.name}-")


async def find_buddy_device(args: argparse.Namespace) -> Any | None:
    _, BleakScanner = load_bleak()

    if args.address:
        finder = getattr(BleakScanner, "find_device_by_address", None)
        if finder is not None:
            return await finder(args.address, timeout=args.scan_timeout)

    finder = getattr(BleakScanner, "find_device_by_filter", None)
    if finder is not None:
        return await finder(lambda device, adv: device_matches(device, adv, args), timeout=args.scan_timeout)

    try:
        discovered = await BleakScanner.discover(timeout=args.scan_timeout, return_adv=True)
    except TypeError:
        discovered = await BleakScanner.discover(timeout=args.scan_timeout)

    if isinstance(discovered, dict):
        for device, advertisement in discovered.values():
            if args.address and getattr(device, "address", "") != args.address:
                continue
            if device_matches(device, advertisement, args):
                return device
        return None

    for device in discovered:
        if args.address and getattr(device, "address", "") != args.address:
            continue
        if device_matches(device, None, args):
            return device
    return None


class BuddyBleBridge:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.client: Any | None = None
        self.write_lock = asyncio.Lock()
        self.notify_buffer = ""

    @property
    def connected(self) -> bool:
        client = self.client
        return bool(client is not None and getattr(client, "is_connected", False))

    async def send_line(self, line: str) -> None:
        clean = line.strip()
        if not clean:
            return
        client = self.client
        if client is None or not getattr(client, "is_connected", False):
            raise RuntimeError("Buddy BLE is not connected")

        payload = (clean + "\n").encode("utf-8")
        async with self.write_lock:
            for offset in range(0, len(payload), self.args.chunk_size):
                chunk = payload[offset : offset + self.args.chunk_size]
                try:
                    await client.write_gatt_char(self.args.rx_uuid, chunk, response=False)
                except Exception:
                    await client.write_gatt_char(self.args.rx_uuid, chunk, response=True)

    def on_notify(self, _: Any, data: bytearray | bytes | memoryview) -> None:
        self.notify_buffer += bytes(data).decode("utf-8", "replace")

        while "\n" in self.notify_buffer:
            line, self.notify_buffer = self.notify_buffer.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            if self.args.debug:
                log(f"ble {line}")
            event = parse_focus(line)
            if event:
                asyncio.create_task(
                    asyncio.to_thread(focus_event, event, self.args.context_state.expanduser())
                )


async def handle_local_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    bridge: BuddyBleBridge,
) -> None:
    try:
        raw = await reader.read(4096)
        text = raw.decode("utf-8", "replace")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for line in lines:
            await bridge.send_line(line)
        writer.write(b"OK\n")
    except Exception as exc:
        writer.write(f"ERR {exc}\n".encode("utf-8", "replace"))
    finally:
        try:
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def serve_local_socket(args: argparse.Namespace, bridge: BuddyBleBridge) -> None:
    socket_path = args.socket.expanduser()
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        socket_path.unlink()
    except FileNotFoundError:
        pass

    server = await asyncio.start_unix_server(
        lambda reader, writer: handle_local_client(reader, writer, bridge),
        path=socket_path,
    )
    os.chmod(socket_path, 0o600)
    log(f"local socket {socket_path}")

    try:
        async with server:
            await server.serve_forever()
    finally:
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass


async def run_ble(args: argparse.Namespace, bridge: BuddyBleBridge) -> None:
    BleakClient, _ = load_bleak()
    loop = asyncio.get_running_loop()

    while True:
        device = await find_buddy_device(args)
        if device is None:
            log(f"waiting for {args.name} BLE advertisement")
            await asyncio.sleep(args.retry_delay)
            continue

        disconnected = asyncio.Event()

        def on_disconnect(_: Any) -> None:
            log("BLE disconnected")
            loop.call_soon_threadsafe(disconnected.set)

        try:
            log(f"connecting to {device_label(device)}")
            async with BleakClient(
                device,
                disconnected_callback=on_disconnect,
                timeout=args.connect_timeout,
            ) as client:
                bridge.client = client
                await client.start_notify(args.tx_uuid, bridge.on_notify)
                log("BLE connected")
                await disconnected.wait()
        except Exception as exc:
            log(f"BLE connection failed: {exc}")
        finally:
            bridge.client = None

        await asyncio.sleep(args.retry_delay)


async def scan_once(args: argparse.Namespace) -> int:
    _, BleakScanner = load_bleak()
    try:
        discovered = await BleakScanner.discover(timeout=args.scan_timeout, return_adv=True)
    except TypeError:
        discovered = await BleakScanner.discover(timeout=args.scan_timeout)

    if isinstance(discovered, dict):
        for device, advertisement in discovered.values():
            marker = "*" if device_matches(device, advertisement, args) else " "
            print(f"{marker} {device_label(device, advertisement)}")
    else:
        for device in discovered:
            marker = "*" if device_matches(device, None, args) else " "
            print(f"{marker} {device_label(device)}")
    return 0


async def run(args: argparse.Namespace) -> int:
    if args.scan:
        return await scan_once(args)

    bridge = BuddyBleBridge(args)
    socket_task = asyncio.create_task(serve_local_socket(args, bridge))
    ble_task = asyncio.create_task(run_ble(args, bridge))

    done, pending = await asyncio.wait(
        {socket_task, ble_task},
        return_when=asyncio.FIRST_EXCEPTION,
    )

    for task in pending:
        task.cancel()
    for task in done:
        task.result()
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    parser.add_argument("--context-state", type=Path, default=DEFAULT_CONTEXT_STATE)
    parser.add_argument("--name", default=os.environ.get("BUDDY_BLE_NAME", DEFAULT_DEVICE_NAME))
    parser.add_argument("--address", default=os.environ.get("BUDDY_BLE_ADDRESS", ""))
    parser.add_argument("--service-uuid", default=os.environ.get("BUDDY_BLE_SERVICE_UUID", DEFAULT_SERVICE_UUID))
    parser.add_argument("--rx-uuid", default=os.environ.get("BUDDY_BLE_RX_UUID", DEFAULT_RX_UUID))
    parser.add_argument("--tx-uuid", default=os.environ.get("BUDDY_BLE_TX_UUID", DEFAULT_TX_UUID))
    parser.add_argument("--chunk-size", type=int, default=int(os.environ.get("BUDDY_BLE_CHUNK_SIZE", DEFAULT_CHUNK_SIZE)))
    parser.add_argument("--scan-timeout", type=float, default=5.0)
    parser.add_argument("--connect-timeout", type=float, default=8.0)
    parser.add_argument("--retry-delay", type=float, default=2.0)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--scan", action="store_true", help="List nearby BLE devices and mark Buddy matches.")
    args = parser.parse_args(argv)

    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
