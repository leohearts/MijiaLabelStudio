"""Pyodide bridge for MijiaLabelStudio Web (WASM Python + Web Bluetooth).

Reuses the desktop project's label_renderer, block_layout, and printer_backend
directly inside the browser without modifying the desktop codebase.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import asdict
import io
import json
from pathlib import Path
from typing import Any

import block_layout
import label_renderer
import printer_backend
from label_renderer import DOTS_PER_MM, LabelSpec, TextBlock, render_display_preview, render_label
from printer_backend import (
    NOTIFY_UUID,
    PROTOCOL_BLE_CHUNK,
    SERVICE_UUID,
    WRITE_UUID,
    PrinterBackend,
    PrinterBackendError,
)

try:
    from pyodide.ffi import create_proxy, to_js
    import js
except ImportError:  # pragma: no cover - local non-pyodide syntax check
    create_proxy = None
    to_js = None
    js = None


FONT_DIR = Path("/tmp/mijia_fonts")
UPLOAD_DIR = Path("/tmp/mijia_uploads")
FONT_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

_WEB_FONTS: dict[str, Path] = {}
_DEFAULT_FONT_PATH: Path | None = None
_LAST_RENDER: tuple[bytes, int] | None = None
_ACTIVE_JS_DEVICES: dict[str, Any] = {}
_STATUS_CALLBACK: Any = None


def _web_font_path(family: str, bold: bool) -> Path:
    if bold:
        bold_key = f"{family}::bold"
        if bold_key in _WEB_FONTS and _WEB_FONTS[bold_key].is_file():
            return _WEB_FONTS[bold_key]
    if family in _WEB_FONTS and _WEB_FONTS[family].is_file():
        return _WEB_FONTS[family]
    if _DEFAULT_FONT_PATH is not None and _DEFAULT_FONT_PATH.is_file():
        return _DEFAULT_FONT_PATH
    for path in _WEB_FONTS.values():
        if path.is_file():
            return path
    raise ValueError("尚未加载可用字体，请点击“读取本机字体”或“上传字体文件”。")


def _web_font_face(family: str, bold: bool) -> tuple[Path, int]:
    return _web_font_path(family, bold), 0


def _web_is_supported_font_family(family: object) -> bool:
    return isinstance(family, str) and bool(family) and "\x00" not in family


# Patch label_renderer to resolve fonts from Pyodide's virtual filesystem
# (covers both upstream _font_path and extended _font_face/_is_supported_font_family).
label_renderer._font_path = _web_font_path
if hasattr(label_renderer, "_font_face"):
    label_renderer._font_face = _web_font_face
if hasattr(label_renderer, "_is_supported_font_family"):
    label_renderer._is_supported_font_family = _web_is_supported_font_family


def register_font(family: str, filename: str, raw_bytes: Any, bold: bool = False, make_default: bool = False) -> str:
    """Register a TTF/OTF/TTC font in Pyodide's virtual FS."""
    safe_name = Path(filename).name.replace("/", "_").replace("\\", "_") or "font.ttf"
    if not safe_name.lower().endswith((".ttf", ".otf", ".ttc")):
        safe_name += ".ttf"
    target = FONT_DIR / safe_name
    data = bytes(raw_bytes.to_py() if hasattr(raw_bytes, "to_py") else raw_bytes)
    target.write_bytes(data)

    key = f"{family}::bold" if bold else family
    _WEB_FONTS[key] = target
    if family not in _WEB_FONTS:
        _WEB_FONTS[family] = target
    if family not in label_renderer._FONT_CANDIDATES:
        label_renderer._FONT_CANDIDATES[family] = (safe_name,)

    global _DEFAULT_FONT_PATH
    if make_default or _DEFAULT_FONT_PATH is None:
        _DEFAULT_FONT_PATH = target

    return json.dumps({"ok": True, "families": list(label_renderer._FONT_CANDIDATES.keys())}, ensure_ascii=False)


def list_fonts() -> str:
    return json.dumps(list(label_renderer._FONT_CANDIDATES.keys()), ensure_ascii=False)


def register_image(filename: str, raw_bytes: Any) -> str:
    safe_name = Path(filename).name.replace("/", "_").replace("\\", "_") or "upload.png"
    suffix = Path(safe_name).suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}:
        safe_name += ".png"
    target = UPLOAD_DIR / safe_name
    data = bytes(raw_bytes.to_py() if hasattr(raw_bytes, "to_py") else raw_bytes)
    target.write_bytes(data)
    return str(target)


def _spec_from_dict(raw: dict[str, Any]) -> LabelSpec:
    defaults = asdict(LabelSpec())
    values = {k: raw.get(k, v) for k, v in defaults.items()}
    block_defaults = asdict(TextBlock())
    blocks = []
    for item in values.get("text_blocks") or []:
        bvals = {k: item.get(k, v) for k, v in block_defaults.items()}
        blocks.append(TextBlock(**bvals))
    values["text_blocks"] = blocks
    return LabelSpec(**values)


def _pil_to_b64(img) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def render_from_json(spec_json: str, smooth: bool = False) -> str:
    global _LAST_RENDER
    try:
        raw = json.loads(spec_json)
        spec = _spec_from_dict(raw)
        result = render_label(spec)
        _LAST_RENDER = (result.raster, result.length_dots)
        display_img = (
            render_display_preview(spec, result, scale=4)
            if smooth and spec.mode == "text"
            else result.image
        )
        return json.dumps(
            {
                "ok": True,
                "preview_png_b64": _pil_to_b64(display_img),
                "native_png_b64": _pil_to_b64(result.image),
                "length_dots": result.length_dots,
                "warnings": result.warnings,
                "effective_font_px": result.effective_font_px,
                "block_bounds": result.block_bounds,
                "block_font_sizes": result.block_font_sizes,
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        _LAST_RENDER = None
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


def apply_layout(spec_json: str, action: str, active: int = 0, arg: Any = None) -> str:
    try:
        raw = json.loads(spec_json)
        spec = _spec_from_dict(raw)
        if action == "align":
            blocks = block_layout.align_blocks(spec.text_blocks, str(arg))
        elif action == "space_h":
            blocks = block_layout.space_blocks(spec.text_blocks, spec.length_mm, int(arg), True, vertical=spec.vertical)
        elif action == "space_v":
            blocks = block_layout.space_blocks(spec.text_blocks, spec.length_mm, int(arg), False, vertical=spec.vertical)
        elif action == "uniform":
            blocks = block_layout.uniform_font(spec, int(active))
        else:
            raise ValueError(f"未知排版操作: {action}")
        return json.dumps({"ok": True, "text_blocks": [asdict(b) for b in blocks]}, ensure_ascii=False)
    except block_layout.LayoutOverflow as exc:
        return json.dumps(
            {
                "ok": False,
                "overflow": True,
                "length_mm": exc.length_mm,
                "error": str(exc),
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


# --- Web Bluetooth adapter for printer_backend.PrinterBackend ---


class _WebBleChar:
    def __init__(self, js_char: Any, service_uuid: str, char_uuid: str):
        self._js = js_char
        self.uuid = char_uuid
        self.service_uuid = service_uuid
        props = []
        if getattr(js_char.properties, "writeWithoutResponse", False):
            props.append("write-without-response")
        if getattr(js_char.properties, "write", False):
            props.append("write")
        if getattr(js_char.properties, "notify", False):
            props.append("notify")
        if getattr(js_char.properties, "indicate", False):
            props.append("indicate")
        self.properties = props
        self.max_write_without_response_size = PROTOCOL_BLE_CHUNK


class _WebBleService:
    def __init__(self, js_service: Any, chars: dict[str, _WebBleChar]):
        self._js = js_service
        self._chars = chars

    def get_characteristic(self, uuid: str) -> _WebBleChar | None:
        return self._chars.get(uuid.lower())


class _WebBleServices:
    def __init__(self, services: dict[str, _WebBleService]):
        self._services = services

    def get_service(self, uuid: str) -> _WebBleService | None:
        return self._services.get(uuid.lower())

    def get_characteristic(self, uuid: str) -> _WebBleChar | None:
        key = uuid.lower()
        for service in self._services.values():
            char = service.get_characteristic(key)
            if char is not None:
                return char
        return None


class WebBleClient:
    """BleakClient-compatible adapter backed by browser Web Bluetooth."""

    mtu_size = PROTOCOL_BLE_CHUNK + 3

    def __init__(self, address_or_device: Any, *, timeout: float = 20.0, disconnected_callback=None, **_kwargs):
        self._address = str(address_or_device)
        self._device = _ACTIVE_JS_DEVICES.get(self._address)
        self._disconnected_callback = disconnected_callback
        self._disconnect_proxy = None
        self._notify_proxies: list[tuple[Any, Any]] = []
        self.services: _WebBleServices | None = None
        self.name = getattr(self._device, "name", None) if self._device is not None else None

    @property
    def is_connected(self) -> bool:
        if self._device is None or getattr(self._device, "gatt", None) is None:
            return False
        return bool(self._device.gatt.connected)

    async def connect(self) -> None:
        if self._device is None:
            raise PrinterBackendError("未找到已授权的蓝牙设备，请先点击“选择并连接打印机”。")
        server = await self._device.gatt.connect()
        if self._disconnected_callback is not None and create_proxy is not None:
            def _on_disc(_event):
                self._disconnected_callback(self)

            self._disconnect_proxy = create_proxy(_on_disc)
            self._device.addEventListener("gattserverdisconnected", self._disconnect_proxy)

        js_service = await server.getPrimaryService(SERVICE_UUID)
        js_write = await js_service.getCharacteristic(WRITE_UUID)
        js_notify = await js_service.getCharacteristic(NOTIFY_UUID)
        chars = {
            WRITE_UUID: _WebBleChar(js_write, SERVICE_UUID, WRITE_UUID),
            NOTIFY_UUID: _WebBleChar(js_notify, SERVICE_UUID, NOTIFY_UUID),
        }
        self.services = _WebBleServices({SERVICE_UUID: _WebBleService(js_service, chars)})

    async def start_notify(self, char: _WebBleChar, callback) -> None:
        def _on_value(event):
            dv = event.target.value
            buf = bytes(js.Uint8Array.new(dv.buffer, dv.byteOffset, dv.byteLength).to_py())
            callback(char, buf)

        proxy = create_proxy(_on_value)
        char._js.addEventListener("characteristicvaluechanged", proxy)
        self._notify_proxies.append((char._js, proxy))
        await char._js.startNotifications()

    async def write_gatt_char(self, char: _WebBleChar, data: bytes, response: bool = False) -> None:
        # Copy out of WASM linear memory into a standalone JS Uint8Array so
        # Chrome Web Bluetooth never rejects a shared/WASM-backed buffer view.
        arr = js.Uint8Array.new(list(data))
        if not response and hasattr(char._js, "writeValueWithoutResponse"):
            await char._js.writeValueWithoutResponse(arr)
        else:
            await char._js.writeValue(arr)

    async def disconnect(self) -> None:
        for js_char, proxy in self._notify_proxies:
            try:
                js_char.removeEventListener("characteristicvaluechanged", proxy)
                proxy.destroy()
            except Exception:
                pass
        self._notify_proxies.clear()
        if self._device is not None and self._disconnect_proxy is not None:
            try:
                self._device.removeEventListener("gattserverdisconnected", self._disconnect_proxy)
                self._disconnect_proxy.destroy()
            except Exception:
                pass
            self._disconnect_proxy = None
        if self.is_connected:
            self._device.gatt.disconnect()


printer_backend.BleakClient = WebBleClient


def _on_backend_status(status: dict) -> None:
    if _STATUS_CALLBACK is not None:
        _STATUS_CALLBACK(json.dumps(status, ensure_ascii=False))


_BACKEND = PrinterBackend(on_status=_on_backend_status)


def set_status_callback(js_fn: Any) -> None:
    global _STATUS_CALLBACK
    _STATUS_CALLBACK = js_fn


async def ble_connect(js_device: Any) -> str:
    dev_id = str(getattr(js_device, "id", "") or "web-ble-device")
    _ACTIVE_JS_DEVICES[dev_id] = js_device
    try:
        state = await _BACKEND.connect(dev_id)
        return json.dumps({"ok": True, "state": state}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


async def ble_disconnect() -> str:
    try:
        await _BACKEND.disconnect()
        return json.dumps({"ok": True, "state": _BACKEND.snapshot()}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


async def ble_get_status() -> str:
    try:
        state = await _BACKEND.get_status()
        return json.dumps({"ok": True, "state": state}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


async def ble_print(copies: int = 1, on_progress: Any = None) -> str:
    if _LAST_RENDER is None:
        return json.dumps({"ok": False, "error": "当前没有可打印的标签预览。"}, ensure_ascii=False)
    raster, length_dots = _LAST_RENDER
    try:
        def _progress(done: int, total: int) -> None:
            if on_progress is not None:
                on_progress(done, total)

        result = await _BACKEND.print_raster(raster, length_dots, copies=int(copies), on_progress=_progress)
        return json.dumps({"ok": True, "result": result}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


async def ble_save_macro() -> str:
    if _LAST_RENDER is None:
        return json.dumps({"ok": False, "error": "当前没有可保存的标签预览。"}, ensure_ascii=False)
    raster, length_dots = _LAST_RENDER
    try:
        result = await _BACKEND.download_raster(raster, length_dots)
        return json.dumps({"ok": True, "result": result}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
