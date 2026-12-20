"""Async BLE backend for the Xiaomi Mijia MJBQDYJ1-WC label printer.

The wire constants and packet layout are derived from the reviewed upstream
``client.py``/``FINDINGS.md`` in this workspace.  That source did not contain a
license declaration, so this module is a clean implementation of the described
protocol rather than a copied distribution of the upstream client.

On Windows, create and call :class:`PrinterBackend` on the application's
dedicated MTA asyncio thread.  This module deliberately has no Qt dependency.
"""

from __future__ import annotations

import asyncio
import inspect
import struct
import sys
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

try:  # Imported lazily enough that protocol-only tests do not require Bleak.
    from bleak import BleakClient, BleakScanner
except ImportError:  # pragma: no cover - exercised on installations without BLE
    BleakClient = None  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]

try:
    from Crypto.Cipher import AES as _CryptoAES
except ImportError:  # pragma: no cover - optional fallback
    _CryptoAES = None

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:  # pragma: no cover - optional fallback
    Cipher = algorithms = modes = None  # type: ignore[assignment]


SERVICE_UUID = "0000fe95-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000001f-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "00000020-0000-1000-8000-00805f9b34fb"

KEY = bytes.fromhex("99B829436CDD5647AADB8816F73E8644")
IV = bytes.fromhex("0001020F3CF899ABABCD25318DF446B1")
CRC_SEED = 0x76953521
PROTOCOL_BLE_CHUNK = 204
PIC_CHUNK_MAX = 1800
DOWNLOAD_CHUNK_MAX = 1792
MAX_RX_BODY = 16384
STATUS_TIMEOUT = 5.0
PRINT_COMPLETE_TIMEOUT = 60.0


class PrinterBackendError(RuntimeError):
    """A safe, user-actionable backend failure."""


class PrintOutcomeUnknown(PrinterBackendError):
    """The job was transmitted but its physical result cannot be determined."""


def _status_name(value: Any) -> str:
    return str(getattr(value, "name", value))


_MijiaWinRTClient = None
if sys.platform == "win32":
    try:
        from bleak.assigned_numbers import gatt_char_props_to_strs as _gatt_props
        from bleak.backends.characteristic import BleakGATTCharacteristic as _BleakChar
        from bleak.backends.device import BLEDevice as _BLEDevice
        from bleak.backends.service import BleakGATTService as _BleakService
        from bleak.backends.service import BleakGATTServiceCollection as _BleakServices
        from bleak.backends.winrt.client import (
            BleakClientWinRT as _BleakClientWinRT,
            FutureLike as _WinRTFuture,
            _ensure_success as _winrt_success,
        )
        from bleak.exc import BleakError as _BleakError
        from winrt.windows.devices.bluetooth import (
            BluetoothCacheMode as _CacheMode,
            BluetoothConnectionStatus as _ConnectionStatus,
            BluetoothLEDevice as _BluetoothLEDevice,
        )
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCommunicationStatus as _CommStatus,
            GattOpenStatus as _OpenStatus,
            GattSharingMode as _SharingMode,
        )
        from winrt.windows.devices.enumeration import DeviceInformation as _DeviceInformation
    except ImportError:
        pass
    else:
        class _MijiaWinRTClient(_BleakClientWinRT):  # type: ignore[no-redef]
            """Bleak WinRT backend that opens the exact FE95 object it enumerates."""

            async def _get_services(self, **_kwargs: Any) -> Any:
                if self.services is not None:
                    return self.services
                assert self._requester is not None
                result = await _WinRTFuture(
                    self._requester.get_gatt_services_for_uuid_with_cache_mode_async(
                        uuid.UUID(SERVICE_UUID), _CacheMode.UNCACHED
                    )
                )
                services = list(
                    _winrt_success(result, "services", "无法读取打印机 FE95 服务")
                )
                collection = _BleakServices()
                try:
                    for service in services:
                        open_status = await service.open_async(_SharingMode.SHARED_READ_AND_WRITE)
                        if open_status not in (_OpenStatus.SUCCESS, _OpenStatus.ALREADY_OPENED):
                            raise _BleakError(
                                "无法以共享方式打开打印机 FE95 服务："
                                + _status_name(open_status)
                            )
                        char_result = await _WinRTFuture(
                            service.get_characteristics_with_cache_mode_async(
                                _CacheMode.UNCACHED
                            )
                        )
                        if char_result.status != _CommStatus.SUCCESS:
                            raise _BleakError(
                                "Windows 拒绝读取打印机 FE95 特征："
                                + _status_name(char_result.status)
                            )
                        wrapped_service = _BleakService(
                            service, service.attribute_handle, str(service.uuid)
                        )
                        collection.add_service(wrapped_service)
                        for characteristic in char_result.characteristics:
                            characteristic_uuid = str(characteristic.uuid).lower()
                            if characteristic_uuid not in (WRITE_UUID, NOTIFY_UUID):
                                continue
                            wrapped_char = _BleakChar(
                                characteristic,
                                characteristic.attribute_handle,
                                str(characteristic.uuid),
                                list(_gatt_props(characteristic.characteristic_properties)),
                                lambda: self.mtu_size - 3,
                                wrapped_service,
                            )
                            collection.add_characteristic(wrapped_char)
                    return collection
                except BaseException:
                    # Match Bleak's own cleanup discipline for WinRT service objects.
                    await asyncio.sleep(0.1)
                    for service in services:
                        service.close()
                    raise


async def _connected_windows_printers(timeout: float = 10.0) -> list[Any]:
    """Return connected Windows BLE printer candidates without advertising."""
    if sys.platform != "win32" or _MijiaWinRTClient is None:
        return []

    async def enumerate_connected() -> list[Any]:
        query = _BluetoothLEDevice.get_device_selector_from_connection_status(
            _ConnectionStatus.CONNECTED
        )
        infos = await _WinRTFuture(_DeviceInformation.find_all_async_aqs_filter(query))
        devices: list[Any] = []
        for info in infos:
            if not PrinterBackend._candidate(getattr(info, "name", None), []):
                continue
            winrt_device = None
            try:
                winrt_device = await _WinRTFuture(
                    _BluetoothLEDevice.from_id_async(info.id)
                )
                if winrt_device is None:
                    continue
                address_value = int(winrt_device.bluetooth_address)
                hex_address = f"{address_value:012X}"
                address = ":".join(
                    hex_address[index : index + 2] for index in range(0, 12, 2)
                )
                name = getattr(winrt_device, "name", None) or getattr(info, "name", None)
                devices.append(_BLEDevice(address, name, None))
            finally:
                if winrt_device is not None:
                    try:
                        winrt_device.close()
                    except Exception:
                        pass
        return devices

    return await asyncio.wait_for(enumerate_connected(), timeout=timeout)


def _pad16(data: bytes) -> bytes:
    return data + b"\x00" * ((16 - len(data) % 16) % 16)


def _aes_encrypt(data: bytes) -> bytes:
    padded = _pad16(data)
    if _CryptoAES is not None:
        return _CryptoAES.new(KEY, _CryptoAES.MODE_CBC, IV).encrypt(padded)
    if Cipher is not None:
        encryptor = Cipher(algorithms.AES(KEY), modes.CBC(IV)).encryptor()
        return encryptor.update(padded) + encryptor.finalize()
    raise PrinterBackendError("缺少 AES 加密组件，请安装应用随附的依赖后重试。")


def _aes_decrypt(data: bytes) -> bytes:
    if not data or len(data) % 16:
        raise ValueError("invalid AES payload length")
    if _CryptoAES is not None:
        return _CryptoAES.new(KEY, _CryptoAES.MODE_CBC, IV).decrypt(data)
    if Cipher is not None:
        decryptor = Cipher(algorithms.AES(KEY), modes.CBC(IV)).decryptor()
        return decryptor.update(data) + decryptor.finalize()
    raise PrinterBackendError("缺少 AES 加密组件，请安装应用随附的依赖后重试。")


def _crc32_custom(data: bytes, init: int = CRC_SEED) -> int:
    crc = (~init) & 0xFFFFFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            crc = ((crc >> 1) ^ 0xEDB88320) & 0xFFFFFFFF if crc & 1 else crc >> 1
    return (~crc) & 0xFFFFFFFF


def _frame_command(payload: bytes) -> bytes:
    encrypted = _aes_encrypt(payload)
    return (
        b"\xA3\x20"
        + struct.pack("<H", len(encrypted))
        + encrypted
        + struct.pack("<I", _crc32_custom(encrypted))
    )


def _frame_plain(payload: bytes) -> bytes:
    return (
        b"\xA3\x00"
        + struct.pack("<H", len(payload))
        + payload
        + struct.pack("<I", _crc32_custom(payload))
    )


def _decode_frame(frame: bytes) -> Optional[bytes]:
    if len(frame) < 8 or frame[:1] != b"\xA3" or frame[1] not in (0x00, 0x20):
        return None
    body_len = struct.unpack_from("<H", frame, 2)[0]
    if body_len > MAX_RX_BODY or len(frame) != body_len + 8:
        return None
    body = frame[4 : 4 + body_len]
    if struct.unpack_from("<I", frame, 4 + body_len)[0] != _crc32_custom(body):
        return None
    try:
        return _aes_decrypt(body) if frame[1] == 0x20 else body
    except (ValueError, PrinterBackendError):
        return None


class _FrameStream:
    """CRC-gated stream reassembler that can recover after junk/corruption."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def clear(self) -> None:
        self._buffer.clear()

    @staticmethod
    def _next_magic(data: bytearray, start: int = 0) -> int:
        for pos in range(start, max(start, len(data) - 1)):
            if data[pos] == 0xA3 and data[pos + 1] in (0x00, 0x20):
                return pos
        return -1

    def feed(self, data: bytes | bytearray) -> list[bytes]:
        self._buffer.extend(data)
        decoded: list[bytes] = []
        while True:
            pos = self._next_magic(self._buffer)
            if pos < 0:
                # Retain a trailing A3 because it may be half of the marker.
                self._buffer[:] = b"\xA3" if self._buffer[-1:] == b"\xA3" else b""
                break
            if pos:
                del self._buffer[:pos]
            if len(self._buffer) < 4:
                break
            body_len = struct.unpack_from("<H", self._buffer, 2)[0]
            if body_len > MAX_RX_BODY or (self._buffer[1] == 0x20 and body_len % 16):
                del self._buffer[0]
                continue
            total = body_len + 8
            if len(self._buffer) < total:
                # A complete, CRC-valid later frame proves the current header was junk.
                later = self._next_magic(self._buffer, 2)
                recovered = False
                while later >= 0 and len(self._buffer) >= later + 8:
                    later_len = struct.unpack_from("<H", self._buffer, later + 2)[0]
                    later_total = later_len + 8
                    if later_len <= MAX_RX_BODY and len(self._buffer) >= later + later_total:
                        candidate = bytes(self._buffer[later : later + later_total])
                        if _decode_frame(candidate) is not None:
                            del self._buffer[:later]
                            recovered = True
                            break
                    later = self._next_magic(self._buffer, later + 2)
                if recovered:
                    continue
                break
            frame = bytes(self._buffer[:total])
            plain = _decode_frame(frame)
            if plain is None:
                del self._buffer[0]
                continue
            del self._buffer[:total]
            decoded.append(plain)
        # Never allow hostile/junk notifications to grow memory without bound.
        if len(self._buffer) > MAX_RX_BODY + 8:
            self._buffer.clear()
        return decoded


def _cmd_set_connected() -> bytes:
    return _frame_command(bytes.fromhex("11011E010001"))


def _cmd_get_battery() -> bytes:
    return _frame_command(bytes.fromhex("11010E0000"))


def _cmd_query_status() -> bytes:
    return _frame_command(bytes.fromhex("1101130000"))


def _cmd_print_start(length_dots: int) -> bytes:
    return _frame_command(
        bytes.fromhex("11050B0700") + struct.pack("<HH", 96, length_dots) + b"\x01\x00\x00"
    )


def _cmd_print_data(raster: bytes) -> list[bytes]:
    total = max(1, (len(raster) + PIC_CHUNK_MAX - 1) // PIC_CHUNK_MAX)
    frames = []
    for index in range(total):
        chunk = raster[index * PIC_CHUNK_MAX : (index + 1) * PIC_CHUNK_MAX]
        payload = (
            bytes.fromhex("11050D")
            + struct.pack("<HHH", len(chunk) + 11, index + 1, total)
            + bytes.fromhex("100C0000000000")
            + chunk
        )
        frames.append(_frame_command(payload))
    return frames


def _cmd_print_finalize(more_pages: bool) -> bytes:
    return _frame_command(
        bytes.fromhex("11050C09000102000000020100") + bytes((1 if more_pages else 0,))
    )


def _cmd_download_start(raster: bytes, length_dots: int) -> bytes:
    return _frame_command(
        bytes.fromhex("11020119000102000400020400")
        + struct.pack("<I", len(raster))
        + bytes.fromhex("030000040200")
        + struct.pack("<H", 96)
        + bytes.fromhex("050200")
        + struct.pack("<H", length_dots)
    )


def _cmd_download_data(raster: bytes) -> list[bytes]:
    total = max(1, (len(raster) + DOWNLOAD_CHUNK_MAX - 1) // DOWNLOAD_CHUNK_MAX)
    frames = []
    for index in range(total):
        chunk = raster[index * DOWNLOAD_CHUNK_MAX : (index + 1) * DOWNLOAD_CHUNK_MAX]
        payload = (
            bytes.fromhex("110203")
            + struct.pack("<HHHI", len(chunk) + 8, index, len(chunk), index * DOWNLOAD_CHUNK_MAX)
            + chunk
        )
        frames.append(_frame_command(payload))
    return frames


def _cmd_download_finalize() -> bytes:
    return _frame_command(bytes.fromhex("1102020000"))


@dataclass
class _PrinterState:
    connected: bool = False
    address: Optional[str] = None
    name: Optional[str] = None
    battery_pct: Optional[int] = None
    cover_open: bool = False
    lack_paper: bool = False
    jam: bool = False
    hot: bool = False
    printing: bool = False
    status_known: bool = False
    buffer_free: Optional[int] = None
    last_error: Optional[str] = None


class PrinterBackend:
    """One serialized BLE session for a Mijia MJBQDYJ1-WC printer."""

    def __init__(self, on_status: Callable[[dict], None] | None = None):
        self._on_status = on_status
        self._state = _PrinterState()
        self._state_lock = threading.RLock()
        self._op_lock = asyncio.Lock()
        self._devices: dict[str, Any] = {}
        self._client: Any = None
        self._write_char: Any = None
        self._rx = _FrameStream()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._status_event = asyncio.Event()
        self._print_future: Optional[asyncio.Future[None]] = None
        self._completion_armed = False
        self._download_future: Optional[asyncio.Future[None]] = None
        self._download_armed = False
        self._writes_since_pause = 0
        self._stop_requested = False

    def snapshot(self) -> dict:
        with self._state_lock:
            return {
                "connected": self._state.connected,
                "address": self._state.address,
                "name": self._state.name,
                "battery_pct": self._state.battery_pct,
                "cover_open": self._state.cover_open,
                "lack_paper": self._state.lack_paper,
                "jam": self._state.jam,
                "hot": self._state.hot,
                "printing": self._state.printing,
                "status_known": self._state.status_known,
                "buffer_free": self._state.buffer_free,
                "last_error": self._state.last_error,
            }

    def _emit_status(self) -> None:
        if self._on_status is not None:
            try:
                self._on_status(self.snapshot())
            except Exception:
                # A UI callback must never damage the BLE protocol task.
                pass

    @staticmethod
    def _candidate(name: str | None, service_uuids: list[str]) -> bool:
        lowered = (name or "").casefold()
        # The reviewed client discovers names containing ``printer``.  Exact
        # FE95/001F/0020 validation still gates every connection, while FE95
        # alone is intentionally insufficient because many Xiaomi devices use it.
        return "printer" in lowered or any(
            token in lowered for token in ("mjbqdyj1", "标签打印", "米家打印")
        )

    async def scan(self, timeout: float = 8.0) -> list[dict]:
        if timeout <= 0:
            raise ValueError("扫描时间必须大于 0 秒。")
        if BleakScanner is None:
            raise PrinterBackendError("未安装蓝牙组件 Bleak，无法扫描打印机。")
        async with self._op_lock:
            active_task = asyncio.create_task(
                BleakScanner.discover(timeout=timeout, return_adv=True)
            )
            connected_task = asyncio.create_task(_connected_windows_printers(10.0))
            found, connected = await asyncio.gather(
                active_task, connected_task, return_exceptions=True
            )
            results: list[dict] = []
            self._devices.clear()
            if not isinstance(found, BaseException):
                entries = found.values() if isinstance(found, dict) else ((d, None) for d in found)
                for device, adv in entries:
                    name = getattr(adv, "local_name", None) or getattr(device, "name", None)
                    uuids = [str(u).lower() for u in (getattr(adv, "service_uuids", None) or [])]
                    if not self._candidate(name, uuids):
                        continue
                    address = str(getattr(device, "address", ""))
                    if not address:
                        continue
                    rssi = getattr(adv, "rssi", getattr(device, "rssi", -127))
                    if rssi is None:
                        rssi = -127
                    self._devices[address.casefold()] = device
                    results.append({"name": name or "Mijia Label Printer", "address": address, "rssi": int(rssi)})
            if not isinstance(connected, BaseException):
                for device in connected:
                    name = getattr(device, "name", None)
                    address = str(getattr(device, "address", ""))
                    key = address.casefold()
                    if not address or key in self._devices or not self._candidate(name, []):
                        continue
                    self._devices[key] = device
                    results.append({"name": name or "Mijia Label Printer", "address": address, "rssi": -127})
            if isinstance(found, BaseException) and not results:
                raise PrinterBackendError(f"蓝牙扫描失败：{found}") from found
            results.sort(key=lambda item: item["rssi"], reverse=True)
            return results

    @staticmethod
    def _service_uuid(obj: Any) -> str:
        return str(getattr(obj, "service_uuid", getattr(getattr(obj, "service", None), "uuid", ""))).lower()

    async def connect(self, address: str) -> dict:
        if not address or not address.strip():
            raise ValueError("请选择有效的打印机地址。")
        if BleakClient is None:
            raise PrinterBackendError("未安装蓝牙组件 Bleak，无法连接打印机。")
        async with self._op_lock:
            if self.snapshot()["connected"]:
                if self.snapshot()["address"].casefold() == address.casefold():
                    return self.snapshot()
                raise PrinterBackendError("已有打印机连接，请先断开后再连接其他设备。")
            self._loop = asyncio.get_running_loop()
            self._stop_requested = False
            self._rx.clear()
            target = self._devices.get(address.casefold(), address)
            device_name = getattr(target, "name", None)
            client = None
            try:
                client_kwargs: dict[str, Any] = {
                    "timeout": 20.0,
                    "disconnected_callback": self._on_disconnected,
                }
                if sys.platform == "win32":
                    if _MijiaWinRTClient is None:
                        raise PrinterBackendError("缺少 Windows 蓝牙运行组件，无法打开打印机 GATT 服务。")
                    client_kwargs["winrt"] = {"use_cached_services": False}
                    client_kwargs["backend"] = _MijiaWinRTClient
                    client_kwargs["services"] = [SERVICE_UUID]
                client = BleakClient(target, **client_kwargs)
                await client.connect()
                services = client.services
                service = services.get_service(SERVICE_UUID)
                write_char = services.get_characteristic(WRITE_UUID)
                notify_char = services.get_characteristic(NOTIFY_UUID)
                if service is None or write_char is None or notify_char is None:
                    raise PrinterBackendError("设备缺少 MJBQDYJ1-WC 所需的 FE95/001F/0020 GATT 通道。")
                if self._service_uuid(write_char) != SERVICE_UUID or self._service_uuid(notify_char) != SERVICE_UUID:
                    raise PrinterBackendError("打印机 GATT 通道不属于预期的 FE95 服务，已拒绝初始化。")
                write_props = {str(p).lower() for p in getattr(write_char, "properties", [])}
                notify_props = {str(p).lower() for p in getattr(notify_char, "properties", [])}
                if "write-without-response" not in write_props or "notify" not in notify_props:
                    raise PrinterBackendError("打印机 001F/0020 通道属性不符合协议要求。")
                self._client = client
                self._write_char = write_char
                await client.start_notify(notify_char, self._on_notify)
                with self._state_lock:
                    self._state = _PrinterState(True, address, device_name or getattr(client, "name", None))
                self._emit_status()
                await self._send_logical(_cmd_set_connected())
                await self._send_logical(_cmd_get_battery())
                await self._refresh_status()
                return self.snapshot()
            except asyncio.CancelledError:
                # A client may already own WinRT resources even while connect()
                # is still pending and before it has been published as current.
                await asyncio.shield(self._close_client(client))
                if self._client is client:
                    self._client = self._write_char = None
                with self._state_lock:
                    self._state.connected = False
                    self._state.status_known = False
                self._emit_status()
                raise
            except Exception as exc:
                await self._close_client(client)
                self._client = self._write_char = None
                with self._state_lock:
                    self._state.connected = False
                    self._state.status_known = False
                    self._state.last_error = str(exc)
                self._emit_status()
                if isinstance(exc, PrinterBackendError):
                    raise
                raise PrinterBackendError(f"连接打印机失败：{exc}") from exc

    async def disconnect(self) -> None:
        # Wake a print immediately; it will release the operation lock without
        # sending another page.  The physical outcome of its current page is unknown.
        self._stop_requested = True
        self._fail_print(PrintOutcomeUnknown("打印期间连接被终止；当前页结果未知，请检查打印机，勿自动重试。"))
        async with self._op_lock:
            client = self._client
            self._client = self._write_char = None
            await self._close_client(client)
            with self._state_lock:
                self._state.connected = False
                self._state.status_known = False
                self._state.printing = False
            self._emit_status()

    async def _close_client(self, client: Any) -> None:
        if client is None:
            return
        try:
            if getattr(client, "is_connected", False):
                try:
                    await client.stop_notify(NOTIFY_UUID)
                except Exception:
                    pass
            # Also close a client whose connect was cancelled before Bleak had
            # updated is_connected; it may still hold WinRT session resources.
            await client.disconnect()
        except Exception:
            pass

    async def get_status(self) -> dict:
        async with self._op_lock:
            self._ensure_connected()
            await self._refresh_status()
            return self.snapshot()

    async def _refresh_status(self) -> None:
        self._status_event.clear()
        await self._send_logical(_cmd_query_status())
        try:
            await asyncio.wait_for(self._status_event.wait(), STATUS_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise PrinterBackendError("打印机未返回状态；请确认设备已唤醒、在附近且未被其他应用占用。") from exc
        self._ensure_connected()
        if not self.snapshot()["status_known"]:
            raise PrinterBackendError("状态刷新期间蓝牙连接已中断，请重新连接打印机。")

    def _ensure_connected(self) -> None:
        if self._client is None or not getattr(self._client, "is_connected", False) or not self.snapshot()["connected"]:
            raise PrinterBackendError("打印机未连接。")

    def _chunk_size(self) -> int:
        values = [PROTOCOL_BLE_CHUNK]
        char_limit = getattr(self._write_char, "max_write_without_response_size", None)
        mtu = getattr(self._client, "mtu_size", None)
        if isinstance(char_limit, int) and char_limit > 0:
            values.append(char_limit)
        if isinstance(mtu, int) and mtu > 3:
            values.append(mtu - 3)
        return max(1, min(values))

    async def _send_logical(self, frame: bytes, *, arm_completion: bool = False) -> None:
        self._ensure_connected()
        size = self._chunk_size()
        for offset in range(0, len(frame), size):
            if self._stop_requested:
                raise PrintOutcomeUnknown("打印已停止；当前页结果未知，请检查打印机，勿自动重试。")
            if self._writes_since_pause >= 3:
                await asyncio.sleep(0.09)
                self._writes_since_pause = 0
            if arm_completion and offset == 0:
                self._completion_armed = True
            await self._client.write_gatt_char(
                self._write_char, frame[offset : offset + size], response=False
            )
            self._writes_since_pause += 1

    @staticmethod
    def _validate_print_args(raster: bytes, length_dots: int, copies: int) -> bytes:
        if not isinstance(length_dots, int) or isinstance(length_dots, bool) or not 80 <= length_dots <= 1200:
            raise ValueError("标签长度必须为 80–1200 点。")
        if not isinstance(copies, int) or isinstance(copies, bool) or not 1 <= copies <= 99:
            raise ValueError("打印份数必须为 1–99。")
        if not isinstance(raster, (bytes, bytearray, memoryview)):
            raise TypeError("栅格数据必须是 bytes 类型。")
        raster_bytes = bytes(raster)
        expected = length_dots * 12
        if len(raster_bytes) != expected:
            raise ValueError(f"栅格大小错误：96 点宽、{length_dots} 行应为 {expected} 字节。")
        return raster_bytes

    def _fault_text(self) -> Optional[str]:
        status = self.snapshot()
        faults = []
        if status["cover_open"]:
            faults.append("上盖打开")
        if status["lack_paper"]:
            faults.append("缺纸")
        if status["jam"]:
            faults.append("卡纸")
        if status["hot"]:
            faults.append("打印头过热")
        return "、".join(faults) or None

    async def _wait_buffer(self) -> None:
        deadline = asyncio.get_running_loop().time() + 30.0
        while True:
            self._ensure_connected()
            fault = self._fault_text()
            if fault:
                raise PrinterBackendError(f"打印机无法继续：{fault}。请处理后重新发起打印。")
            free = self.snapshot()["buffer_free"]
            if free is None or free > 500:
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise PrintOutcomeUnknown("打印机缓存长时间未释放；当前页结果未知，请检查打印机，勿自动重试。")
            await self._refresh_status()
            await asyncio.sleep(0.2)

    async def print_raster(
        self,
        raster: bytes,
        length_dots: int,
        copies: int = 1,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> dict:
        raster_bytes = self._validate_print_args(raster, length_dots, copies)
        async with self._op_lock:
            self._ensure_connected()
            self._stop_requested = False
            confirmed = 0
            for copy_index in range(copies):
                await self._refresh_status()
                fault = self._fault_text()
                if fault:
                    raise PrinterBackendError(f"打印前检查失败：{fault}。请处理后重试。")
                if self.snapshot()["printing"]:
                    raise PrinterBackendError(
                        "打印机仍在执行上一任务；请等待完成或检查上一次结果后再打印。"
                    )
                self._print_future = asyncio.get_running_loop().create_future()
                self._completion_armed = False
                self._writes_since_pause = 0
                started = False
                try:
                    started = True
                    await self._send_logical(_cmd_print_start(length_dots))
                    for frame in _cmd_print_data(raster_bytes):
                        await self._wait_buffer()
                        await self._send_logical(frame)
                    # Ignore delayed/stale completion packets until this job's
                    # finalize command is actually being transmitted.
                    await self._send_logical(
                        _cmd_print_finalize(copy_index < copies - 1), arm_completion=True
                    )
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(self._print_future), PRINT_COMPLETE_TIMEOUT
                        )
                    except asyncio.TimeoutError:
                        # On Windows the completion callback and wait_for timer
                        # can become ready in the same loop turn.  A completed
                        # source future is definitive device evidence; a still
                        # pending one remains an unknown outcome.
                        if self._print_future.done():
                            self._print_future.result()
                        else:
                            raise
                except asyncio.TimeoutError as exc:
                    raise PrintOutcomeUnknown("未收到打印完成通知；当前页结果未知，请检查打印机，勿自动重试。") from exc
                except PrintOutcomeUnknown:
                    raise
                except PrinterBackendError:
                    raise
                except Exception as exc:
                    if started:
                        raise PrintOutcomeUnknown(
                            f"打印通信中断；当前页结果未知，请检查打印机，勿自动重试。详细信息：{exc}"
                        ) from exc
                    raise
                finally:
                    if self._print_future is not None:
                        if not self._print_future.done():
                            self._print_future.cancel()
                        elif not self._print_future.cancelled():
                            # Mark any concurrently reported fault as observed,
                            # even if a send/check raised first.
                            self._print_future.exception()
                    self._print_future = None
                    self._completion_armed = False
                confirmed += 1
                if on_progress is not None:
                    try:
                        result = on_progress(confirmed, copies)
                        if inspect.isawaitable(result):
                            await result
                    except Exception:
                        pass
            return {"confirmed": True, "copies": confirmed, "status": self.snapshot()}

    async def download_raster(self, raster: bytes, length_dots: int) -> dict:
        """Transfer a label raster to the printer's offline double-press macro slot."""
        raster_bytes = self._validate_print_args(raster, length_dots, 1)
        async with self._op_lock:
            self._ensure_connected()
            self._stop_requested = False
            await self._refresh_status()
            if self.snapshot()["printing"]:
                raise PrinterBackendError("打印机正在执行任务；请等待完成后再写入机身宏。")
            self._download_future = asyncio.get_running_loop().create_future()
            self._download_armed = False
            self._writes_since_pause = 0
            try:
                await self._send_logical(_cmd_download_start(raster_bytes, length_dots))
                for frame in _cmd_download_data(raster_bytes):
                    await self._wait_buffer()
                    await self._send_logical(frame)
                self._download_armed = True
                await self._send_logical(_cmd_download_finalize())
                try:
                    await asyncio.wait_for(
                        asyncio.shield(self._download_future), PRINT_COMPLETE_TIMEOUT
                    )
                except asyncio.TimeoutError:
                    if self._download_future.done():
                        self._download_future.result()
                    else:
                        raise
            except asyncio.TimeoutError as exc:
                raise PrintOutcomeUnknown("未收到机身宏保存完成通知，请双击打印机按键验证是否写入成功。") from exc
            except PrintOutcomeUnknown:
                raise
            except PrinterBackendError:
                raise
            except Exception as exc:
                raise PrinterBackendError(f"保存机身宏失败：{exc}") from exc
            finally:
                if self._download_future is not None:
                    if not self._download_future.done():
                        self._download_future.cancel()
                    elif not self._download_future.cancelled():
                        self._download_future.exception()
                self._download_future = None
                self._download_armed = False
            return {"confirmed": True, "status": self.snapshot()}

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        payload = bytes(data)
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._consume_notify, payload)

    def _consume_notify(self, data: bytes) -> None:
        for plain in self._rx.feed(data):
            self._parse_payload(plain)

    def _parse_payload(self, plain: bytes) -> None:
        if len(plain) < 5:
            return
        marker, group, command = plain[0], plain[1], plain[2]
        if marker not in (0x10, 0x21):
            return
        declared = struct.unpack_from("<H", plain, 3)[0]
        payload_end = 5 + declared
        if payload_end > len(plain) or any(plain[payload_end:]):
            return
        body = plain[5:payload_end]

        fields: list[tuple[int, bytes]] = []
        offset = 0
        while offset < len(body):
            if len(body) - offset < 3:
                return
            field_type = body[offset]
            field_len = struct.unpack_from("<H", body, offset + 1)[0]
            offset += 3
            if field_len > len(body) - offset:
                return
            fields.append((field_type, body[offset : offset + field_len]))
            offset += field_len

        changed = False
        if group == 0x01 and command in (0x0E, 0x0F):
            if [
                (field_type, len(value)) for field_type, value in fields
            ] != [(0x01, 2), (0x02, 2), (0x03, 1)]:
                return
            pct_tenths = struct.unpack("<H", fields[1][1])[0]
            if pct_tenths > 1000:
                return
            with self._state_lock:
                self._state.battery_pct = pct_tenths // 10
            changed = True
        elif group == 0x01 and command == 0x1F:
            if [
                (field_type, len(value)) for field_type, value in fields
            ] != [(0x01, 4), (0x02, 4), (0x03, 1)]:
                return
            pct = fields[2][1][0]
            if pct > 100:
                return
            with self._state_lock:
                self._state.buffer_free = struct.unpack("<I", fields[0][1])[0]
                flags = fields[1][1][0]
                self._state.cover_open = bool(flags & 0x01)
                self._state.lack_paper = bool(flags & 0x02)
                self._state.jam = bool(flags & 0x04)
                self._state.hot = bool(flags & 0x08)
                self._state.printing = bool(flags & 0x80)
                self._state.battery_pct = pct
                self._state.status_known = True
                self._state.last_error = None
            changed = True
            self._status_event.set()
        elif group == 0x01 and command in (0x12, 0x13) and len(plain) >= 9:
            with self._state_lock:
                flags = plain[8]
                self._state.cover_open = bool(flags & 0x01)
                self._state.lack_paper = bool(flags & 0x02)
                self._state.jam = bool(flags & 0x04)
                self._state.hot = bool(flags & 0x08)
                self._state.printing = bool(flags & 0x80)
                self._state.status_known = True
                self._state.last_error = None
            changed = True
            self._status_event.set()
        elif group == 0x05 and command == 0x0C:
            fault = self._fault_text()
            if fault:
                self._fail_print(PrinterBackendError(f"打印失败：{fault}。请处理后重新发起打印。"))
            elif self._completion_armed and self._print_future is not None and not self._print_future.done():
                self._print_future.set_result(None)
        elif group == 0x02 and command == 0x02:
            if self._download_armed and self._download_future is not None and not self._download_future.done():
                self._download_future.set_result(None)
        if changed:
            self._emit_status()
            fault = self._fault_text()
            if fault and self._print_future is not None:
                self._fail_print(PrinterBackendError(f"打印中止：{fault}。请处理后重新发起打印。"))

    def _fail_print(self, error: Exception) -> None:
        future = self._print_future
        if future is not None and not future.done():
            future.set_exception(error)

    def _on_disconnected(self, _client: Any) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._handle_disconnected, _client)

    def _handle_disconnected(self, client: Any) -> None:
        # Bleak may deliver an old session's callback after a quick reconnect.
        # It must never invalidate the newly published client.
        if client is not self._client:
            return
        self._stop_requested = True
        with self._state_lock:
            self._state.connected = False
            self._state.status_known = False
            self._state.printing = False
            self._state.last_error = "蓝牙连接已断开。"
        self._fail_print(PrintOutcomeUnknown("打印期间蓝牙断开；当前页结果未知，请检查打印机，勿自动重试。"))
        if self._download_future is not None and not self._download_future.done():
            self._download_future.set_exception(PrinterBackendError("保存机身宏期间蓝牙断开，请重试。"))
        self._status_event.set()
        self._emit_status()


__all__ = ["PrinterBackend", "PrinterBackendError", "PrintOutcomeUnknown"]
