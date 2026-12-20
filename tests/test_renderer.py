from pathlib import Path

import pytest
from PIL import Image

import label_renderer as renderer
from label_renderer import LabelSpec, TextBlock, render_display_preview, render_label


def ink_bbox(image: Image.Image):
    return image.convert("L").point(lambda pixel: 255 if pixel == 0 else 0).getbbox()


def test_defaults_render_unicode_without_clipping():
    result = render_label(LabelSpec())

    assert result.image.mode == "1"
    assert result.image.size == (320, 96)
    assert result.length_dots == 320
    assert len(result.raster) == 320 * 12
    black = result.image.histogram()[0]
    assert black > 100
    bbox = result.image.getbbox()
    # Invert because PIL's mode-1 foreground convention is white.
    actual_ink_bbox = ink_bbox(result.image)
    assert bbox == (0, 0, 320, 96)
    assert actual_ink_bbox is not None
    assert 0 <= actual_ink_bbox[0] < actual_ink_bbox[2] <= 320
    assert 0 <= actual_ink_bbox[1] < actual_ink_bbox[3] <= 96


def test_text_autofit_and_non_autofit_failure():
    text = "很长的中文标签内容用于检查自动缩小"
    fitted = render_label(LabelSpec(length_mm=20, text=text, font_px=48))
    assert 8 <= fitted.effective_font_px < 48
    assert fitted.warnings

    with pytest.raises(ValueError, match="超出可打印区域"):
        render_label(
            LabelSpec(length_mm=20, text=text, font_px=48, autofit=False)
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("length_mm", 9),
        ("length_mm", 151),
        ("font_px", 7),
        ("margin_dots", 17),
        ("threshold", 256),
        ("align", "justify"),
        ("mode", "barcode"),
        ("bold", 1),
    ],
)
def test_strict_bounds(field, value):
    values = {field: value}
    with pytest.raises(ValueError):
        render_label(LabelSpec(**values))


def test_minimum_and_maximum_lengths_have_exact_raster_size():
    for millimeters in (10, 150):
        result = render_label(LabelSpec(length_mm=millimeters, text="界", font_px=8))
        assert result.image.size == (millimeters * 8, 96)
        assert len(result.raster) == millimeters * 8 * 12


def test_raster_rotation_and_msb_black_encoding(monkeypatch):
    def draw_marks(spec, canvas, warnings):
        canvas.putpixel((0, 0), 0)
        canvas.putpixel((canvas.width - 1, 95), 0)
        canvas.putpixel((3, 10), 0)
        return 8

    monkeypatch.setattr(renderer, "_render_text", draw_marks)
    result = render_label(LabelSpec(length_mm=10, text="x"))

    # ROTATE_90 maps preview (x, y) to native (y, length-1-x).
    rows = [result.raster[i : i + 12] for i in range(0, len(result.raster), 12)]
    assert rows[79][0] == 0x80
    assert rows[0][11] == 0x01
    assert rows[76][1] == 0x20
    assert sum(byte.bit_count() for byte in result.raster) == 3


def test_qr_quiet_zone_and_unfit_data():
    result = render_label(LabelSpec(mode="qr", length_mm=30, qr_data="米家-123"))
    ink = ink_bbox(result.image)
    assert ink is not None
    assert ink[0] >= 6 and ink[1] >= 6

    with pytest.raises(ValueError, match="二维码"):
        render_label(LabelSpec(mode="qr", length_mm=10, qr_data="x" * 1000))


def test_qr_caption_is_visible_and_fits():
    plain = render_label(LabelSpec(mode="qr", length_mm=50, qr_data="abc"))
    captioned = render_label(
        LabelSpec(mode="qr", length_mm=50, qr_data="abc", qr_caption="箱号 12")
    )
    assert captioned.image.tobytes() != plain.image.tobytes()
    assert captioned.effective_font_px >= 8


def test_rgba_transparency_composites_to_white_and_letterboxes(tmp_path: Path):
    path = tmp_path / "alpha.png"
    image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    for x in range(10, 30):
        for y in range(5, 15):
            image.putpixel((x, y), (0, 0, 0, 255))
    image.save(path)

    result = render_label(
        LabelSpec(mode="image", length_mm=20, image_path=str(path), margin_dots=6)
    )
    assert result.image.getpixel((6, 6)) == 1
    assert result.image.histogram()[0] > 0
    ink = ink_bbox(result.image)
    assert ink is not None
    assert ink[0] > 6 and ink[2] < result.image.width - 6


def test_palette_transparency_and_grayscale_modes(tmp_path: Path):
    palette_path = tmp_path / "palette.gif"
    palette = Image.new("P", (12, 12), 0)
    palette.putpalette([255, 255, 255, 0, 0, 0] + [0, 0, 0] * 254)
    palette.info["transparency"] = 0
    palette.putpixel((6, 6), 1)
    palette.save(palette_path, transparency=0)
    gray_path = tmp_path / "gray.png"
    Image.new("L", (12, 12), 80).save(gray_path)

    transparent = render_label(
        LabelSpec(mode="image", image_path=str(palette_path), length_mm=12)
    )
    gray = render_label(LabelSpec(mode="image", image_path=str(gray_path), length_mm=12))
    assert transparent.image.getpixel((6, 6)) == 1
    assert transparent.image.histogram()[0] > 0
    assert gray.image.histogram()[0] > 0


def test_rejects_urls_and_oversized_text():
    with pytest.raises(ValueError, match="本地"):
        render_label(LabelSpec(mode="image", image_path="https://example.com/a.png"))
    with pytest.raises(ValueError, match="过长"):
        render_label(LabelSpec(text="字" * 3000))


def test_multiple_text_blocks_have_independent_layout_and_reported_geometry():
    blocks = [
        TextBlock(text="左侧", x_dots=12, y_dots=8, width_dots=90, height_dots=30,
                  font_px=16, bold=False),
        TextBlock(text="RIGHT", x_dots=180, y_dots=48, width_dots=120, height_dots=40,
                  font_family="Arial", font_px=28, align="right"),
        TextBlock(text="  ", x_dots=120, y_dots=60, width_dots=20, height_dots=20),
    ]
    result = render_label(LabelSpec(length_mm=40, text="", text_blocks=blocks))

    assert result.block_bounds == [(12, 8, 90, 30), (180, 48, 120, 40), (120, 60, 20, 20)]
    assert result.block_font_sizes == [16, 28, 0]
    assert ink_bbox(result.image.crop((12, 8, 102, 38))) is not None
    assert ink_bbox(result.image.crop((180, 48, 300, 88))) is not None
    assert ink_bbox(result.image.crop((110, 8, 170, 88))) is None


def test_moving_one_block_does_not_move_or_redraw_the_other():
    fixed = TextBlock(text="固定", x_dots=190, y_dots=48, width_dots=100, height_dots=36,
                      font_px=22)
    first = TextBlock(text="移动", x_dots=10, y_dots=8, width_dots=90, height_dots=30,
                      font_px=18)
    moved = TextBlock(text="移动", x_dots=45, y_dots=8, width_dots=90, height_dots=30,
                      font_px=18)
    before = render_label(LabelSpec(length_mm=40, text_blocks=[first, fixed])).image
    after = render_label(LabelSpec(length_mm=40, text_blocks=[moved, fixed])).image

    assert before.crop((190, 48, 290, 84)).tobytes() == after.crop((190, 48, 290, 84)).tobytes()
    before_box = ink_bbox(before.crop((0, 0, 150, 45)))
    after_box = ink_bbox(after.crop((0, 0, 150, 45)))
    assert before_box is not None and after_box is not None
    assert after_box[0] - before_box[0] == 35
    assert before_box[1:] == (after_box[1], after_box[2] - 35, after_box[3])


def test_block_preview_maps_exactly_to_native_raster():
    result = render_label(
        LabelSpec(
            length_mm=24,
            text_blocks=[
                TextBlock(text="A", x_dots=9, y_dots=7, width_dots=40, height_dots=30,
                          font_family="Arial", font_px=25),
                TextBlock(text="角", x_dots=145, y_dots=56, width_dots=40, height_dots=32,
                          font_px=22),
            ],
        )
    )
    native = Image.new("1", (96, result.length_dots), 1)
    pixels = native.load()
    for y in range(result.length_dots):
        row = result.raster[y * 12:(y + 1) * 12]
        for x in range(96):
            pixels[x, y] = 0 if row[x // 8] & (0x80 >> (x % 8)) else 1
    reconstructed = native.transpose(Image.Transpose.ROTATE_270)
    assert reconstructed.size == result.image.size
    assert reconstructed.tobytes() == result.image.tobytes()


@pytest.mark.parametrize(
    "block",
    [
        TextBlock(x_dots=-1),
        TextBlock(y_dots=-1),
        TextBlock(width_dots=7),
        TextBlock(height_dots=7),
        TextBlock(x_dots=79, width_dots=10),
        TextBlock(y_dots=90, height_dots=8),
    ],
)
def test_text_block_bounds_are_rejected(block):
    with pytest.raises(ValueError, match="文字块"):
        render_label(LabelSpec(length_mm=10, text_blocks=[block]))


def test_text_block_count_empty_content_and_total_text_limits():
    with pytest.raises(ValueError, match="32"):
        render_label(LabelSpec(text_blocks=[TextBlock(text="x") for _ in range(33)]))
    with pytest.raises(ValueError, match="非空白"):
        render_label(LabelSpec(text_blocks=[TextBlock(text=""), TextBlock(text="  \n")]))
    with pytest.raises(ValueError, match="总量过长"):
        render_label(
            LabelSpec(length_mm=150, text_blocks=[
                TextBlock(text="字" * 1400), TextBlock(text="字" * 1400)
            ])
        )


def test_block_non_autofit_failure_identifies_block():
    with pytest.raises(ValueError, match="第 1 个文字块.*超出"):
        render_label(
            LabelSpec(
                text_blocks=[
                    TextBlock(text="无法装入的小框", width_dots=20, height_dots=12,
                              font_px=30, autofit=False)
                ]
            )
        )


def test_block_autofit_warning_identifies_block_and_effective_size():
    result = render_label(
        LabelSpec(
            text_blocks=[
                TextBlock(text="需要缩小", width_dots=42, height_dots=22, font_px=36)
            ]
        )
    )
    assert 8 <= result.block_font_sizes[0] < 36
    assert result.warnings == [
        f"第 1 个文字块字号已从 36px 自动缩小为 {result.block_font_sizes[0]}px"
    ]


def test_display_preview_is_enlarged_antialiased_and_does_not_change_print_data():
    spec = LabelSpec(text="清晰预览", length_mm=32, font_px=31)
    result = render_label(spec)
    original_image = result.image.tobytes()
    original_raster = result.raster

    display = render_display_preview(spec, result)

    assert display.mode == "L"
    assert display.size == (result.image.width * 4, result.image.height * 4)
    assert any(0 < count for value, count in enumerate(display.histogram()) if 0 < value < 255)
    assert result.image.mode == "1"
    assert result.image.tobytes() == original_image
    assert result.raster == original_raster
    assert render_label(spec).raster == original_raster


def test_display_preview_uses_reported_multiblock_layout_and_skips_empty_blocks():
    spec = LabelSpec(
        length_mm=40,
        text_blocks=[
            TextBlock(text="左", x_dots=10, y_dots=8, width_dots=70, height_dots=32,
                      font_px=24),
            TextBlock(text="", x_dots=110, y_dots=8, width_dots=60, height_dots=32),
            TextBlock(text="右侧", x_dots=205, y_dots=52, width_dots=100, height_dots=36,
                      font_px=26, align="right"),
        ],
    )
    result = render_label(spec)
    display = render_display_preview(spec, result, scale=3)

    assert display.size == (960, 288)
    assert result.block_bounds == [(10, 8, 70, 32), (110, 8, 60, 32), (205, 52, 100, 36)]
    assert result.block_font_sizes[1] == 0
    assert display.crop((30, 24, 240, 120)).point(lambda p: 255 - p).getbbox() is not None
    assert display.crop((330, 24, 510, 120)).getextrema() == (255, 255)
    assert display.crop((615, 156, 915, 264)).point(lambda p: 255 - p).getbbox() is not None


def test_multiline_display_keeps_original_row_layout_at_different_scales():
    spec = LabelSpec(
        text="甲\n乙\n丙", length_mm=30, font_px=20, margin_dots=2,
        autofit=False,
    )
    result = render_label(spec)

    normalized_centers = []
    for scale in (3, 4, 5):
        display = render_display_preview(spec, result, scale=scale)
        ink_rows = [
            y for y in range(display.height)
            if display.crop((0, y, display.width, y + 1)).getextrema()[0] < 255
        ]
        groups: list[list[int]] = []
        for y in ink_rows:
            if not groups or y > groups[-1][-1] + 1:
                groups.append([y])
            else:
                groups[-1].append(y)
        assert len(groups) == 3
        normalized_centers.append([
            (group[0] + group[-1]) / (2 * scale) for group in groups
        ])

    for line_index in range(3):
        centers = [layout[line_index] for layout in normalized_centers]
        assert max(centers) - min(centers) <= 0.1
    for centers in normalized_centers:
        assert centers[1] - centers[0] == pytest.approx(30, abs=0.1)
        assert centers[2] - centers[1] == pytest.approx(30, abs=0.1)


def test_display_preview_keeps_qr_and_image_printer_pixels(tmp_path: Path):
    qr_spec = LabelSpec(mode="qr", length_mm=30, qr_data="display-copy")
    qr_result = render_label(qr_spec)
    qr_display = render_display_preview(qr_spec, qr_result)
    assert qr_display is not qr_result.image
    assert qr_display.mode == "1"
    assert qr_display.tobytes() == qr_result.image.tobytes()

    path = tmp_path / "display.png"
    Image.new("L", (8, 8), 0).save(path)
    image_spec = LabelSpec(mode="image", length_mm=20, image_path=str(path))
    image_result = render_label(image_spec)
    image_display = render_display_preview(image_spec, image_result)
    assert image_display is not image_result.image
    assert image_display.tobytes() == image_result.image.tobytes()


@pytest.mark.parametrize("scale", [0, 9, 2.5, True])
def test_display_preview_rejects_invalid_scale(scale):
    with pytest.raises(ValueError, match="scale"):
        render_display_preview(LabelSpec(), scale=scale)


def test_local_image_exclusions_before_read(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    policy = tmp_path/"MijiaLabelStudio"/"MijiaLabelStudio"/"image-exclusions.txt"
    policy.parent.mkdir(parents=True)
    policy.write_text(str(tmp_path/"restricted") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="受限制"):
        render_label(LabelSpec(mode="image", image_path=str(tmp_path/"restricted"/"a"/"b.png")))
    with pytest.raises(ValueError, match="图片文件"):
        render_label(LabelSpec(mode="image", image_path=str(tmp_path/"script.py")))


def test_qr_caption_supports_multiline_and_custom_position():
    default = render_label(
        LabelSpec(mode="qr", length_mm=50, qr_data="abc", qr_caption="箱号 12\n2026")
    )
    assert len(default.block_bounds) == 1
    dx, dy, dw, dh = default.block_bounds[0]
    assert dw >= 8 and dh >= 8

    moved = render_label(
        LabelSpec(
            mode="qr",
            length_mm=50,
            qr_data="abc",
            qr_caption="箱号 12\n2026",
            qr_caption_x_dots=dx + 20,
            qr_caption_y_dots=2,
        )
    )
    assert moved.block_bounds == [(dx + 20, 2, dw, dh)]
    assert moved.image.tobytes() != default.image.tobytes()


