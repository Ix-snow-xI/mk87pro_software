"""Device connection manager supporting USB (0c45:8047), 2.4G (0c45:fefe), reconnect, and 2.4G sleep."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from src.devices import (
    DeviceProfile,
    find_device_profile,
    get_default_profile,
)
from src.protocol import (
    DeviceInfo,
    FakeHidTransport,
    FullConfigDump,
    HidTransport,
    PacketLogEntry,
    PacketLogger,
    ProtocolClient,
    RealHidTransport,
    classify_async_packet,
    connect_first_responding,
)


class CallbackPacketLogger(PacketLogger):
    """PacketLogger that notifies a UI callback whenever a packet is recorded."""

    def __init__(
        self,
        log_path: Optional[Path] = None,
        on_entry: Optional[Callable[[PacketLogEntry], None]] = None,
    ) -> None:
        super().__init__(log_path=log_path)
        self._on_entry = on_entry

    def record(
        self,
        direction: str,
        data: bytes,
        cmd: Optional[int] = None,
        note: str = "",
    ) -> PacketLogEntry:
        entry = super().record(direction, data, cmd=cmd, note=note)
        if self._on_entry is not None:
            try:
                self._on_entry(entry)
            except Exception:
                pass
        return entry


@dataclass
class ConnectionStatus:
    connected: bool
    sleeping_24g: bool = False
    demo_mode: bool = False
    transport_label: str = "Disconnected"
    vid: int = 0
    pid: int = 0
    packet_size: int = 0
    device_info: Optional[DeviceInfo] = None
    device_profile: Optional[DeviceProfile] = None
    untested_confirmed: bool = False
    last_error: str = ""


class DeviceManager:
    """Owns the active HidTransport + ProtocolClient and handles disconnect/sleep safely."""

    def __init__(self, logger: PacketLogger) -> None:
        self.logger = logger
        self.transport: Optional[HidTransport] = None
        self.client: Optional[ProtocolClient] = None
        self.dry_run: bool = False
        self.status = ConnectionStatus(connected=False)

    def set_dry_run(self, enabled: bool) -> None:
        self.dry_run = enabled
        if self.client is not None:
            self.client.dry_run = enabled

    def disconnect(self, reason: str = "") -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None
        self.client = None
        self.status = ConnectionStatus(
            connected=False,
            sleeping_24g=False,
            demo_mode=False,
            transport_label="Disconnected",
            last_error=reason,
        )

    def connect_hardware(
        self,
        timeout_ms: int = 800,
        retries: int = 1,
        allow_untested: bool = False,
    ) -> tuple[ConnectionStatus, FullConfigDump]:
        self.disconnect()
        try:
            transport, client, dev, info = connect_first_responding(
                logger=self.logger,
                timeout_ms=timeout_ms,
                retries=retries,
                allow_untested=allow_untested,
            )
            client.dry_run = self.dry_run
            self.transport = transport
            self.client = client
            prof = find_device_profile(dev["vendor_id"], dev["product_id"])
            mode = "USB" if (prof and prof.connection_type == "usb") else "2.4G Dongle" if dev["product_id"] == 0xFEFE else "Untested"
            self.status = ConnectionStatus(
                connected=True,
                sleeping_24g=False,
                demo_mode=False,
                transport_label=f"{mode} ({dev['vendor_id']:04x}:{dev['product_id']:04x}, {transport.packet_size}B)",
                vid=dev["vendor_id"],
                pid=dev["product_id"],
                packet_size=transport.packet_size,
                device_info=info,
                device_profile=prof,
                untested_confirmed=(prof is None and allow_untested),
            )
            dump = client.read_full_config()
            self.status.device_info = dump.device_info
            return self.status, dump
        except Exception as exc:
            self.disconnect(str(exc))
            raise

    def connect_fake(self, transport: FakeHidTransport) -> tuple[ConnectionStatus, FullConfigDump]:
        """Connect to an in-memory FakeHidTransport for offline testing / Demo mode."""
        self.disconnect()
        self.transport = transport
        self.client = ProtocolClient(transport, logger=self.logger, dry_run=self.dry_run)
        dump = self.client.read_full_config(timeout_ms=50)
        prof = find_device_profile(dump.device_info.vid, dump.device_info.pid) or get_default_profile()
        self.status = ConnectionStatus(
            connected=True,
            sleeping_24g=False,
            demo_mode=True,
            transport_label=f"Demo / Fake ({transport.packet_size}B)",
            vid=dump.device_info.vid,
            pid=dump.device_info.pid,
            packet_size=transport.packet_size,
            device_info=dump.device_info,
            device_profile=prof,
            untested_confirmed=False,
        )
        return self.status, dump

    def poll_async_events(self) -> Optional[str]:
        """Non-blocking poll for 2.4G sleep/wake/disconnect notifications without crashing."""
        if not self.status.connected or self.transport is None or self.status.demo_mode:
            return None
        try:
            raw = self.transport.read_report(timeout_ms=1)
        except Exception as exc:
            self.disconnect(f"Device disconnected: {exc}")
            return "disconnected"
        if not raw:
            return None
        evt = classify_async_packet(raw)
        self.logger.record("RX", raw, note=evt or "async")
        if evt == "24g_sleep":
            self.status.sleeping_24g = True
            return evt
        if evt == "24g_wake":
            self.status.sleeping_24g = False
            return evt
        if evt == "24g_disconnect":
            self.disconnect("2.4G link disconnected")
            return evt
        return evt
