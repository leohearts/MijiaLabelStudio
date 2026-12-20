"""Batch edits operate on copies, in the same integer dots as the print raster."""
from dataclasses import replace

from label_renderer import DOTS_PER_MM, PRINT_WIDTH_DOTS, LabelSpec, TextBlock, render_label


class LayoutOverflow(ValueError):
    def __init__(self, horizontal: bool, needed: int, expandable: bool | None = None):
        mm = needed / DOTS_PER_MM
        if expandable is None:
            expandable = horizontal
        self.length_mm = (needed + DOTS_PER_MM - 1) // DOTS_PER_MM if expandable else None
        direction = "横排" if horizontal else "竖排"
        if expandable:
            reason = (f"{direction}需要 {mm:g} mm，请减小间距或缩小文字框。"
                      if self.length_mm <= 150 else
                      f"{direction}需要 {mm:g} mm，超过 150 mm 上限。请减小间距或缩小文字框。")
        else:
            reason = f"{direction}需要 {mm:g} mm，纸带可打印宽度为 12 mm。请减小间距或文字框尺寸。"
        super().__init__(reason)


def space_blocks(
    blocks: list[TextBlock],
    length_mm: int,
    gap: int,
    horizontal: bool,
    vertical: bool = False,
) -> list[TextBlock]:
    """Use the current reading order without changing block identity or size."""
    if type(gap) is not int or gap < 0:
        raise ValueError("间距必须是非负的整数点数。")
    if len(blocks) < 2:
        raise ValueError("请先添加第二个文字块。")
    start, size = ("x_dots", "width_dots") if horizontal else ("y_dots", "height_dots")
    expandable = horizontal != vertical
    span = length_mm * DOTS_PER_MM if expandable else PRINT_WIDTH_DOTS
    needed = sum(getattr(b, size) for b in blocks) + gap * (len(blocks) - 1)
    if needed > span:
        raise LayoutOverflow(horizontal, needed, expandable=expandable)
    result = [replace(b) for b in blocks]
    ordered = sorted(result, key=lambda b: getattr(b, start))
    # Preserve the leading edge unless the whole group must slide to fit.
    cursor = min(getattr(ordered[0], start), span - needed)
    for block in ordered:
        setattr(block, start, cursor)
        cursor += getattr(block, size) + gap
    return result


def align_blocks(blocks: list[TextBlock], edge: str) -> list[TextBlock]:
    """Align both the frame and its printed contents on the requested edge."""
    top = min(b.y_dots for b in blocks)
    bottom = max(b.y_dots + b.height_dots for b in blocks)
    if edge == "top":
        return [replace(b, y_dots=top, valign=edge) for b in blocks]
    if edge == "bottom":
        return [replace(b, y_dots=bottom - b.height_dots, valign=edge) for b in blocks]
    if edge == "center":
        return [replace(b, y_dots=(top + bottom - b.height_dots) // 2, valign=edge) for b in blocks]
    raise ValueError("不支持的垂直对齐方式。")


def uniform_font(spec: LabelSpec, active: int) -> list[TextBlock]:
    """Apply the selected style with one common *printed* size across text elements."""
    source = spec.text_blocks[active]
    if source.kind != "text":
        text_candidates = [b for b in spec.text_blocks if b.kind == "text"]
        if not text_candidates:
            return [replace(b) for b in spec.text_blocks]
        source = text_candidates[0]
    blocks = [
        replace(
            b,
            font_family=source.font_family,
            font_px=source.font_px,
            bold=source.bold,
            autofit=source.autofit,
        )
        if b.kind == "text"
        else replace(b)
        for b in spec.text_blocks
    ]
    if not any(b.kind == "text" and b.text.strip() for b in blocks):
        return blocks
    measured = render_label(replace(spec, text_blocks=blocks))
    sizes = [
        px for b, px in zip(blocks, measured.block_font_sizes)
        if b.kind == "text" and px
    ]
    if not sizes:
        return blocks
    common = min(sizes)
    return [
        replace(b, font_px=common) if b.kind == "text" else b
        for b in blocks
    ]
