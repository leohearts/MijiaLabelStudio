"""Rendering primitives for the Xiaomi MJBQDYJ1-WC 96-dot label printer.

The public preview is horizontal (label length by tape width).  Printer bytes
are produced after a counter-clockwise quarter turn, row by row, with black
pixels represented by one bits and the most significant bit sent first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import os
import re
import subprocess
import sys
from typing import Callable

import qrcode
from qrcode.exceptions import DataOverflowError
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError


DOTS_PER_MM = 8
PRINT_WIDTH_DOTS = 96
MIN_FONT_PX = 8
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
MAX_IMAGE_EDGE = 12_000

_FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "微软雅黑": ("msyhbd.ttc", "msyh.ttc"),
    "黑体": ("simhei.ttf", "msyh.ttc", "simsun.ttc"),
    "宋体": ("simsun.ttc", "msyh.ttc"),
    "Arial": ("arialbd.ttf", "arial.ttf", "msyh.ttc"),
}

_LINUX_FONT_PATTERNS: dict[str, tuple[tuple[str, ...], str, bool]] = {
    "微软雅黑": (
        ("Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans CN", "WenQuanYi Micro Hei", "Sarasa Gothic SC"),
        "sans-serif",
        True,
    ),
    "黑体": (
        ("SimHei", "Source Han Sans CN", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei"),
        "sans-serif",
        True,
    ),
    "宋体": (
        ("SimSun", "Noto Serif CJK SC", "Source Han Serif CN", "AR PL UMing CN", "AR PL SungtiL GB"),
        "serif",
        True,
    ),
    "Arial": (
        ("Arial", "Liberation Sans", "Noto Sans", "DejaVu Sans"),
        "sans-serif",
        False,
    ),
}

_LINUX_FONT_FALLBACKS: tuple[str, ...] = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-sans-cjk-vf-fonts/NotoSansCJK-VF.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
)


@dataclass(slots=True)
class TextBlock:
    text: str = "新文字"
    x_dots: int = 6
    y_dots: int = 6
    width_dots: int = 140
    height_dots: int = 40
    font_family: str = "微软雅黑"
    font_px: int = 24
    bold: bool = True
    align: str = "left"
    autofit: bool = True
    valign: str = "center"
    kind: str = "text"
    qr_data: str = ""
    image_path: str = ""
    threshold: int = 160
    dither: bool = False


@dataclass(slots=True)
class LabelSpec:
    mode: str = "text"
    text: str = "米家标签\n让收纳更有序"
    length_mm: int = 40
    font_family: str = "微软雅黑"
    font_px: int = 32
    bold: bool = True
    align: str = "center"
    autofit: bool = True
    margin_dots: int = 6
    qr_data: str = "https://mi.com"
    qr_caption: str = ""
    qr_caption_x_dots: int = -1
    qr_caption_y_dots: int = -1
    image_path: str = ""
    threshold: int = 160
    dither: bool = False
    text_blocks: list[TextBlock] = field(default_factory=list)
    vertical: bool = False


@dataclass(slots=True)
class RenderResult:
    image: Image.Image
    raster: bytes
    length_dots: int
    warnings: list[str] = field(default_factory=list)
    effective_font_px: int = 0
    block_bounds: list[tuple[int, int, int, int]] = field(default_factory=list)
    block_font_sizes: list[int] = field(default_factory=list)


def _plain_int(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} 必须是 {low} 到 {high} 之间的整数")
    return value


def _plain_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} 必须是布尔值")
    return value


def _bounded_string(value: object, name: str, max_bytes: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串")
    if "\x00" in value:
        raise ValueError(f"{name} 不能包含空字符")
    if len(value.encode("utf-8")) > max_bytes:
        raise ValueError(f"{name} 内容过长")
    return value


def _validate(spec: LabelSpec) -> None:
    if not isinstance(spec, LabelSpec):
        raise TypeError("spec 必须是 LabelSpec")
    if spec.mode not in {"text", "qr", "image"}:
        raise ValueError("mode 必须是 text、qr 或 image")
    _plain_int(spec.length_mm, "length_mm", 10, 150)
    _plain_int(spec.font_px, "font_px", 8, 72)
    _plain_int(spec.margin_dots, "margin_dots", 0, 16)
    _plain_int(spec.threshold, "threshold", 0, 255)
    _plain_int(spec.qr_caption_x_dots, "qr_caption_x_dots", -1, 150 * DOTS_PER_MM)
    _plain_int(spec.qr_caption_y_dots, "qr_caption_y_dots", -1, 150 * DOTS_PER_MM)
    _plain_bool(spec.bold, "bold")
    _plain_bool(spec.autofit, "autofit")
    _plain_bool(spec.dither, "dither")
    _plain_bool(spec.vertical, "vertical")
    if not _is_supported_font_family(spec.font_family):
        raise ValueError("font_family 必须是 微软雅黑、黑体、宋体 或 Arial")
    if spec.align not in {"left", "center", "right"}:
        raise ValueError("align 必须是 left、center 或 right")
    text = _bounded_string(spec.text, "text", 8192)
    qr_data = _bounded_string(spec.qr_data, "qr_data", 4096)
    _bounded_string(spec.qr_caption, "qr_caption", 1024)
    _bounded_string(spec.image_path, "image_path", 2048)
    if spec.mode == "text" and not spec.text_blocks and not text:
        raise ValueError("文本内容不能为空")
    if spec.mode == "qr" and not qr_data:
        raise ValueError("二维码内容不能为空")
    if spec.mode == "image" and not spec.image_path:
        raise ValueError("请选择本地图像文件")
    canvas_w = PRINT_WIDTH_DOTS if spec.vertical else spec.length_mm * DOTS_PER_MM
    canvas_h = spec.length_mm * DOTS_PER_MM if spec.vertical else PRINT_WIDTH_DOTS
    if canvas_w - 2 * spec.margin_dots <= 0 or canvas_h - 2 * spec.margin_dots <= 0:
        raise ValueError("边距过大，没有可打印区域")
    if type(spec.text_blocks) is not list:
        raise ValueError("text_blocks 必须是 TextBlock 列表")
    if len(spec.text_blocks) > 32:
        raise ValueError("文字块不能超过 32 个")
    block_text_bytes = 0
    for index, block in enumerate(spec.text_blocks, start=1):
        if type(block) is not TextBlock:
            raise ValueError(f"第 {index} 个元素必须是 TextBlock")
        if block.kind not in {"text", "qr", "image"}:
            raise ValueError(f"第 {index} 个元素的类型无效")
        text_value = _bounded_string(block.text, f"第 {index} 个元素文本", 8192)
        block_text_bytes += len(text_value.encode("utf-8"))
        _bounded_string(block.qr_data, f"第 {index} 个二维码内容", 4096)
        _bounded_string(block.image_path, f"第 {index} 个图片路径", 2048)
        _plain_int(block.threshold, f"第 {index} 个图片元素的 threshold", 0, 255)
        _plain_bool(block.dither, f"第 {index} 个图片元素的 dither")
        for value, name in (
            (block.x_dots, "x_dots"),
            (block.y_dots, "y_dots"),
        ):
            if type(value) is not int or value < 0:
                raise ValueError(f"第 {index} 个文字块的 {name} 必须是非负整数")
        for value, name in (
            (block.width_dots, "width_dots"),
            (block.height_dots, "height_dots"),
        ):
            if type(value) is not int or value < 8:
                raise ValueError(f"第 {index} 个文字块的 {name} 必须是不小于 8 的整数")
        _plain_int(block.font_px, f"第 {index} 个文字块的 font_px", 8, 72)
        _plain_bool(block.bold, f"第 {index} 个文字块的 bold")
        _plain_bool(block.autofit, f"第 {index} 个文字块的 autofit")
        if not _is_supported_font_family(block.font_family):
            raise ValueError(f"第 {index} 个文字块的字体不受支持")
        if block.align not in {"left", "center", "right"}:
            raise ValueError(f"第 {index} 个文字块的 align 无效")
        if type(block.valign) is not str or block.valign not in {"top", "center", "bottom"}:
            raise ValueError(f"第 {index} 个文字块的 valign 必须是 top、center 或 bottom")
        if (
            block.x_dots + block.width_dots > canvas_w
            or block.y_dots + block.height_dots > canvas_h
        ):
            raise ValueError(f"第 {index} 个文字块超出标签范围")
    if block_text_bytes > 8192:
        raise ValueError("文字块文本总量过长")
    if spec.mode == "text" and spec.text_blocks and not any(
        (block.kind == "text" and block.text.strip())
        or (block.kind == "qr" and block.qr_data.strip())
        or block.kind == "image"
        for block in spec.text_blocks
    ):
        raise ValueError("至少一个元素必须包含非空白内容")


def _escape_fc_pattern(name: str) -> str:
    return (
        name.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace(",", "\\,")
        .replace("-", "\\-")
    )


@lru_cache(maxsize=1)
def _linux_font_families() -> tuple[tuple[str, ...], frozenset[str]]:
    try:
        completed = subprocess.run(
            ["fc-list", ":scalable=true", "--format=%{family}\n"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return (), frozenset()
    if completed.returncode != 0:
        return (), frozenset()
    display_names: set[str] = set()
    all_names: set[str] = set()
    for line in completed.stdout.splitlines():
        aliases = [part.strip() for part in line.split(",") if part.strip()]
        if not aliases:
            continue
        all_names.update(aliases)
        preferred = next(
            (name for name in aliases if any("\u4e00" <= ch <= "\u9fff" for ch in name)),
            aliases[0],
        )
        if preferred not in _FONT_CANDIDATES:
            display_names.add(preferred)
    return tuple(sorted(display_names, key=str.casefold)), frozenset(all_names)


def available_font_families() -> list[str]:
    families = list(_FONT_CANDIDATES)
    if sys.platform.startswith("linux"):
        families.extend(_linux_font_families()[0])
    return families


def _is_supported_font_family(family: object) -> bool:
    if not isinstance(family, str) or not family or "\x00" in family:
        return False
    if family in _FONT_CANDIDATES:
        return True
    if sys.platform.startswith("linux"):
        return family in _linux_font_families()[1]
    return False


def _fc_match_query(pattern: str, sort: bool = False) -> list[tuple[Path, int, str]]:
    cmd = ["fc-match"]
    if sort:
        cmd.append("-s")
    cmd.extend(["-f", "%{file}\t%{index}\t%{lang}\n", pattern])
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    matches: list[tuple[Path, int, str]] = []
    for line in completed.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 2 or not parts[0]:
            continue
        candidate = Path(parts[0])
        if not candidate.is_file():
            continue
        try:
            index = int(parts[1])
        except ValueError:
            index = 0
        lang = parts[2] if len(parts) > 2 else ""
        matches.append((candidate, index, lang))
    return matches


def _has_zh_lang(lang: str) -> bool:
    return any(tag.startswith("zh") for tag in lang.split("|"))


@lru_cache(maxsize=64)
def _linux_font_face(family: str, bold: bool) -> tuple[Path, int]:
    weight = "bold" if bold else "regular"
    if family in _LINUX_FONT_PATTERNS:
        preferred, generic, require_cjk = _LINUX_FONT_PATTERNS[family]
        lang_suffix = ":lang=zh-cn" if require_cjk else ""
        for name in preferred:
            for candidate, index, lang in _fc_match_query(
                f"{_escape_fc_pattern(name)}:weight={weight}{lang_suffix}"
            ):
                if not require_cjk or _has_zh_lang(lang):
                    return candidate, index
        generic_matches = _fc_match_query(f"{generic}:weight={weight}{lang_suffix}", sort=True)
        if require_cjk:
            for candidate, index, lang in generic_matches:
                if _has_zh_lang(lang):
                    return candidate, index
        if generic_matches:
            candidate, index, _ = generic_matches[0]
            return candidate, index
    else:
        direct_matches = _fc_match_query(f"{_escape_fc_pattern(family)}:weight={weight}")
        if direct_matches:
            candidate, index, _ = direct_matches[0]
            return candidate, index
    for fallback in _LINUX_FONT_FALLBACKS:
        candidate = Path(fallback)
        if candidate.is_file():
            return candidate, 0
    raise ValueError("未找到可用的 Linux 字体")


def _font_face(family: str, bold: bool) -> tuple[Path, int]:
    if sys.platform.startswith("linux"):
        return _linux_font_face(family, bold)
    names = list(_FONT_CANDIDATES[family])
    if not bold and family == "微软雅黑":
        names = ["msyh.ttc", "msyhbd.ttc"]
    elif not bold and family == "Arial":
        names = ["arial.ttf", "arialbd.ttf", "msyh.ttc"]
    # These are fixed, standard Windows font locations; no directory crawl occurs.
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in names:
        candidate = fonts / name
        if candidate.is_file():
            return candidate, 0
    for fallback in ("msyh.ttc", "simhei.ttf", "simsun.ttc", "arial.ttf"):
        candidate = fonts / fallback
        if candidate.is_file():
            return candidate, 0
    raise ValueError("未找到可用的 Windows 字体")


def _font_path(family: str, bold: bool) -> Path:
    return _font_face(family, bold)[0]


def _font_loader(spec: LabelSpec | TextBlock, text: str = "") -> Callable[[int], ImageFont.FreeTypeFont]:
    family = spec.font_family
    # Arial installations generally lack CJK glyphs.  Use the standard Windows
    # Unicode UI font for non-ASCII content instead of drawing missing-glyph boxes.
    if family == "Arial" and any(ord(character) > 127 for character in text):
        family = "微软雅黑"
    path, index = _font_face(family, spec.bold)

    def load(size: int) -> ImageFont.FreeTypeFont:
        try:
            return ImageFont.truetype(str(path), size=size, index=index)
        except OSError as exc:
            raise ValueError("字体加载失败") from exc

    return load


def _line_metrics(
    draw: ImageDraw.ImageDraw, lines: list[str], font: ImageFont.FreeTypeFont
) -> tuple[list[tuple[int, int, int, int]], list[int], int, int]:
    ascent, descent = font.getmetrics()
    nominal_height = max(1, ascent + descent)
    boxes: list[tuple[int, int, int, int]] = []
    heights: list[int] = []
    widest = 0
    for line in lines:
        box = draw.textbbox((0, 0), line or " ", font=font)
        boxes.append(box)
        width = 0 if not line else box[2] - box[0]
        widest = max(widest, width)
        heights.append(max(nominal_height, box[3] - box[1]))
    spacing = max(1, round(font.size * 0.12)) if len(lines) > 1 else 0
    total_height = sum(heights) + spacing * (len(lines) - 1)
    return boxes, heights, widest, total_height


def _fit_text(
    spec: LabelSpec | TextBlock,
    text: str,
    max_width: int,
    max_height: int,
    start_size: int | None = None,
) -> tuple[ImageFont.FreeTypeFont, list[str], list[tuple[int, int, int, int]], list[int], int, int]:
    lines = text.split("\n")
    if len(lines) > 128:
        raise ValueError("文本行数过多")
    loader = _font_loader(spec, text)
    probe = Image.new("1", (1, 1), 1)
    draw = ImageDraw.Draw(probe)
    requested = spec.font_px if start_size is None else min(spec.font_px, start_size)
    stop = MIN_FONT_PX if spec.autofit else requested
    for size in range(requested, stop - 1, -1):
        font = loader(size)
        boxes, heights, width, height = _line_metrics(draw, lines, font)
        if width <= max_width and height <= max_height:
            return font, lines, boxes, heights, width, height
    if spec.autofit:
        raise ValueError("文本在最小 8 像素字号下仍无法完整放入标签")
    raise ValueError("文本超出可打印区域，请减小字号或启用自动适配")


def _draw_text_layout(
    canvas: Image.Image,
    spec: LabelSpec | TextBlock,
    box: tuple[int, int, int, int],
    font: ImageFont.FreeTypeFont,
    lines: list[str],
    glyph_boxes: list[tuple[int, int, int, int]],
    row_heights: list[int],
    total_height: int,
    font_px: int,
    scale: int = 1,
) -> None:
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    y = top + (height - total_height) // 2
    spacing = max(1, round(font_px * 0.12)) if len(lines) > 1 else 0
    positioned: list[tuple[str, int, int]] = []
    ink_boxes: list[tuple[int, int, int, int]] = []
    for line, (x0, y0, x1, y1), row_height in zip(lines, glyph_boxes, row_heights):
        if line:
            line_width, glyph_height = x1 - x0, y1 - y0
            if spec.align == "left":
                glyph_left = left * scale
            elif spec.align == "right":
                glyph_left = right * scale - line_width
            else:
                glyph_left = left * scale + (width * scale - line_width) // 2
            glyph_top = y * scale + (row_height * scale - glyph_height) // 2
            positioned.append((line, glyph_left - x0, glyph_top - y0))
            if line_width and glyph_height:
                ink_boxes.append((
                    glyph_left, glyph_top, glyph_left + line_width, glyph_top + glyph_height,
                ))
        y += row_height + spacing

    valign = spec.valign if isinstance(spec, TextBlock) else "center"
    if valign == "center":
        draw = ImageDraw.Draw(canvas)
        for line, x, y in positioned:
            draw.text((x, y), line, font=font, fill=0)
        return

    # Font boxes can include blank padding. Measure only the ink produced by
    # this layout, at the same resolution and pixel mode as the destination.
    if not ink_boxes:
        return
    ink_left = max(0, min(x0 for x0, _, _, _ in ink_boxes))
    ink_top = min(y0 for _, y0, _, _ in ink_boxes)
    ink_right = min(canvas.width, max(x1 for _, _, x1, _ in ink_boxes))
    ink_bottom = max(y1 for _, _, _, y1 in ink_boxes)
    if ink_left >= ink_right:
        return
    layer = Image.new(canvas.mode, (ink_right - ink_left, ink_bottom - ink_top), 255)
    draw = ImageDraw.Draw(layer)
    for line, x, y in positioned:
        draw.text((x - ink_left, y - ink_top), line, font=font, fill=0)

    ink = ImageChops.invert(layer)
    ink_bounds = ink.getbbox()
    if ink_bounds is not None:
        mask = ink.crop(ink_bounds)
        y = top * scale if valign == "top" else bottom * scale - mask.height
        canvas.paste(0, (ink_left + ink_bounds[0], y), mask)


def _draw_fitted_text(
    canvas: Image.Image,
    spec: LabelSpec | TextBlock,
    text: str,
    box: tuple[int, int, int, int],
    start_size: int | None = None,
) -> int:
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    font, lines, boxes, row_heights, _, total_height = _fit_text(
        spec, text, width, height, start_size
    )
    _draw_text_layout(canvas, spec, box, font, lines, boxes, row_heights, total_height, font.size)
    return font.size


def _draw_display_text(
    canvas: Image.Image,
    spec: LabelSpec | TextBlock,
    text: str,
    box: tuple[int, int, int, int],
    effective_font_px: int,
    scale: int,
) -> None:
    """Draw one already-fitted text layout on an antialiased screen canvas."""

    if not text.strip() or effective_font_px <= 0:
        return
    loader = _font_loader(spec, text)
    layout_font = loader(effective_font_px)
    display_font = loader(effective_font_px * scale)
    lines = text.split("\n")
    draw = ImageDraw.Draw(canvas)
    _, row_heights, _, total_height = _line_metrics(draw, lines, layout_font)
    display_boxes = [
        draw.textbbox((0, 0), line or " ", font=display_font) for line in lines
    ]
    _draw_text_layout(
        canvas, spec, box, display_font, lines, display_boxes,
        row_heights, total_height, effective_font_px, scale,
    )


def _render_text(spec: LabelSpec, canvas: Image.Image, warnings: list[str]) -> int:
    m = spec.margin_dots
    effective = _draw_fitted_text(
        canvas, spec, spec.text, (m, m, canvas.width - m, canvas.height - m)
    )
    if effective < spec.font_px:
        warnings.append(f"字号已从 {spec.font_px}px 自动缩小为 {effective}px")
    return effective


def _draw_qr_in_box(
    canvas: Image.Image,
    qr_data: str,
    box: tuple[int, int, int, int],
    warnings: list[str],
    index: int,
) -> None:
    matrix = _qr_matrix(qr_data)
    modules = len(matrix)
    left, top, right, bottom = box
    avail_w = right - left
    avail_h = bottom - top
    scale = min(avail_w // modules, avail_h // modules)
    if scale < 1:
        raise ValueError("二维码区域过小，请增大宽高或缩短内容")
    if scale == 1:
        warnings.append(f"第 {index} 个二维码模块仅 1 像素，建议增大框尺寸以确保可识读")
    qr_size = modules * scale
    x0 = left + (avail_w - qr_size) // 2
    y0 = top + (avail_h - qr_size) // 2
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((x0, y0, x0 + qr_size - 1, y0 + qr_size - 1), fill=1)
    for row, values in enumerate(matrix):
        for column, black in enumerate(values):
            if black:
                x = x0 + column * scale
                y = y0 + row * scale
                draw.rectangle((x, y, x + scale - 1, y + scale - 1), fill=0)


def _render_text_blocks(
    spec: LabelSpec, canvas: Image.Image, warnings: list[str]
) -> tuple[list[tuple[int, int, int, int]], list[int]]:
    bounds: list[tuple[int, int, int, int]] = []
    font_sizes: list[int] = []
    for index, block in enumerate(spec.text_blocks, start=1):
        box = (
            block.x_dots,
            block.y_dots,
            block.x_dots + block.width_dots,
            block.y_dots + block.height_dots,
        )
        bounds.append(
            (block.x_dots, block.y_dots, block.width_dots, block.height_dots)
        )
        if block.kind == "qr":
            font_sizes.append(0)
            if not block.qr_data.strip():
                warnings.append(f"第 {index} 个二维码尚未填写内容")
                continue
            try:
                _draw_qr_in_box(canvas, block.qr_data, box, warnings, index)
            except ValueError as exc:
                raise ValueError(f"第 {index} 个二维码：{exc}") from exc
            continue
        if block.kind == "image":
            font_sizes.append(0)
            if not block.image_path:
                warnings.append(f"第 {index} 个图片尚未选择文件")
                continue
            try:
                _draw_image_in_box(
                    canvas, block.image_path, block.threshold, block.dither, box
                )
            except ValueError as exc:
                raise ValueError(f"第 {index} 个图片：{exc}") from exc
            continue
        if not block.text.strip():
            font_sizes.append(0)
            continue
        try:
            effective = _draw_fitted_text(
                canvas,
                block,
                block.text,
                box,
            )
        except ValueError as exc:
            raise ValueError(f"第 {index} 个文字块：{exc}") from exc
        font_sizes.append(effective)
        if effective < block.font_px:
            warnings.append(
                f"第 {index} 个文字块字号已从 {block.font_px}px 自动缩小为 {effective}px"
            )
    return bounds, font_sizes


def _qr_matrix(data: str) -> list[list[bool]]:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=4,
    )
    try:
        qr.add_data(data)
        qr.make(fit=True)
    except (DataOverflowError, ValueError, OverflowError) as exc:
        raise ValueError("二维码内容过长，无法编码") from exc
    return qr.get_matrix()


def _render_qr(
    spec: LabelSpec, canvas: Image.Image, warnings: list[str]
) -> tuple[int, tuple[int, int, int, int] | None]:
    matrix = _qr_matrix(spec.qr_data)
    modules = len(matrix)
    m = spec.margin_dots
    avail_w = canvas.width - 2 * m
    avail_h = canvas.height - 2 * m
    max_scale = min(avail_h // modules, avail_w // modules)
    if max_scale < 2:
        raise ValueError("二维码无法以至少 2 像素模块完整放入标签")

    caption_fit = None
    gap = 4
    chosen_scale = max_scale
    if spec.qr_caption:
        for scale in range(max_scale, 1, -1):
            if spec.vertical:
                caption_w = avail_w
                caption_h = avail_h - modules * scale - gap
            else:
                caption_w = avail_w - modules * scale - gap
                caption_h = avail_h
            if caption_w <= 0 or caption_h <= 0:
                continue
            try:
                caption_fit = _fit_text(spec, spec.qr_caption, caption_w, caption_h)
            except ValueError:
                continue
            chosen_scale = scale
            break
        if caption_fit is None:
            raise ValueError("二维码及说明文字无法完整放入标签")

    qr_size = modules * chosen_scale
    if spec.vertical:
        x0 = m + (avail_w - qr_size) // 2
        y0 = m if spec.qr_caption else m + (avail_h - qr_size) // 2
    else:
        caption_width = 0 if not spec.qr_caption else avail_w - qr_size - gap
        content_width = qr_size + (gap + caption_width if spec.qr_caption else 0)
        x0 = m + (avail_w - content_width) // 2
        y0 = m + (avail_h - qr_size) // 2
    draw = ImageDraw.Draw(canvas)
    for row, values in enumerate(matrix):
        for column, black in enumerate(values):
            if black:
                x = x0 + column * chosen_scale
                y = y0 + row * chosen_scale
                draw.rectangle(
                    (x, y, x + chosen_scale - 1, y + chosen_scale - 1), fill=0
                )

    effective = 0
    caption_bounds: tuple[int, int, int, int] | None = None
    if spec.qr_caption and caption_fit is not None:
        font, lines, glyph_boxes, row_heights, text_w, text_h = caption_fit
        if spec.vertical:
            area_left = m
            area_top = y0 + qr_size + gap
            area_w = avail_w
            area_h = avail_h - qr_size - gap
        else:
            area_left = x0 + qr_size + gap
            area_top = m
            area_w = avail_w - qr_size - gap
            area_h = avail_h
        box_w = max(8, min(area_w, text_w))
        box_h = max(8, min(area_h, text_h))
        if spec.align == "left":
            default_x = area_left
        elif spec.align == "right":
            default_x = area_left + area_w - box_w
        else:
            default_x = area_left + (area_w - box_w) // 2
        default_y = area_top + (area_h - box_h) // 2
        cx = (
            max(0, min(canvas.width - box_w, spec.qr_caption_x_dots))
            if spec.qr_caption_x_dots >= 0
            else default_x
        )
        cy = (
            max(0, min(canvas.height - box_h, spec.qr_caption_y_dots))
            if spec.qr_caption_y_dots >= 0
            else default_y
        )
        _draw_text_layout(
            canvas,
            spec,
            (cx, cy, cx + box_w, cy + box_h),
            font,
            lines,
            glyph_boxes,
            row_heights,
            text_h,
            font.size,
        )
        effective = font.size
        caption_bounds = (cx, cy, box_w, box_h)
        if effective < spec.font_px:
            warnings.append(f"说明字号已从 {spec.font_px}px 自动缩小为 {effective}px")
    return effective, caption_bounds


def _safe_image_path(raw: str) -> Path:
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw) or raw.startswith(("//", "\\\\")):
        raise ValueError("仅支持本地图像文件，不支持网址")
    path = Path(raw).expanduser()
    if path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}:
        raise ValueError("请选择支持的图片文件。")
    # Optional, machine-local exclusions are evaluated before touching the input.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        policy = Path(local) / "MijiaLabelStudio" / "MijiaLabelStudio" / "image-exclusions.txt"
        try:
            roots = policy.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            roots = []
        except (OSError, UnicodeError) as exc:
            raise ValueError("本机图片目录限制文件无法读取。") from exc
        normalized = Path(os.path.abspath(path))
        for root in roots:
            if root.strip() and normalized.is_relative_to(Path(os.path.abspath(root.strip()))):
                raise ValueError("不能访问受限制的目录")
    return path


def _draw_image_in_box(
    canvas: Image.Image,
    image_path: str,
    threshold: int,
    dither: bool,
    box: tuple[int, int, int, int],
) -> None:
    path = _safe_image_path(image_path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValueError("图像文件不存在或无法读取") from exc
    if not path.is_file():
        raise ValueError("请选择有效的本地图像文件")
    if size > MAX_IMAGE_BYTES:
        raise ValueError("图像文件过大")
    left, top, right, bottom = box
    target_w, target_h = right - left, bottom - top
    try:
        with Image.open(path) as opened:
            width, height = opened.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_IMAGE_EDGE
                or height > MAX_IMAGE_EDGE
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise ValueError("图像尺寸过大")
            opened.load()
            source = ImageOps.exif_transpose(opened)
            rgba = source.convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("图像格式无效或文件已损坏") from exc

    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    background.alpha_composite(rgba)
    gray = background.convert("L")
    gray.thumbnail((target_w, target_h), Image.Resampling.LANCZOS)
    if dither:
        mono = gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    else:
        mono = gray.point(lambda pixel: 0 if pixel < threshold else 255, mode="1")
    x = left + (target_w - mono.width) // 2
    y = top + (target_h - mono.height) // 2
    canvas.paste(mono, (x, y))


def _render_image(spec: LabelSpec, canvas: Image.Image) -> None:
    m = spec.margin_dots
    _draw_image_in_box(
        canvas,
        spec.image_path,
        spec.threshold,
        spec.dither,
        (m, m, canvas.width - m, canvas.height - m),
    )


def _pack_native(preview: Image.Image, vertical: bool = False) -> bytes:
    native = preview if vertical else preview.transpose(Image.Transpose.ROTATE_90)
    if native.width != PRINT_WIDTH_DOTS:
        raise AssertionError("native raster width must be 96 dots")
    packed = bytearray()
    pixels = native.load()
    for y in range(native.height):
        for byte_x in range(0, native.width, 8):
            value = 0
            for bit in range(8):
                if pixels[byte_x + bit, y] == 0:
                    value |= 0x80 >> bit
            packed.append(value)
    return bytes(packed)


def render_label(spec: LabelSpec) -> RenderResult:
    """Validate and render a label preview plus native packed printer bytes."""

    _validate(spec)
    length_dots = spec.length_mm * DOTS_PER_MM
    canvas_size = (PRINT_WIDTH_DOTS, length_dots) if spec.vertical else (length_dots, PRINT_WIDTH_DOTS)
    canvas = Image.new("1", canvas_size, 1)
    warnings: list[str] = []
    effective_font_px = 0
    block_bounds: list[tuple[int, int, int, int]] = []
    block_font_sizes: list[int] = []
    if spec.mode == "text":
        if spec.text_blocks:
            block_bounds, block_font_sizes = _render_text_blocks(spec, canvas, warnings)
        else:
            effective_font_px = _render_text(spec, canvas, warnings)
    elif spec.mode == "qr":
        effective_font_px, caption_bounds = _render_qr(spec, canvas, warnings)
        if caption_bounds is not None:
            block_bounds = [caption_bounds]
            block_font_sizes = [effective_font_px]
    else:
        _render_image(spec, canvas)
    return RenderResult(
        image=canvas,
        raster=_pack_native(canvas, vertical=spec.vertical),
        length_dots=length_dots,
        warnings=warnings,
        effective_font_px=effective_font_px,
        block_bounds=block_bounds,
        block_font_sizes=block_font_sizes,
    )


def render_display_preview(
    spec: LabelSpec, result: RenderResult | None = None, scale: int = 4
) -> Image.Image:
    """Return an antialiased, enlarged text preview for on-screen downscaling.

    This function never changes the 1-bit print preview or printer raster.  QR
    and image labels intentionally retain their exact printer pixels.
    """

    _validate(spec)
    if type(scale) is not int or not 1 <= scale <= 8:
        raise ValueError("scale 必须是 1 到 8 之间的整数")
    if result is None:
        result = render_label(spec)
    if not isinstance(result, RenderResult):
        raise TypeError("result 必须是 RenderResult")
    length_dots = spec.length_mm * DOTS_PER_MM
    expected_size = (PRINT_WIDTH_DOTS, length_dots) if spec.vertical else (length_dots, PRINT_WIDTH_DOTS)
    if result.length_dots != length_dots or result.image.size != expected_size:
        raise ValueError("result 与当前标签尺寸不匹配")
    if spec.mode != "text":
        return result.image.copy()

    display = Image.new(
        "L", (expected_size[0] * scale, expected_size[1] * scale), 255
    )
    if spec.text_blocks:
        if (
            len(result.block_bounds) != len(spec.text_blocks)
            or len(result.block_font_sizes) != len(spec.text_blocks)
        ):
            raise ValueError("result 缺少当前文字块的布局信息")
        for block, bounds, effective in zip(
            spec.text_blocks, result.block_bounds, result.block_font_sizes
        ):
            bx, by, bw, bh = bounds
            if block.kind == "text":
                if effective > 0:
                    _draw_display_text(
                        display,
                        block,
                        block.text,
                        (bx, by, bx + bw, by + bh),
                        effective,
                        scale,
                    )
            else:
                patch = result.image.crop((bx, by, bx + bw, by + bh)).convert("L")
                enlarged = patch.resize((bw * scale, bh * scale), Image.Resampling.NEAREST)
                display.paste(enlarged, (bx * scale, by * scale))
    else:
        if result.effective_font_px <= 0:
            raise ValueError("result 缺少文字布局信息")
        margin = spec.margin_dots
        _draw_display_text(
            display,
            spec,
            spec.text,
            (margin, margin, expected_size[0] - margin, expected_size[1] - margin),
            result.effective_font_px,
            scale,
        )
    return display


__all__ = [
    "TextBlock",
    "LabelSpec",
    "RenderResult",
    "render_label",
    "render_display_preview",
]
