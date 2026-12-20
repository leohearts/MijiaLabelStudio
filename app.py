"""标签工坊 — local Windows label editor for MJBQDYJ1-WC."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import logging
import os
import sys
import tempfile
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import Qt, QTimer, QRectF, QSize, QStandardPaths, Signal, QCoreApplication, QEvent
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QCloseEvent
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QHBoxLayout,
    QVBoxLayout, QGridLayout, QFormLayout, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox,
    QPlainTextEdit, QLineEdit, QTabWidget, QListWidget, QListWidgetItem,
    QFileDialog, QMessageBox, QProgressBar, QSizePolicy, QScrollArea, QStackedWidget,
)

from label_renderer import (
    DOTS_PER_MM,
    LabelSpec,
    TextBlock,
    available_font_families,
    render_display_preview,
    render_label,
)
from block_layout import LayoutOverflow, align_blocks, space_blocks, uniform_font

VERSION = "1.2.0"
APP_TITLE = "小米标签打印机 /米家标签打印机 电脑端打印软件"
SOURCE_URL = "https://github.com/jasiek/xiaomi-mjbqdyj1-wc-reveng"
LOG = logging.getLogger("mijia-label")

STYLE = """
QWidget { color:#182a39; font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI'; font-size:13px; }
QMainWindow, QWidget#Root { background:#f2f5f7; }
QFrame#Card { background:#ffffff; border:1px solid #e1e8ec; border-radius:14px; }
QLabel { background:transparent; border:0; }
QLabel#Title { font-size:25px; font-weight:700; color:#152c37; }
QLabel#Subtitle { color:#71818a; font-size:12px; }
QLabel#Heading { font-size:16px; font-weight:700; }
QLabel#Eyebrow { color:#537078; font-size:11px; font-weight:700; }
QLabel#Status { background:#edf5f4; color:#27695f; border-radius:8px; padding:9px 10px; }
QLabel#Hint { color:#798a94; font-size:12px; }
QLabel#Notice { background:#eaf4f2; color:#245c53; padding:11px 14px; border-radius:8px; }
QPushButton { background:#ffffff; border:1px solid #d5dfe5; border-radius:7px; padding:8px 13px; font-weight:500; }
QPushButton:hover { background:#f0f6f5; border-color:#7faeaa; }
QPushButton:pressed { background:#e3eeec; }
QPushButton:disabled { color:#9aa8af; background:#f1f4f6; border-color:#e1e6ea; }
QPushButton#Primary { color:white; background:#12776d; border:1px solid #12776d; font-weight:700; }
QPushButton#Primary:hover { background:#0c665d; }
QPushButton#Primary:disabled { background:#afcac6; border-color:#afcac6; color:#f8fcfb; }
QPushButton#Print { color:white; background:#12776d; border:0; border-radius:9px; font-size:16px; font-weight:700; padding:13px 30px; }
QPushButton#Print:hover { background:#0c665d; }
QPushButton#Print:disabled { background:#afcac6; color:#f8fcfb; }
QPushButton#Chip { background:#f7f9fa; font-size:12px; padding:7px 9px; }
QWidget#Batch QPushButton { background:#edf6f3; color:#185f56; border-color:#cfe3dd; padding:6px 9px; }
QWidget#Batch QPushButton:hover { background:#d7ede6; border-color:#69a495; }
QWidget#Batch QPushButton:pressed { background:#c6e4da; }
QWidget#Batch QPushButton:disabled { background:#f5f7f8; color:#95a3aa; border-color:#e0e7eb; }
QWidget#Batch QPushButton#Undo { background:white; border-color:#dae3e7; }
QWidget#Batch QDoubleSpinBox { padding:5px 17px 5px 7px; }
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox { background:#fbfcfd; border:1px solid #d9e2e8; border-radius:7px; padding:7px 9px; selection-background-color:#c1e6df; selection-color:#153a34; }
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color:#23877a; background:#ffffff; }
QPlainTextEdit { font-size:16px; }
QComboBox::drop-down { border:0; width:24px; }
QComboBox QAbstractItemView { background:white; selection-background-color:#dcefe9; selection-color:#153a34; padding:4px; }
QSpinBox { padding-right:22px; min-width:55px; }
QDoubleSpinBox { padding-right:18px; min-width:57px; }
QListWidget { background:#f8fafb; border:1px solid #e1e8ec; border-radius:8px; padding:5px; outline:none; }
QListWidget::item { padding:10px 8px; border-radius:5px; }
QListWidget::item:selected { background:#dcefe9; color:#17483e; }
QListWidget::item:hover { background:#edf4f2; }
QCheckBox { spacing:7px; }
QCheckBox::indicator { width:16px; height:16px; }
QTabWidget::pane { border:0; background:white; }
QTabBar::tab { background:#f1f5f6; color:#6b7d87; border:0; padding:10px 24px; margin-right:5px; border-top-left-radius:7px; border-top-right-radius:7px; }
QTabBar::tab:selected { color:#146f63; background:#e7f3ef; font-weight:700; }
QProgressBar { border:0; background:#e8efed; height:5px; border-radius:2px; }
QProgressBar::chunk { background:#239584; border-radius:2px; }
QToolTip { background:#183d36; color:white; border:0; padding:6px; }
"""


def app_data_dir() -> Path:
    result = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    result.mkdir(parents=True, exist_ok=True)
    return result


def atomic_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".label-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def spec_from_dict(raw: dict) -> LabelSpec:
    if not isinstance(raw, dict):
        raise ValueError("模板内容格式不正确。")
    defaults = asdict(LabelSpec())
    unknown = set(raw) - set(defaults)
    if unknown:
        raise ValueError("模板包含本版本不支持的字段。")
    values = defaults | raw
    for key, expected in defaults.items():
        if type(values[key]) is not type(expected):
            raise ValueError(f"模板字段 {key} 的类型不正确。")
    if len(values["text_blocks"]) > 32:
        raise ValueError("一张标签最多支持 32 个文字块。")
    block_defaults = asdict(TextBlock())
    blocks = []
    for raw_block in values["text_blocks"]:
        if not isinstance(raw_block, dict) or set(raw_block) - set(block_defaults):
            raise ValueError("模板中的文字块格式不正确。")
        block_values = block_defaults | raw_block
        if any(type(block_values[k]) is not type(v) for k, v in block_defaults.items()):
            raise ValueError("模板中的文字块字段类型不正确。")
        blocks.append(TextBlock(**block_values))
    values["text_blocks"] = blocks
    return LabelSpec(**values)


def icon_pixmap(size=64):
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#12776d"))
    painter.drawRoundedRect(QRectF(0, 0, size, size), size * .24, size * .24)
    painter.setBrush(QColor("#ffffff"))
    painter.drawRoundedRect(QRectF(size*.22, size*.20, size*.56, size*.60), size*.055, size*.055)
    painter.setPen(QPen(QColor("#12776d"), size*.048, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for y, end in ((.39, .65), (.51, .65), (.63, .52)):
        painter.drawLine(int(size*.35), int(size*y), int(size*end), int(size*y))
    painter.end()
    return pixmap


def pil_to_pixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    return QPixmap.fromImage(QImage(rgba.tobytes(), rgba.width, rgba.height, rgba.width*4,
                                    QImage.Format.Format_RGBA8888).copy())


class LabelPreview(QWidget):
    blockSelected = Signal(int)
    blockMoved = Signal(int, int, int)
    blockResized = Signal(int, int, int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(166)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._image = None
        self.smooth = False
        self.length_mm = 40
        self.vertical = False
        self.error = ""
        self.blocks = []
        self.selected_block = -1
        self.interactive = True
        self._drag_index = -1
        self._drag_start = None
        self._drag_origin = None
        self._resize_corner = None

    def set_blocks(self, blocks, selected=-1, interactive=True):
        self.blocks = [
            b if isinstance(b, tuple) else (b.x_dots, b.y_dots, b.width_dots, b.height_dots)
            for b in blocks
        ]
        self.selected_block = selected if 0 <= selected < len(self.blocks) else -1
        self.interactive = interactive
        if not interactive or self._drag_index >= len(self.blocks):
            self._drag_index = -1
        self.update()

    def canvas_dots(self):
        length_dots = self.length_mm * 8
        return (96, length_dots) if self.vertical else (length_dots, 96)

    def _vertical_scale(self):
        return max(1.0, min((self.width()-80)/96, 2.2))

    def sync_canvas_height(self):
        if self.vertical:
            scale = self._vertical_scale()
            needed = max(240, round(self.length_mm * 8 * scale + 96))
            self.setMinimumHeight(needed)
        else:
            self.setMinimumHeight(166)

    def label_rect(self):
        dots_w, dots_h = self.canvas_dots()
        if self.vertical:
            scale = self._vertical_scale()
        else:
            scale = max(.01, min((self.width()-80)/dots_w, (self.height()-74)/dots_h, 3.0))
        width, height = dots_w*scale, dots_h*scale
        return QRectF((self.width()-width)/2, (self.height()-height)/2-18, width, height)

    def block_rect(self, index):
        target = self.label_rect()
        dots_w, _ = self.canvas_dots()
        scale = target.width()/dots_w
        x, y, width, height = self.blocks[index]
        return QRectF(target.left()+x*scale, target.top()+y*scale, width*scale, height*scale)

    def _hit_corner(self, point):
        if not self.interactive or self._image is None or not 0 <= self.selected_block < len(self.blocks):
            return None
        r = self.block_rect(self.selected_block)
        tol = 7
        for corner, cx, cy in (
            ("nw", r.left(), r.top()),
            ("ne", r.right(), r.top()),
            ("sw", r.left(), r.bottom()),
            ("se", r.right(), r.bottom()),
        ):
            if abs(point.x() - cx) <= tol and abs(point.y() - cy) <= tol:
                return corner
        return None

    @staticmethod
    def _corner_cursor(corner):
        return Qt.CursorShape.SizeFDiagCursor if corner in ("nw", "se") else Qt.CursorShape.SizeBDiagCursor

    def _hit_block(self, point):
        if not self.interactive or self._image is None:
            return -1
        for index in reversed(range(len(self.blocks))):
            if self.block_rect(index).adjusted(-3, -3, 3, 3).contains(point):
                return index
        return -1

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            corner = self._hit_corner(event.position())
            if corner is not None:
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._drag_index = self.selected_block
                self._drag_start = event.position()
                self._drag_origin = self.blocks[self.selected_block]
                self._resize_corner = corner
                self.setCursor(self._corner_cursor(corner))
                event.accept()
                return
            index = self._hit_block(event.position())
            if index >= 0:
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self._drag_index = index
                self._drag_start = event.position()
                self._drag_origin = self.blocks[index][:2]
                self._resize_corner = None
                self.selected_block = index
                self.blockSelected.emit(index)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.interactive and self._drag_index >= 0 and self._drag_start is not None:
            dots_w, dots_h = self.canvas_dots()
            scale = self.label_rect().width()/dots_w
            delta = event.position()-self._drag_start
            index = self._drag_index
            dx, dy = round(delta.x()/scale), round(delta.y()/scale)
            if self._resize_corner is not None:
                ox, oy, ow, oh = self._drag_origin
                left, top, right, bottom = ox, oy, ox + ow, oy + oh
                if "w" in self._resize_corner:
                    left = max(0, min(right - 8, ox + dx))
                if "e" in self._resize_corner:
                    right = max(left + 8, min(dots_w, ox + ow + dx))
                if "n" in self._resize_corner:
                    top = max(0, min(bottom - 8, oy + dy))
                if "s" in self._resize_corner:
                    bottom = max(top + 8, min(dots_h, oy + oh + dy))
                self.blockResized.emit(index, left, top, right - left, bottom - top)
                event.accept()
                return
            _, _, width, height = self.blocks[index]
            x = max(0, min(dots_w-width, self._drag_origin[0]+dx))
            y = max(0, min(dots_h-height, self._drag_origin[1]+dy))
            self.blockMoved.emit(index, x, y)
            event.accept()
            return
        corner = self._hit_corner(event.position())
        if corner is not None:
            self.setCursor(self._corner_cursor(corner))
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._hit_block(event.position()) >= 0
                           else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_index = -1
        self._drag_start = self._drag_origin = self._resize_corner = None
        corner = self._hit_corner(event.position())
        if corner is not None:
            self.setCursor(self._corner_cursor(corner))
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._hit_block(event.position()) >= 0
                           else Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        delta = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                 Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}.get(event.key())
        if self.interactive and delta and 0 <= self.selected_block < len(self.blocks):
            index = self.selected_block
            x, y, width, height = self.blocks[index]
            dots_w, dots_h = self.canvas_dots()
            step = 8 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.blockMoved.emit(index, max(0, min(dots_w-width, x+delta[0]*step)),
                                 max(0, min(dots_h-height, y+delta[1]*step)))
            event.accept()
            return
        super().keyPressEvent(event)

    def set_label(self, result, error="", display_image=None, smooth=False):
        self._image = pil_to_pixmap(display_image if display_image is not None else result.image) if result else None
        self.smooth = smooth
        self.error = error
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(0, 0, -1, -1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f4f7f9"))
        painter.drawRoundedRect(bounds, 10, 10)
        painter.setPen(QPen(QColor("#dfe7ec"), 1))
        for y in range(18, self.height(), 18):
            for x in range(18, self.width(), 18):
                painter.drawPoint(x, y)
        if self._image is None:
            painter.setPen(QColor("#809199"))
            painter.drawText(self.rect().adjusted(24, 20, -24, -20), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                             self.error or "输入内容，查看标签效果")
            return
        target = self.label_rect()
        painter.setBrush(QColor(25, 49, 58, 20))
        painter.drawRoundedRect(target.adjusted(-9, -7, 9, 11), 8, 8)
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawRoundedRect(target.adjusted(-8, -9, 8, 9), 7, 7)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.smooth)
        painter.drawPixmap(target, self._image, QRectF(self._image.rect()))
        # Selection outlines are editor-only; PNG and printer bytes use the
        # unadorned renderer image.
        for index in range(len(self.blocks)):
            block_rect = self.block_rect(index)
            selected = index == self.selected_block
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#087f71" if selected else "#a8c8c0"), 2 if selected else 1,
                                Qt.PenStyle.SolidLine if selected else Qt.PenStyle.DashLine))
            painter.drawRect(block_rect)
            badge = QRectF(block_rect.left(), block_rect.top()-15, 20, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#12776d" if selected else "#6d9990"))
            painter.drawRoundedRect(badge, 3, 3)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(index+1))
            if selected:
                hs = 7.0
                painter.setBrush(Qt.GlobalColor.white)
                painter.setPen(QPen(QColor("#087f71"), 1.5))
                for cx, cy in (
                    (block_rect.left(), block_rect.top()),
                    (block_rect.right(), block_rect.top()),
                    (block_rect.left(), block_rect.bottom()),
                    (block_rect.right(), block_rect.bottom()),
                ):
                    painter.drawRect(QRectF(cx - hs/2, cy - hs/2, hs, hs))
        painter.setPen(QPen(QColor("#94a8b0"), 1))
        y = target.bottom()+29
        painter.drawLine(int(target.left()), int(y), int(target.right()), int(y))
        for x in (target.left(), target.right()):
            painter.drawLine(int(x), int(y-4), int(x), int(y+4))
        painter.setPen(QColor("#6f858f"))
        dim_text = f"12 mm  ×  {self.length_mm} mm" if self.vertical else f"{self.length_mm} mm  ×  12 mm"
        painter.drawText(QRectF(target.left(), y+2, target.width(), 22), Qt.AlignmentFlag.AlignCenter,
                         dim_text)


def heading(text, name="Heading"):
    label = QLabel(text)
    label.setObjectName(name)
    return label


def button(text, callback=None, kind=None):
    result = QPushButton(text)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        result.setObjectName(kind)
    if callback:
        result.clicked.connect(callback)
    return result


def card():
    result = QFrame()
    result.setObjectName("Card")
    return result


class MainWindow(QMainWindow):
    def __init__(self, offline=False, data_dir=None):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(QIcon(icon_pixmap()))
        self.resize(1240, 920)
        self.setMinimumSize(1100, 850)
        self.data_dir = data_dir or app_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.last_result = None
        self.last_state = {"connected": False}
        self.busy = None
        self.poll_pending = False
        self.closing = False
        self.restoring = True
        self.last_address = ""
        self.last_device_name = ""
        self.qr_caption_x_dots = -1
        self.qr_caption_y_dots = -1
        self.bridge = None
        self.text_blocks = [self._legacy_block(LabelSpec())]
        self.active_block = 0
        self.layout_history = []
        self._last_length_dots = 320
        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(160)
        self.render_timer.timeout.connect(self.render_preview)
        self._build_ui()
        self._load_active_controls()
        self.restoring = False
        self._restore()
        self.render_preview()
        if not offline:
            from async_bridge import AsyncBridge
            self.bridge = AsyncBridge(self)
            self.bridge.result.connect(self._operation_done)
            self.bridge.error.connect(self._operation_error)
            self.bridge.state_changed.connect(self._state_changed)
            self.bridge.progress.connect(self._progress)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(12000)
        self.poll_timer.timeout.connect(self._poll)
        self.poll_timer.start()
        self._enable_controls()

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 22, 24, 18)
        outer.setSpacing(12)

        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(icon_pixmap(46))
        header.addWidget(icon)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(heading("标签工坊", "Title"))
        titles.addWidget(heading("米家标签打印机 · Windows 桌面版", "Subtitle"))
        header.addLayout(titles)
        header.addStretch()
        header.addWidget(heading("MJBQDYJ1-WC  /  v"+VERSION, "Subtitle"))
        header.addSpacing(12)
        header.addWidget(button("使用帮助", self.show_help))
        outer.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(14)
        device = card()
        device.setFixedWidth(257)
        dl = QVBoxLayout(device)
        dl.setContentsMargins(18, 18, 18, 18)
        dl.setSpacing(12)
        dl.addWidget(heading("我的打印机"))
        self.status = heading("○  尚未连接", "Status")
        self.status.setWordWrap(True)
        dl.addWidget(self.status)
        self.scan_button = button("搜索附近的打印机", self.scan)
        dl.addWidget(self.scan_button)
        self.devices = QListWidget()
        self.devices.setMinimumHeight(102)
        self.devices.setMaximumHeight(150)
        self.devices.setToolTip("只显示可能的米家标签打印机；连接时会核对服务。")
        self.devices.itemSelectionChanged.connect(self._enable_controls)
        dl.addWidget(self.devices)
        self.device_hint = heading("开机后放在电脑旁边，再点击搜索。", "Hint")
        self.device_hint.setWordWrap(True)
        dl.addWidget(self.device_hint)
        self.connect_button = button("连接选中的打印机", self.toggle_connection, "Primary")
        dl.addWidget(self.connect_button)
        self.battery = heading("电量 —    ·    状态待连接", "Hint")
        self.battery.setWordWrap(True)
        dl.addWidget(self.battery)
        left.addWidget(device)

        presets = card()
        self.presets_panel = presets
        presets.setFixedWidth(257)
        pl = QVBoxLayout(presets)
        pl.setContentsMargins(18, 16, 18, 16)
        pl.setSpacing(10)
        pl.addWidget(heading("从常用标签开始"))
        for name, text, length in (
            ("线缆标记", "USB-C\n设备连接线", 40),
            ("收纳分类", "电子元件\n电阻 · 电容 · 接插件", 55),
            ("日期标签", "记录日期\n"+date.today().isoformat(), 40),
        ):
            pl.addWidget(button(name, lambda checked=False, t=text, n=length: self.preset(t, n), "Chip"))
        left.addWidget(presets)
        left.addStretch()
        detail = heading("蓝牙 BLE 直连\n标签编辑和打印在本机完成", "Hint")
        detail.setContentsMargins(5, 0, 0, 0)
        left.addWidget(detail)
        body.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(10)
        preview_card = card()
        pv = QVBoxLayout(preview_card)
        pv.setContentsMargins(20, 16, 20, 14)
        pv.setSpacing(8)
        preview_header = QHBoxLayout()
        preview_header.addWidget(heading("标签预览"))
        preview_header.addSpacing(8)
        self.preview_mode = QComboBox()
        self.preview_mode.addItem("清晰预览", "smooth")
        self.preview_mode.addItem("打印像素", "pixels")
        self.preview_mode.setToolTip("清晰预览让屏幕文字更平滑；打印像素显示实际发送的黑白点阵。此选项只影响屏幕显示。")
        self.preview_mode.currentIndexChanged.connect(lambda: self.render_preview() if not self.restoring else None)
        preview_header.addWidget(self.preview_mode)
        self.rotate_button = button("↻ 横排打印", self.toggle_orientation)
        self.rotate_button.setCheckable(True)
        self.rotate_button.setToolTip("旋转画布 90° 以支持竖排打印")
        preview_header.addWidget(self.rotate_button)
        preview_header.addStretch()
        self.size_label = heading("320 × 96 dots  ·  热敏黑白", "Hint")
        preview_header.addWidget(self.size_label)
        pv.addLayout(preview_header)
        self.preview = LabelPreview()
        self.preview.blockSelected.connect(self.select_block)
        self.preview.blockMoved.connect(self.move_text_block)
        self.preview.blockResized.connect(self.resize_text_block)
        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.preview_scroll.setWidget(self.preview)
        pv.addWidget(self.preview_scroll, 1)
        self.render_hint = heading("预览与发送到打印机的黑白图像一致。", "Hint")
        self.render_hint.setWordWrap(True)
        pv.addWidget(self.render_hint)
        self.batch_panel = self._build_batch_panel()
        pv.addWidget(self.batch_panel)
        right.addWidget(preview_card, 1)

        editor = card()
        self.editor_panel = editor
        el = QVBoxLayout(editor)
        el.setContentsMargins(20, 16, 20, 16)
        el.setSpacing(9)
        actions = QHBoxLayout()
        actions.addWidget(heading("编辑标签"))
        actions.addStretch()
        actions.addWidget(button("打开模板", self.load_template))
        actions.addWidget(button("保存模板", self.save_template))
        self.export_button = button("导出 PNG", self.export_png)
        actions.addWidget(self.export_button)
        el.addLayout(actions)

        block_tools = QHBoxLayout()
        block_tools.setSpacing(6)
        self.block_selector = QComboBox()
        self.block_selector.setMinimumWidth(150)
        self.block_selector.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.block_selector.currentIndexChanged.connect(self.select_block)
        block_tools.addWidget(self.block_selector, 1)
        self.add_block_button = button("＋ 添加文字", lambda: self.add_element("text"), "Chip")
        self.add_qr_button = button("＋ 添加二维码", lambda: self.add_element("qr"), "Chip")
        self.add_image_button = button("＋ 添加图片", lambda: self.add_element("image"), "Chip")
        self.duplicate_block_button = button("复制", self.duplicate_text_block, "Chip")
        self.delete_block_button = button("删除", self.delete_text_block, "Chip")
        block_tools.addWidget(self.add_block_button)
        block_tools.addWidget(self.add_qr_button)
        block_tools.addWidget(self.add_image_button)
        block_tools.addWidget(self.duplicate_block_button)
        block_tools.addWidget(self.delete_block_button)
        block_tools.addWidget(button("左右均分", lambda: self.arrange_text_blocks(True), "Chip"))
        block_tools.addWidget(button("上下均分", lambda: self.arrange_text_blocks(False), "Chip"))
        el.addLayout(block_tools)

        self.element_stack = QStackedWidget()

        text_panel = QWidget()
        tl = QVBoxLayout(text_panel)
        tl.setContentsMargins(0, 6, 0, 0)
        tl.setSpacing(10)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("输入当前文字块的内容，回车换行…")
        self.text.setFixedHeight(72)
        self.text.setPlainText(LabelSpec().text)
        self.text.textChanged.connect(self._changed)
        tl.addWidget(self.text)
        typography = QHBoxLayout()
        self.font = QComboBox()
        families = available_font_families()
        self.font.addItems(families)
        self.font.setFixedWidth(122)
        if len(families) > 4:
            self.font.view().setMinimumWidth(240)
        typography.addWidget(self.font)
        typography.addWidget(QLabel("字号"))
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 72)
        self.font_size.setValue(32)
        self.font_size.setSuffix(" px")
        typography.addWidget(self.font_size)
        self.bold = QCheckBox("加粗")
        self.bold.setChecked(True)
        typography.addWidget(self.bold)
        self.align = QComboBox()
        self.align.addItems(["居中", "左对齐", "右对齐"])
        typography.addWidget(self.align)
        self.autofit = QCheckBox("自动缩小字号")
        self.autofit.setChecked(True)
        self.autofit.setToolTip("内容超出当前文字框时缩小字号；关闭后会提示溢出。")
        typography.addWidget(self.autofit)
        typography.addStretch()
        typography.addWidget(button("插入日期", lambda: self.text.insertPlainText(date.today().isoformat()), "Chip"))
        tl.addLayout(typography)
        self.element_stack.addWidget(text_panel)

        qr_panel = QWidget()
        ql = QFormLayout(qr_panel)
        ql.setContentsMargins(0, 8, 0, 0)
        ql.setSpacing(10)
        self.qr_data = QLineEdit("https://mi.com")
        self.qr_data.setMaxLength(1024)
        self.qr_data.setPlaceholderText("短网址、编号或文字")
        ql.addRow("二维码内容", self.qr_data)
        tip = heading("纸带较窄，请使用短内容；可拖动或在下方调整二维码框位置与尺寸，打印后用手机验证识读。", "Hint")
        tip.setWordWrap(True)
        ql.addRow(tip)
        self.element_stack.addWidget(qr_panel)

        image_panel = QWidget()
        il = QVBoxLayout(image_panel)
        il.setContentsMargins(0, 8, 0, 0)
        il.setSpacing(8)
        image_row = QHBoxLayout()
        image_row.addWidget(button("选择本地图片", self.choose_image))
        image_row.addWidget(button("清空", self.clear_image, "Chip"))
        self.image_label = heading("支持 PNG / JPG / BMP / WebP", "Hint")
        self.image_label.setWordWrap(True)
        image_row.addWidget(self.image_label, 1)
        il.addLayout(image_row)
        contrast_row = QHBoxLayout()
        contrast_row.addWidget(QLabel("黑白阈值"))
        self.threshold = QSpinBox()
        self.threshold.setRange(0, 255)
        self.threshold.setValue(160)
        contrast_row.addWidget(self.threshold)
        self.dither = QCheckBox("照片抖动")
        self.dither.setToolTip("用黑白点表现灰度；文字和图标通常关闭此项。")
        contrast_row.addWidget(self.dither)
        contrast_row.addStretch()
        il.addLayout(contrast_row)
        il.addWidget(heading("图片按比例缩放，透明背景自动铺白。", "Hint"))
        il.addStretch()
        self.element_stack.addWidget(image_panel)

        el.addWidget(self.element_stack)

        geometry = QHBoxLayout()
        geometry.setSpacing(8)
        for name, title in (("block_x", "X"), ("block_y", "Y"),
                            ("block_width", "宽"), ("block_height", "高")):
            geometry.addWidget(QLabel(title))
            control = QDoubleSpinBox()
            control.setDecimals(3)
            control.setSingleStep(.125)
            control.setRange(0 if name in {"block_x", "block_y"} else 1, 150)
            control.setSuffix(" mm")
            control.setToolTip("坐标从标签左上角开始；1 点 = 0.125 mm。")
            control.valueChanged.connect(self._changed)
            setattr(self, name, control)
            geometry.addWidget(control, 1)
        el.addLayout(geometry)

        paper = QHBoxLayout()
        paper.setSpacing(12)
        paper.addWidget(QLabel("标签长度"))
        self.length = QSpinBox()
        self.length.setRange(10, 150)
        self.length.setValue(40)
        self.length.setSuffix(" mm")
        paper.addWidget(self.length)
        self.margin_label = QLabel("留白")
        paper.addWidget(self.margin_label)
        self.margin = QSpinBox()
        self.margin.setRange(0, 16)
        self.margin.setValue(6)
        self.margin.setSuffix(" px")
        paper.addWidget(self.margin)
        paper.addWidget(heading("1 打印点 = 0.125 mm", "Hint"))
        paper.addStretch()
        el.addLayout(paper)
        right.addWidget(editor)

        self.notice = heading("先编辑标签，再搜索并连接打印机。", "Notice")
        self.notice.setWordWrap(True)
        feedback = QHBoxLayout()
        feedback.addWidget(self.notice, 1)
        self._extend_horizontal = True
        self.extend_button = button("加长并等距", lambda: self.distribute_blocks(self._extend_horizontal, extend=True), "Primary")
        self.extend_button.hide()
        feedback.addWidget(self.extend_button)
        right.addLayout(feedback)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("打印份数"))
        self.copies = QSpinBox()
        self.copies.setRange(1, 20)
        self.copies.setValue(1)
        bottom.addWidget(self.copies)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedWidth(100)
        self.progress_bar.hide()
        bottom.addWidget(self.progress_bar)
        bottom.addStretch()
        bottom.addWidget(heading("可打印宽度 12 mm", "Hint"))
        self.macro_button = button("⇩ 保存为机身宏", self.save_macro)
        self.macro_button.setToolTip("将当前标签写入打印机，双击机身按键即可离线打印。")
        bottom.addWidget(self.macro_button)
        self.print_button = button("打印标签", self.print_label, "Print")
        self.print_button.setMinimumWidth(164)
        bottom.addWidget(self.print_button)
        right.addLayout(bottom)
        body.addLayout(right, 1)
        outer.addLayout(body, 1)

        for control in (self.font, self.align):
            control.currentIndexChanged.connect(self._changed)
        for control in (self.font_size, self.length, self.margin, self.threshold):
            control.valueChanged.connect(self._changed)
        for control in (self.bold, self.autofit, self.dither):
            control.toggled.connect(self._changed)
        self.qr_data.textChanged.connect(self._changed)

    def _build_batch_panel(self):
        panel = QWidget()
        panel.setObjectName("Batch")
        row = QHBoxLayout(panel)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        row.addWidget(heading("全部文字", "Eyebrow"))
        self.uniform_button = button("统一字体", self.unify_font)
        self.uniform_button.setToolTip("以选中块为准，统一字体、字号、加粗及自动缩小设置。需要缩小时，所有块使用同一字号。")
        row.addWidget(self.uniform_button)
        row.addStretch()
        row.addWidget(QLabel("框间距"))
        self.gap = QDoubleSpinBox()
        self.gap.setAccessibleName("文字框间距（毫米）")
        self.gap.setDecimals(3)
        self.gap.setRange(0, 150)
        self.gap.setSingleStep(1 / DOTS_PER_MM)
        self.gap.setSuffix(" mm")
        self.gap.setFixedWidth(109)
        self.gap.setToolTip("两个相邻文字框边缘之间的空隙。0 表示紧挨，按 0.125 mm 取整。")
        self.gap.editingFinished.connect(self._snap_gap)
        self.gap.valueChanged.connect(lambda: self.extend_button.hide())
        row.addWidget(self.gap)
        self.hspace_button = button("横向等距", lambda: self.distribute_blocks(True))
        self.vspace_button = button("纵向等距", lambda: self.distribute_blocks(False))
        self.hspace_button.setToolTip("按从左到右的顺序排开，只调整 X，保留框宽。")
        self.vspace_button.setToolTip("按从上到下的顺序排开，只调整 Y，保留框高。")
        row.addWidget(self.hspace_button)
        row.addWidget(self.vspace_button)
        row.addStretch()
        self.edge_buttons = {}
        for edge, label, tip in (
            ("top", "上对齐", "对齐到最高的框顶，文字也贴齐框顶"),
            ("center", "垂直居中", "各框对齐到整组的中线，文字在框内居中"),
            ("bottom", "下对齐", "对齐到最低的框底，文字也贴齐框底"),
        ):
            choice = button(label, lambda checked=False, e=edge: self.align_all(e))
            choice.setToolTip(tip + "。横向位置和框大小不变。")
            self.edge_buttons[edge] = choice
            row.addWidget(choice)
        row.addStretch()
        self.undo_layout_button = button("撤销排版", self.undo_layout, "Undo")
        self.undo_layout_button.setToolTip("逐步撤销本栏的操作。单独编辑、拖动或更换标签后清空记录。")
        row.addWidget(self.undo_layout_button)
        return panel

    @staticmethod
    def _legacy_blocks(spec):
        cw, ch = (96, spec.length_mm*8) if spec.vertical else (spec.length_mm*8, 96)
        m = spec.margin_dots
        if spec.mode == "qr":
            qr_size = max(24, min(cw-2*m, ch-2*m))
            blocks = [TextBlock(kind="qr", qr_data=spec.qr_data or "https://mi.com",
                                x_dots=m, y_dots=m, width_dots=qr_size, height_dots=qr_size)]
            if spec.qr_caption:
                blocks.append(TextBlock(
                    kind="text", text=spec.qr_caption,
                    x_dots=m if spec.vertical else min(m+qr_size+4, cw-16),
                    y_dots=min(m+qr_size+4, ch-16) if spec.vertical else m,
                    width_dots=cw-2*m if spec.vertical else max(16, cw-2*m-qr_size-4),
                    height_dots=max(16, ch-2*m-qr_size-4) if spec.vertical else ch-2*m,
                    font_family=spec.font_family, font_px=spec.font_px,
                    bold=spec.bold, align=spec.align, autofit=spec.autofit,
                ))
            return blocks
        if spec.mode == "image":
            return [TextBlock(kind="image", image_path=spec.image_path,
                              threshold=spec.threshold, dither=spec.dither,
                              x_dots=m, y_dots=m, width_dots=cw-2*m, height_dots=ch-2*m)]
        return [MainWindow._legacy_block(spec)]

    @staticmethod
    def _legacy_block(spec):
        cw, ch = (96, spec.length_mm*8) if spec.vertical else (spec.length_mm*8, 96)
        return TextBlock(text=spec.text, x_dots=spec.margin_dots, y_dots=spec.margin_dots,
                         width_dots=cw-2*spec.margin_dots,
                         height_dots=ch-2*spec.margin_dots, font_family=spec.font_family,
                         font_px=spec.font_px, bold=spec.bold, align=spec.align, autofit=spec.autofit)

    def _canvas_dots(self):
        length_dots = self.length.value() * 8
        return (96, length_dots) if self.rotate_button.isChecked() else (length_dots, 96)

    def toggle_orientation(self):
        if self.restoring or self.busy == "print_raster":
            return
        self._reset_layout_history()
        self._sync_active_block()
        vertical = self.rotate_button.isChecked()
        self.rotate_button.setText("↻ 竖排打印" if vertical else "↻ 横排打印")
        for block in self.text_blocks:
            block.x_dots, block.y_dots = block.y_dots, block.x_dots
            block.width_dots, block.height_dots = block.height_dots, block.width_dots
        self._clamp_blocks()
        self._load_active_controls()
        self.render_preview()

    def _sync_active_block(self):
        if not self.text_blocks or not 0 <= self.active_block < len(self.text_blocks):
            return
        block = self.text_blocks[self.active_block]
        updates = dict(
            x_dots=round(self.block_x.value()*8),
            y_dots=round(self.block_y.value()*8),
            width_dots=round(self.block_width.value()*8),
            height_dots=round(self.block_height.value()*8),
        )
        if block.kind == "text":
            updates.update(
                text=self.text.toPlainText(),
                font_family=self.font.currentText(),
                font_px=self.font_size.value(),
                bold=self.bold.isChecked(),
                align=("center", "left", "right")[self.align.currentIndex()],
                autofit=self.autofit.isChecked(),
            )
        elif block.kind == "qr":
            updates["qr_data"] = self.qr_data.text()
        elif block.kind == "image":
            updates.update(
                threshold=self.threshold.value(),
                dither=self.dither.isChecked(),
            )
        self.text_blocks[self.active_block] = replace(block, **updates)

    def _clamp_blocks(self):
        width, height = self._canvas_dots()
        for block in self.text_blocks:
            block.width_dots = max(8, min(width, block.width_dots))
            block.height_dots = max(8, min(height, block.height_dots))
            block.x_dots = max(0, min(width-block.width_dots, block.x_dots))
            block.y_dots = max(0, min(height-block.height_dots, block.y_dots))

    def _refresh_block_selector(self):
        previous = self.block_selector.blockSignals(True)
        try:
            self.block_selector.clear()
            for index, block in enumerate(self.text_blocks):
                if block.kind == "qr":
                    title = block.qr_data.strip() or "空白"
                    label = f"{index+1}. [二维码] {title[:14]}"+("…" if len(title) > 14 else "")
                elif block.kind == "image":
                    title = Path(block.image_path).name if block.image_path else "未选择"
                    label = f"{index+1}. [图片] {title[:14]}"+("…" if len(title) > 14 else "")
                else:
                    title = " ".join(block.text.split()) or "空白文字"
                    label = f"{index+1}. [文字] {title[:14]}"+("…" if len(title) > 14 else "")
                self.block_selector.addItem(label)
            self.block_selector.setCurrentIndex(self.active_block)
        finally:
            self.block_selector.blockSignals(previous)

    def _update_geometry_controls(self):
        was_restoring, self.restoring = self.restoring, True
        try:
            block = self.text_blocks[self.active_block]
            cw, ch = self._canvas_dots()
            for control, value, maximum, minimum in (
                (self.block_x, block.x_dots, cw-block.width_dots, 0),
                (self.block_y, block.y_dots, ch-block.height_dots, 0),
                (self.block_width, block.width_dots, cw-block.x_dots, 8),
                (self.block_height, block.height_dots, ch-block.y_dots, 8),
            ):
                control.setRange(minimum/8, maximum/8)
                control.setValue(value/8)
        finally:
            self.restoring = was_restoring

    def _load_active_controls(self):
        was_restoring, self.restoring = self.restoring, True
        try:
            block = self.text_blocks[self.active_block]
            self.element_stack.setCurrentIndex(("text", "qr", "image").index(block.kind))
            self.text.setPlainText(block.text)
            self.font.setCurrentText(block.font_family)
            self.font_size.setValue(block.font_px)
            self.bold.setChecked(block.bold)
            self.align.setCurrentIndex(("center", "left", "right").index(block.align))
            self.autofit.setChecked(block.autofit)
            self.qr_data.setText(block.qr_data)
            self.image_label.setText(Path(block.image_path).name if block.image_path else "支持 PNG / JPG / BMP / WebP")
            self.threshold.setValue(block.threshold)
            self.dither.setChecked(block.dither)
            self._update_geometry_controls()
            self._refresh_block_selector()
        finally:
            self.restoring = was_restoring

    def select_block(self, index):
        if self.restoring or self.busy == "print_raster" or not 0 <= index < len(self.text_blocks):
            return
        self._sync_active_block()
        self.active_block = index
        self._load_active_controls()
        self.render_preview()

    def add_text_block(self):
        self.add_element("text")

    def add_element(self, kind="text"):
        if self.busy == "print_raster" or len(self.text_blocks) >= 32:
            return
        self._reset_layout_history()
        self._sync_active_block()
        margin = self.margin.value()
        width, height = self._canvas_dots()
        vertical = self.rotate_button.isChecked()
        first = self.text_blocks[0]
        split_first = kind == "text" and len(self.text_blocks) == 1 and (
            first.x_dots, first.y_dots, first.width_dots, first.height_dots
        ) == (margin, margin, width-2*margin, height-2*margin)
        old = self.text_blocks[self.active_block]
        if kind in {"qr", "image"}:
            side = max(24, min(84, width-2*margin, height-2*margin))
            new_w = new_h = side
        else:
            new_w = width-2*margin if vertical else min(140, width-2*margin)
            new_h = min(140, height-2*margin) if vertical else height-2*margin
        new = TextBlock(
            kind=kind,
            text="新文字",
            qr_data="https://mi.com" if kind == "qr" else "",
            font_family=old.font_family,
            valign=old.valign,
            width_dots=new_w,
            height_dots=new_h,
            x_dots=margin,
            y_dots=margin,
        )
        if not split_first:
            new.x_dots = min(old.x_dots+8, max(0, width-new.width_dots))
            new.y_dots = min(old.y_dots+8, max(0, height-new.height_dots))
        self.text_blocks.append(new)
        self.active_block = len(self.text_blocks)-1
        self._load_active_controls()
        if split_first:
            self.arrange_text_blocks(not vertical)
        else:
            self.render_preview()
        if kind == "text":
            self.text.setFocus()
            self.text.selectAll()
        elif kind == "qr":
            self.qr_data.setFocus()
            self.qr_data.selectAll()

    def duplicate_text_block(self):
        if self.busy == "print_raster" or len(self.text_blocks) >= 32:
            return
        self._reset_layout_history()
        self._sync_active_block()
        block = replace(self.text_blocks[self.active_block])
        cw, ch = self._canvas_dots()
        block.x_dots = min(block.x_dots+8, cw-block.width_dots)
        block.y_dots = min(block.y_dots+8, ch-block.height_dots)
        self.text_blocks.append(block)
        self.active_block = len(self.text_blocks)-1
        self._load_active_controls()
        self.render_preview()

    def delete_text_block(self):
        if self.busy == "print_raster" or len(self.text_blocks) <= 1:
            return
        self._reset_layout_history()
        del self.text_blocks[self.active_block]
        self.active_block = min(self.active_block, len(self.text_blocks)-1)
        self._load_active_controls()
        self.render_preview()

    def arrange_text_blocks(self, horizontal):
        if self.busy == "print_raster":
            return
        self._sync_active_block()
        count, margin, gap = len(self.text_blocks), self.margin.value(), 4
        cw, ch = self._canvas_dots()
        total = (cw if horizontal else ch)-2*margin
        cell = (total-gap*(count-1))//count
        if cell < 8:
            self._notice("这个方向放不下所有文字块，请增加标签长度或减少文字块。", True)
            return
        self._reset_layout_history()
        for index, block in enumerate(self.text_blocks):
            block.x_dots = margin+index*(cell+gap) if horizontal else margin
            block.y_dots = margin if horizontal else margin+index*(cell+gap)
            block.width_dots = cell if horizontal else cw-2*margin
            block.height_dots = ch-2*margin if horizontal else cell
        self._load_active_controls()
        self.render_preview()

    def _can_layout(self):
        return not self.restoring and self.busy != "print_raster"

    def _gap_dots(self):
        return int(self.gap.value() * DOTS_PER_MM + .5)

    def _snap_gap(self):
        self.gap.setValue(self._gap_dots() / DOTS_PER_MM)
        self._save_draft()

    def _reset_layout_history(self):
        self.layout_history.clear()
        self.undo_layout_button.setEnabled(False)
        self.extend_button.hide()

    def _show_layout(self, blocks, length):
        self.restoring = True
        try:
            self.length.setValue(length)
            self._last_length_dots = length * DOTS_PER_MM
            self.text_blocks = blocks
            self._load_active_controls()
        finally:
            self.restoring = False
        self.render_preview()

    def _apply_layout(self, blocks, message, length=None):
        length = self.length.value() if length is None else length
        if blocks != self.text_blocks or length != self.length.value():
            self.layout_history.append((self.text_blocks, self.length.value()))
            self.layout_history = self.layout_history[-20:]
            self._show_layout(blocks, length)
        elif self.render_timer.isActive():
            self.render_preview()
        self._notice(message)

    def undo_layout(self):
        if self._can_layout() and self.layout_history:
            self._show_layout(*self.layout_history.pop())
            self._notice("已撤销上一步排版。")

    def unify_font(self):
        if not self._can_layout() or len(self.text_blocks) < 2:
            return
        spec = self.spec()
        try:
            blocks = uniform_font(spec, self.active_block)
        except ValueError as exc:
            self._notice(f"未更改字体。{exc}", True)
            return
        px = blocks[0].font_px
        note = f"已统一为{blocks[0].font_family} {px} px。"
        if px < spec.font_px:
            note += f"为完整显示所有内容，字号已从 {spec.font_px} px 同步缩小。"
        self._apply_layout(blocks, note)

    def distribute_blocks(self, horizontal, extend=False):
        if not self._can_layout() or len(self.text_blocks) < 2:
            return
        self._sync_active_block()
        self._snap_gap()
        gap, length = self._gap_dots(), self.length.value()
        vertical = self.rotate_button.isChecked()
        try:
            blocks = space_blocks(self.text_blocks, length, gap, horizontal, vertical=vertical)
        except LayoutOverflow as exc:
            can_extend = exc.length_mm is not None and exc.length_mm <= self.length.maximum()
            if not (extend and can_extend):
                self._notice(str(exc), True)
                if can_extend:
                    self._extend_horizontal = horizontal
                    self.extend_button.setText(f"加长至 {exc.length_mm} mm 并等距")
                    self.extend_button.show()
                return
            length = exc.length_mm
            blocks = space_blocks(self.text_blocks, length, gap, horizontal, vertical=vertical)
        axis = "横向" if horizontal else "纵向"
        self._apply_layout(blocks, f"已按{axis}排列 {len(blocks)} 个文字框，框间距 {self.gap.value():g} mm。", length)

    def align_all(self, edge):
        if not self._can_layout():
            return
        self._sync_active_block()
        blocks = align_blocks(self.text_blocks, edge)
        self._apply_layout(blocks, f"已将 {len(blocks)} 个文字框及框内文字{self.edge_buttons[edge].text()}。")

    def reset_qr_caption_position(self):
        if self.busy == "print_raster":
            return
        self.qr_caption_x_dots = -1
        self.qr_caption_y_dots = -1
        self.render_preview()

    def move_text_block(self, index, x, y):
        if self.busy == "print_raster" or not 0 <= index < len(self.text_blocks):
            return
        if self.active_block != index:
            self.select_block(index)
        self._sync_active_block()
        block = self.text_blocks[index]
        if (block.x_dots, block.y_dots) != (x, y):
            self._reset_layout_history()
        cw, ch = self._canvas_dots()
        block.x_dots = max(0, min(cw-block.width_dots, x))
        block.y_dots = max(0, min(ch-block.height_dots, y))
        self._update_geometry_controls()
        self.render_preview()

    def resize_text_block(self, index, x, y, width, height):
        if self.busy == "print_raster" or not 0 <= index < len(self.text_blocks):
            return
        if self.active_block != index:
            self.select_block(index)
        self._sync_active_block()
        block = self.text_blocks[index]
        cw, ch = self._canvas_dots()
        w = max(8, min(cw, width))
        h = max(8, min(ch, height))
        nx = max(0, min(cw - w, x))
        ny = max(0, min(ch - h, y))
        if (block.x_dots, block.y_dots, block.width_dots, block.height_dots) != (nx, ny, w, h):
            self._reset_layout_history()
        block.x_dots, block.y_dots, block.width_dots, block.height_dots = nx, ny, w, h
        self._update_geometry_controls()
        self.render_preview()

    def _changed(self, *args):
        if self.restoring:
            return
        self._reset_layout_history()
        self._sync_active_block()
        length_dots, margin = self.length.value()*8, self.margin.value()
        if length_dots != self._last_length_dots and len(self.text_blocks) == 1:
            block = self.text_blocks[0]
            if self.rotate_button.isChecked():
                if (block.y_dots, block.height_dots) == (margin, self._last_length_dots-2*margin):
                    block.height_dots = length_dots-2*margin
            elif (block.x_dots, block.width_dots) == (margin, self._last_length_dots-2*margin):
                block.width_dots = length_dots-2*margin
        self._last_length_dots = length_dots
        self._clamp_blocks()
        self._update_geometry_controls()
        self._refresh_block_selector()
        self.last_result = None
        self._enable_controls()
        self.render_timer.start()

    def spec(self):
        self._sync_active_block()
        return LabelSpec(
            mode="text", text=self.text.toPlainText(),
            length_mm=self.length.value(), font_family=self.font.currentText(),
            font_px=self.font_size.value(), bold=self.bold.isChecked(),
            align=("center", "left", "right")[self.align.currentIndex()],
            autofit=self.autofit.isChecked(), margin_dots=self.margin.value(),
            text_blocks=[replace(block) for block in self.text_blocks],
            vertical=self.rotate_button.isChecked(),
        )

    def apply_spec(self, spec, gap_dots=None):
        self._reset_layout_history()
        self.restoring = True
        try:
            self.length.setValue(spec.length_mm)
            self.margin.setValue(spec.margin_dots)
            self.rotate_button.setChecked(spec.vertical)
            self.rotate_button.setText("↻ 竖排打印" if spec.vertical else "↻ 横排打印")
            if gap_dots is not None:
                self.gap.setValue(gap_dots / DOTS_PER_MM)
            self.text_blocks = ([replace(block) for block in spec.text_blocks]
                                if spec.text_blocks else self._legacy_blocks(spec))
            self.active_block = 0
            self._last_length_dots = spec.length_mm*8
            self._clamp_blocks()
            self._load_active_controls()
        finally:
            self.restoring = False
        self.render_preview()

    def render_preview(self):
        self.render_timer.stop()
        self.preview.length_mm = self.length.value()
        self.preview.vertical = self.rotate_button.isChecked()
        self.preview.sync_canvas_height()
        try:
            spec = self.spec()
            self.preview.set_blocks(spec.text_blocks, self.active_block, self.busy != "print_raster")
            self.last_result = render_label(spec)
            smooth = self.preview_mode.currentData() == "smooth"
            display_image = render_display_preview(spec, self.last_result) if smooth else None
            self.preview.set_label(self.last_result, display_image=display_image, smooth=smooth)
            cw, ch = self.last_result.image.size
            orient = "竖排" if spec.vertical else "横排"
            self.size_label.setText(f"{cw} × {ch} dots  ·  {orient}热敏黑白")
            hint = "点击编号框选择元素，拖动调整位置；方向键微调，Shift + 方向键移动 1 mm。"
            warnings = self.last_result.warnings
            if len(warnings) > 2:
                hint = f"{len(warnings)} 个文字块已自动缩小。悬停查看详情，或点击“统一字体”使用相同字号。"
            elif warnings:
                hint = "；".join(warnings)
            self.render_hint.setText(hint)
            self.render_hint.setToolTip("\n".join(warnings))
            self.render_hint.setStyleSheet("color:#a36a19;" if self.last_result.warnings else "")
        except Exception as exc:
            self.last_result = None
            self.preview.set_label(None, "请调整标签内容")
            self.render_hint.setText(str(exc))
            self.render_hint.setToolTip("")
            self.render_hint.setStyleSheet("color:#ac4c3b;")
        self._enable_controls()
        self._save_draft()

    def _save_draft(self):
        if self.restoring:
            return
        try:
            atomic_json(self.data_dir/"draft.json", {"spec": asdict(self.spec()), "last_address": self.last_address,
                                                     "last_device_name": self.last_device_name,
                                                     "gap_dots": self._gap_dots()})
        except OSError:
            LOG.exception("Could not save draft")

    def _show_saved_device(self):
        if not self.last_address:
            return
        self.devices.clear()
        name = self.last_device_name or "上次连接的打印机"
        item = QListWidgetItem(f"{name}（已保存）\n{self.last_address}")
        item.setData(
            Qt.ItemDataRole.UserRole,
            {"address": self.last_address, "name": self.last_device_name or "米家标签打印机", "saved": True},
        )
        self.devices.addItem(item)
        self.devices.setCurrentItem(item)
        self.device_hint.setText("已载入上次连接的设备，可直接点击连接，或重新搜索。")
        self._enable_controls()

    def _restore(self):
        path = self.data_dir/"draft.json"
        try:
            if path.exists() and path.stat().st_size < 2_000_000:
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.last_address = str(saved.get("last_address", "")).strip()[:128]
                self.last_device_name = str(saved.get("last_device_name", "")).strip()[:128]
                if self.last_address:
                    self._show_saved_device()
                spec = spec_from_dict(saved["spec"])
                self.apply_spec(spec, self._read_gap(saved))
        except Exception:
            LOG.info("Draft was not restored", exc_info=True)

    def preset(self, text, length):
        self.apply_spec(LabelSpec(text=text, length_mm=length, vertical=self.rotate_button.isChecked()))
        self._notice("已载入常用标签，可以继续修改。")

    def _notice(self, message, error=False):
        self.extend_button.hide()
        self.notice.setText(message)
        self.notice.setStyleSheet("background:#fff0e8;color:#98482d;" if error else "")
        LOG.info(message)

    def _enable_controls(self):
        if not hasattr(self, "print_button"):
            return
        connected = self.last_state.get("connected", False)
        self.scan_button.setEnabled(not self.busy and not connected)
        self.connect_button.setText("断开打印机" if connected else "连接选中的打印机")
        self.connect_button.setEnabled(not self.busy and (connected or self.devices.currentItem() is not None))
        self.devices.setEnabled(not self.busy and not connected)
        self.print_button.setEnabled(bool(connected and self.last_result is not None and not self.busy))
        self.macro_button.setEnabled(bool(connected and self.last_result is not None and not self.busy))
        self.export_button.setEnabled(self.last_result is not None)
        self.copies.setEnabled(not self.busy)
        self.editor_panel.setEnabled(self.busy != "print_raster")
        self.presets_panel.setEnabled(self.busy != "print_raster")
        self.rotate_button.setEnabled(self.busy != "print_raster")
        can_add = len(self.text_blocks) < 32
        self.add_block_button.setEnabled(can_add)
        self.add_qr_button.setEnabled(can_add)
        self.add_image_button.setEnabled(can_add)
        self.duplicate_block_button.setEnabled(can_add)
        self.delete_block_button.setEnabled(len(self.text_blocks) > 1)
        self.batch_panel.setVisible(True)
        self.batch_panel.setEnabled(self.busy != "print_raster")
        self.extend_button.setEnabled(self.busy != "print_raster")
        text_count = sum(1 for b in self.text_blocks if b.kind == "text")
        self.uniform_button.setEnabled(text_count > 1)
        for control in (self.hspace_button, self.vspace_button):
            control.setEnabled(len(self.text_blocks) > 1)
        self.undo_layout_button.setEnabled(bool(self.layout_history))
        self.margin.setVisible(True)
        self.margin_label.setVisible(True)
        self.preview.interactive = self.busy != "print_raster"
        if not self.preview.interactive:
            self.preview._drag_index = -1
        if self.busy != "print_raster":
            self.print_button.setText("打印标签")
        if self.busy != "download_raster":
            self.macro_button.setText("⇩ 保存为机身宏")

    def _start(self, operation, *args):
        if self.busy:
            return
        if self.bridge is None:
            self._notice("当前为预览测试模式，蓝牙操作未启动。", True)
            return
        self.busy = operation
        self.progress_bar.show()
        self.progress_bar.setRange(0, 0)
        self._enable_controls()
        self.bridge.submit(operation, *args)

    def scan(self):
        self.devices.clear()
        self.device_hint.setText("正在搜索，请保持打印机开机…")
        self._notice("搜索附近的蓝牙标签打印机，约需 8 秒。")
        self._start("scan", 8.0)

    def toggle_connection(self):
        if self.last_state.get("connected"):
            self._start("disconnect")
        else:
            item = self.devices.currentItem()
            if item:
                info = item.data(Qt.ItemDataRole.UserRole)
                self._notice("正在连接并读取打印机状态…")
                self._start("connect", info["address"])

    def _state_changed(self, state):
        if self.closing:
            return
        self.last_state = state
        connected = state.get("connected", False)
        self.status.setText("●  打印机已连接" if connected else "○  尚未连接")
        faults = [title for key, title in (("cover_open", "上盖未合上"), ("lack_paper", "缺纸"),
                   ("jam", "卡纸"), ("hot", "打印头过热")) if state.get(key)]
        pct = state.get("battery_pct", -1)
        battery = f"{pct}%" if isinstance(pct, int) and 0 <= pct <= 100 else "—"
        condition = "、".join(faults) or ("正在打印" if state.get("printing") else ("就绪" if state.get("status_known") else "等待读取状态"))
        self.battery.setText(f"电量 {battery}    ·    {condition}" if connected else "电量 —    ·    状态待连接")
        if connected:
            self.last_address = str(state.get("address", "")).strip()[:128]
            name = str(state.get("name") or "").strip()[:128]
            if name:
                self.last_device_name = name
            self.device_hint.setText(self.last_device_name or "MJBQDYJ1-WC")
        self._enable_controls()

    def _operation_done(self, operation, result):
        if self.closing:
            return
        if operation == "get_status":
            self.poll_pending = False
            if isinstance(result, dict):
                self._state_changed(result)
            return
        self.busy = None
        self.progress_bar.hide()
        if operation == "scan":
            self.devices.clear()
            for info in result:
                display = f"{info.get('name') or '米家标签打印机'}\n{info['address']}"
                item = QListWidgetItem(display)
                item.setData(Qt.ItemDataRole.UserRole, info)
                self.devices.addItem(item)
                if info["address"] == self.last_address:
                    self.devices.setCurrentItem(item)
            if len(result) == 1:
                self.devices.setCurrentRow(0)
            self.device_hint.setText(f"找到 {len(result)} 台候选设备，请选择后连接。" if result else "没有找到。确认开机，并暂时断开手机或网页的连接后再搜索。")
            self._notice("搜索完成，请选择打印机。" if result else "没有发现打印机；请确认开机、电脑蓝牙已打开，并断开手机占用。", not result)
        elif operation == "connect":
            self._state_changed(result)
            self._save_draft()
            self._notice("连接成功。确认预览后，点击“打印标签”。")
        elif operation == "disconnect":
            self._state_changed({"connected": False})
            self._notice("已断开打印机连接。")
        elif operation == "print_raster":
            if isinstance(result, dict) and result.get("confirmed") is True:
                count = result["copies"]
                self._notice(f"打印机已确认完成，共 {count} 份。")
                if isinstance(result.get("status"), dict):
                    self._state_changed(result["status"])
            else:
                self._notice("未获得可靠的完成确认，请检查实际出纸情况。", True)
        elif operation == "download_raster":
            if isinstance(result, dict) and result.get("confirmed") is True:
                self._notice("已写入打印机机身宏，双击机身按键即可离线打印。")
                if isinstance(result.get("status"), dict):
                    self._state_changed(result["status"])
            else:
                self._notice("未收到写入确认，请双击打印机按键验证。", True)
        self._enable_controls()

    def _operation_error(self, operation, message):
        if self.closing:
            return
        if operation == "get_status":
            self.poll_pending = False
            self._notice("状态读取失败："+message, True)
            return
        self.busy = None
        self.progress_bar.hide()
        self._notice(message, True)
        if operation == "scan":
            if self.last_address:
                self._show_saved_device()
            self.device_hint.setText("搜索失败，请检查电脑蓝牙。")
        self._enable_controls()
        if operation == "print_raster":
            QMessageBox.warning(self, "请检查打印结果", message+"\n\n请先查看实际出纸情况，再决定是否重新打印。")

    def _progress(self, done, total):
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(done)
        self.print_button.setText(f"打印中 {done}/{total}")

    def _poll(self):
        if self.bridge and not self.busy and not self.poll_pending and self.last_state.get("connected"):
            self.poll_pending = True
            self.bridge.submit("get_status")

    def save_macro(self):
        self.render_preview()
        if self.last_result is None or not self.last_state.get("connected") or self.busy:
            return
        self._notice("正在将标签写入打印机机身宏，请保持连接…")
        self._start("download_raster", self.last_result.raster, self.last_result.length_dots)
        self.macro_button.setText("正在写入…")

    def print_label(self):
        self.render_preview()
        if self.last_result is None or not self.last_state.get("connected") or self.busy:
            return
        count = self.copies.value()
        if count > 1:
            answer = QMessageBox.question(self, "多份打印", f"将连续打印 {count} 份，每份长 {self.length.value()} mm。\n确认开始？")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._notice("正在向打印机发送标签，请保持连接并等待完成。")
        self._start("print_raster", self.last_result.raster, self.last_result.length_dots, count)
        self.print_button.setText("正在打印…")

    def choose_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择标签图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path and 0 <= self.active_block < len(self.text_blocks):
            self.text_blocks[self.active_block] = replace(self.text_blocks[self.active_block], image_path=path)
            self._load_active_controls()
            self.render_preview()

    def clear_image(self):
        if 0 <= self.active_block < len(self.text_blocks):
            self.text_blocks[self.active_block] = replace(self.text_blocks[self.active_block], image_path="")
            self._load_active_controls()
            self.render_preview()

    def export_png(self):
        self.render_preview()
        if self.last_result is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出标签", "标签.png", "PNG 图片 (*.png)")
        if path:
            try:
                self.last_result.image.save(path, format="PNG", dpi=(203.2, 203.2))
                self._notice("已导出与打印一致的黑白 PNG。")
            except OSError as exc:
                QMessageBox.warning(self, "无法保存图片", str(exc))

    @staticmethod
    def _read_gap(data):
        gap = data.get("gap_dots", 0)
        if type(gap) is not int or not 0 <= gap <= 150 * DOTS_PER_MM:
            raise ValueError("文字框间距无效。")
        return gap

    def write_template(self, path: Path):
        spec = self.spec()
        render_label(spec)
        data = {"format": "mijia-label-studio", "version": 2, "spec": asdict(spec),
                "gap_dots": self._gap_dots()}
        # Keep centered templates readable by v1.1, which rejects unknown block keys.
        for block in data["spec"]["text_blocks"]:
            if block["valign"] == "center":
                del block["valign"]
            else:
                data["version"] = 3
        # Embed image bytes so templates keep working after moving to another folder.
        block_images = {}
        for idx, block in enumerate(spec.text_blocks):
            if block.kind == "image" and block.image_path:
                with Image.open(block.image_path) as image:
                    image = ImageOps.exif_transpose(image).convert("RGBA")
                    stream = io.BytesIO()
                    image.save(stream, format="PNG")
                if stream.tell() > 8_000_000:
                    raise ValueError(f"第 {idx+1} 个图片元素过大，请先缩小原图后保存。")
                block_images[str(idx)] = base64.b64encode(stream.getvalue()).decode("ascii")
            data["spec"]["text_blocks"][idx]["image_path"] = ""
        if block_images:
            data["block_images"] = block_images
            data["version"] = 3
        data["spec"]["image_path"] = ""
        atomic_json(path, data)

    def read_template(self, path: Path):
        if path.stat().st_size > 16_000_000:
            raise ValueError("模板文件过大，请选择本程序保存的模板。")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != "mijia-label-studio" or data.get("version") not in (1, 2, 3):
            raise ValueError("不支持的模板格式。请选择 .mlabel 模板。")
        spec = spec_from_dict(data["spec"])
        gap = self._read_gap(data)
        # Never follow a file path from a template: images are embedded instead.
        spec.image_path = ""
        for block in spec.text_blocks:
            block.image_path = ""

        def _extract_embedded_png(encoded):
            if not isinstance(encoded, str) or len(encoded) > 12_000_000:
                raise ValueError("模板中的图片数据无效。")
            raw = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(raw)) as probe:
                if probe.width*probe.height > 20_000_000:
                    raise ValueError("模板图片过大。")
                probe.verify()
            assets = self.data_dir/"template-images"
            assets.mkdir(exist_ok=True)
            target = assets/(hashlib.sha256(raw).hexdigest()+".png")
            target.write_bytes(raw)
            return str(target)

        if spec.mode == "image" or "image_png" in data:
            spec.image_path = _extract_embedded_png(data.get("image_png"))
        block_images = data.get("block_images")
        if isinstance(block_images, dict):
            for key, encoded in block_images.items():
                if key.isdigit() and 0 <= int(key) < len(spec.text_blocks):
                    spec.text_blocks[int(key)].image_path = _extract_embedded_png(encoded)
        render_label(spec)
        self.apply_spec(spec, gap)

    def save_template(self):
        self.render_preview()
        if self.last_result is None:
            QMessageBox.information(self, "请先完成标签", self.render_hint.text())
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存模板", "我的标签.mlabel", "标签模板 (*.mlabel)")
        if path:
            try:
                self.write_template(Path(path))
                self._notice("模板已保存，可随时打开继续编辑。")
            except Exception as exc:
                QMessageBox.warning(self, "无法保存模板", str(exc))

    def load_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开模板", "", "标签模板 (*.mlabel)")
        if path:
            try:
                self.read_template(Path(path))
                self._notice("模板已载入。")
            except Exception as exc:
                QMessageBox.warning(self, "无法打开模板", str(exc))

    def show_help(self):
        QMessageBox.information(self, "使用帮助", (
            "标签工坊 v"+VERSION+"\n适用：米家 MJBQDYJ1-WC 标签打印机\n\n"
            "1. 打开电脑蓝牙和打印机，暂时断开手机或网页占用。\n"
            "2. 点击“搜索附近的打印机”，选中设备并连接。\n"
            "3. 编辑标签、检查预览，再点击“打印标签”。\n\n"
            "点击“＋ 添加文字”可创建多个独立文字块。\n"
            "点击预览中的编号框或下拉列表选择要编辑的块。\n"
            "各块的内容、字体、字号、对齐、位置和大小可分别设置。\n"
            "拖动文字框调整位置，或用 X / Y / 宽 / 高精确设置。\n"
            "方向键移动 1 点，Shift + 方向键移动 1 mm。\n"
            "预览下方的排版栏作用于全部文字块。\n"
            "选中样板，点“统一字体”同步字体、粗细和字号。\n"
            "开启自动缩小时，所有块会使用能放下的共同字号。\n"
            "设置框间距后点“横向等距”或“纵向等距”，保留框大小。\n"
            "间距从框边算起，0 表示紧挨，最小一步 0.125 mm。\n"
            "上对齐、下对齐同时对齐框边和字迹，可用“撤销排版”退回。\n"
            "“左右均分”“上下均分”会重新分配框的宽高。\n"
            "预览中的编号和边框仅用于编辑，不会打印。\n\n"
            "预览顶部可切换“清晰预览”和“打印像素”。\n"
            "清晰预览用于屏幕排版，打印像素用于核对黑白点阵。\n\n"
            "可打印宽度为 12 mm（96 点），长度 10–150 mm。\n"
            "纸带实际宽度与可打印区域可能不同。\n"
            "打印中断或超时不会自动重试；请先检查出纸情况。\n"
            "模板可保存文字、二维码和图片。二维码建议使用短内容。\n\n"
            "这是第三方桌面工具，非小米官方软件。\n"
            "蓝牙协议参考 jasiek 的项目：\n"+SOURCE_URL+"\n\n"
            "日志与草稿目录：\n"+str(self.data_dir)))

    def closeEvent(self, event: QCloseEvent):
        if self.busy == "print_raster":
            answer = QMessageBox.question(self, "打印尚未结束", "关闭应用会中断连接，但打印机可能仍会继续出纸。\n确定关闭？")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.closing = True
        self.poll_timer.stop()
        self.render_timer.stop()
        self._save_draft()
        if self.bridge:
            self.bridge.close()
        event.accept()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", metavar="DIRECTORY", help="Offline packaging verification; never connects or prints")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setOrganizationName("MijiaLabelStudio")
    app.setApplicationName("MijiaLabelStudio")
    app.setApplicationVersion(VERSION)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    data = Path(args.self_test).resolve()/"test-data" if args.self_test else app_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.INFO, handlers=[RotatingFileHandler(data/"app.log", maxBytes=1_000_000,
                                          backupCount=2, encoding="utf-8")],
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        window = MainWindow(offline=bool(args.self_test), data_dir=data)
    except Exception as exc:
        LOG.exception("Startup failed")
        QMessageBox.critical(None, "程序启动失败", f"{exc}\n\n详细信息已保存到：{data/'app.log'}")
        return 1
    if args.self_test:
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    window.show()
    if args.self_test:
        destination = Path(args.self_test).resolve()
        destination.mkdir(parents=True, exist_ok=True)

        def verify():
            try:
                import Crypto.Cipher.AES
                import bleak
                from printer_backend import PrinterBackend
                from async_bridge import AsyncBridge
                bridge = AsyncBridge()
                bridge.close()
                sample = render_label(LabelSpec())
                sample.image.save(destination/"text-label.png")
                window.write_template(destination/"sample.mlabel")
                window.read_template(destination/"sample.mlabel")
                render_label(LabelSpec(mode="qr", qr_data="MJ-001"))
                window.grab().save(str(destination/"app-preview.png"))
                window.apply_spec(LabelSpec(length_mm=60, text_blocks=[
                    TextBlock(text="电子元件收纳", x_dots=8, y_dots=6, width_dots=464, height_dots=36,
                              font_px=28, align="center"),
                    TextBlock(text="电阻 · 电容", x_dots=8, y_dots=48, width_dots=230, height_dots=40,
                              font_px=24, align="center"),
                    TextBlock(text=date.today().isoformat(), x_dots=242, y_dots=48, width_dots=230,
                              height_dots=40, font_px=22, bold=False, align="center"),
                ]))
                window.write_template(destination/"multiple-text-blocks.mlabel")
                window.last_result.image.save(destination/"multiple-text-blocks.png")
                window.select_block(2)
                app.processEvents()
                window.grab().save(str(destination/"multiple-blocks-preview.png"))
                window.apply_spec(LabelSpec(length_mm=52, text_blocks=[
                    TextBlock(text="电源\nA01", x_dots=10, y_dots=10, width_dots=90, height_dots=76,
                              font_px=23, align="center"),
                    TextBlock(text="网线\nA02", x_dots=120, y_dots=16, width_dots=90, height_dots=68,
                              font_px=18, bold=False, align="center"),
                    TextBlock(text="音频\nA03", x_dots=199, y_dots=12, width_dots=90, height_dots=72,
                              font_family="宋体", font_px=19, align="center"),
                    TextBlock(text="视频\nA04", x_dots=314, y_dots=14, width_dots=90, height_dots=68,
                              font_px=16, align="center"),
                ]))
                window.uniform_button.click()
                window.gap.setValue(1.5)
                window.hspace_button.click()
                window.edge_buttons["top"].click()
                window.edge_buttons["bottom"].click()
                window.undo_layout_button.click()
                blocks = window.spec().text_blocks
                if (len(set(window.last_result.block_font_sizes)) != 1 or
                        any(b.valign != "top" or b.y_dots != 10 or b.width_dots != 90 for b in blocks) or
                        any(b.x_dots-a.x_dots-a.width_dots != 12 for a, b in zip(blocks, blocks[1:]))):
                    raise RuntimeError("批量排版检查失败")
                sample_path = destination/"aligned-labels.mlabel"
                window.write_template(sample_path)
                raster = window.last_result.raster
                window.apply_spec(LabelSpec(), 0)
                window.read_template(sample_path)
                if window.last_result.raster != raster or window.gap.value() != 1.5:
                    raise RuntimeError("模板重开后排版不一致")
                window.last_result.image.save(destination/"aligned-labels.png")
                window._notice("已载入等距示例。选中任意文字框即可修改内容。")
                app.processEvents()
                window.grab().save(str(destination/"batch-preview.png"))
                atomic_json(destination/"self-test.json", {"ok": True, "version": VERSION,
                            "label_size": list(sample.image.size), "raster_bytes": len(sample.raster),
                            "independent_text_blocks": len(window.text_blocks),
                            "gap_mm": window.gap.value(), "valign": blocks[0].valign,
                            "font_px": window.last_result.block_font_sizes, "round_trip": True,
                            "hardware_tested": False, "packaged": bool(getattr(sys, "frozen", False))})
                window.close()
            except Exception as exc:
                LOG.exception("Self test failed")
                atomic_json(destination/"self-test.json", {"ok": False, "error": str(exc)})
                app.exit(1)

        QTimer.singleShot(500, verify)
    exit_code = app.exec()
    # Destroy native Qt widgets while QApplication and the Python signal owners
    # are still alive. Interpreter-order cleanup can crash frozen Windows builds.
    if not window.closing:
        window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    import shiboken6
    shiboken6.delete(app)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
