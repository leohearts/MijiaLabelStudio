import json
import os
from dataclasses import asdict, replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import shiboken6
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import MainWindow, STYLE, atomic_json
from label_renderer import LabelSpec, TextBlock, render_label


@pytest.fixture(scope="module")
def application():
    instance = QApplication.instance() or QApplication([])
    instance.setStyleSheet(STYLE)
    yield instance
    for widget in instance.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    instance.processEvents()
    instance.quit()
    shiboken6.delete(instance)


@pytest.fixture
def window(application, tmp_path):
    view = MainWindow(offline=True, data_dir=tmp_path/"app-data")
    yield view
    view.close()
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def test_incomplete_draft_survives_restart(application, tmp_path):
    first = MainWindow(offline=True, data_dir=tmp_path)
    first.apply_spec(LabelSpec(mode="qr", qr_data="", text="待整理的物品", length_mm=65))
    assert first.last_result is None
    first.close()
    second = MainWindow(offline=True, data_dir=tmp_path)
    assert second.spec().qr_data == ""
    assert second.spec().text == "待整理的物品"
    assert second.spec().length_mm == 65
    assert second.last_result is None
    second.close()


def test_template_embeds_inactive_image_and_preserves_raster(window, tmp_path):
    path = tmp_path/"source.png"
    image = Image.new("RGBA", (320, 96), (255, 255, 255, 0))
    for x in range(40, 70):
        for y in range(25, 55):
            image.putpixel((x, y), (0, 0, 0, 255))
    image.save(path)
    spec = LabelSpec(text="模板", image_path=str(path))
    expected = render_label(replace(spec, mode="image")).raster
    window.apply_spec(spec)
    template = tmp_path/"sample.mlabel"
    window.write_template(template)
    data = json.loads(template.read_text(encoding="utf-8"))
    assert data["spec"]["image_path"] == ""
    assert "image_png" in data
    path.unlink()
    window.apply_spec(LabelSpec())
    window.read_template(template)
    assert window.spec().text == "模板"
    assert render_label(replace(window.spec(), mode="image")).raster == expected


def test_unknown_template_fields_do_not_replace_editor(window, tmp_path):
    before = window.spec()
    path = tmp_path/"unsupported.mlabel"
    atomic_json(path, {"format":"mijia-label-studio", "version":1, "spec":{"unexpected":True}})
    with pytest.raises(ValueError):
        window.read_template(path)
    assert window.spec() == before


def test_print_freezes_label_and_restores_editor_on_done(window):
    window.last_state = {"connected": True}
    window.busy = "print_raster"
    window._enable_controls()
    assert not window.editor_panel.isEnabled()
    assert not window.presets_panel.isEnabled()
    assert not window.print_button.isEnabled()
    assert not window.preview.interactive
    before = window.spec()
    window.add_text_block()
    window.move_text_block(0, 0, 0)
    assert window.spec() == before
    window._operation_done("print_raster", {"confirmed":True, "copies":1})
    assert window.editor_panel.isEnabled()
    assert window.presets_panel.isEnabled()
    assert window.print_button.isEnabled()
    assert window.preview.interactive


def test_unconfirmed_job_never_shows_success(window):
    window._operation_done("print_raster", {"confirmed":False, "copies":1})
    assert "未获得可靠" in window.notice.text()
    assert "已确认完成" not in window.notice.text()


def test_text_blocks_keep_independent_content_and_styles(window):
    window.text.setPlainText("主标题")
    window.font_size.setValue(30)
    window.add_text_block()
    assert len(window.text_blocks) == 2
    window.text.setPlainText("第二段")
    window.font.setCurrentText("宋体")
    window.font_size.setValue(18)
    window.bold.setChecked(False)
    window.align.setCurrentIndex(2)
    window.block_height.setValue(5)
    window.block_y.setValue(6)
    window.select_block(0)
    assert window.text.toPlainText() == "主标题"
    assert window.font_size.value() == 30
    assert window.bold.isChecked()
    window.select_block(1)
    assert window.text.toPlainText() == "第二段"
    assert window.font.currentText() == "宋体"
    assert window.font_size.value() == 18
    assert not window.bold.isChecked()
    assert window.align.currentIndex() == 2
    assert window.block_y.value() == 6
    assert window.spec().text_blocks[1].height_dots == 40
    window.duplicate_text_block()
    window.text.setPlainText("复制后独立修改")
    assert window.spec().text_blocks[1].text == "第二段"
    window.delete_text_block()
    assert len(window.spec().text_blocks) == 2


def test_preview_drag_and_keyboard_move_only_selected_block(window, application):
    window.apply_spec(LabelSpec(length_mm=60, text_blocks=[
        TextBlock(text="A", x_dots=8, y_dots=8, width_dots=100, height_dots=40),
        TextBlock(text="B", x_dots=240, y_dots=8, width_dots=100, height_dots=40),
    ]))
    window.show()
    application.processEvents()
    start = window.preview.block_rect(1).center().toPoint()
    scale = window.preview.label_rect().width()/480
    end = start+QPoint(round(24*scale), round(16*scale))
    QTest.mousePress(window.preview, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(window.preview, end)
    QTest.mouseRelease(window.preview, Qt.MouseButton.LeftButton, pos=end)
    result = window.spec().text_blocks
    assert window.active_block == 1
    assert (result[0].x_dots, result[0].y_dots) == (8, 8)
    assert abs(result[1].x_dots-264) <= 1
    assert abs(result[1].y_dots-24) <= 1
    old_x = result[1].x_dots
    QTest.keyClick(window.preview, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert window.spec().text_blocks[1].x_dots == old_x+8


def test_layout_shortening_and_arrangement_keep_blocks_on_label(window):
    window.add_text_block()
    window.add_text_block()
    window.arrange_text_blocks(True)
    blocks = window.spec().text_blocks
    assert all(a.x_dots+a.width_dots+4 <= b.x_dots for a, b in zip(blocks, blocks[1:]))
    window.length.setValue(10)
    blocks = window.spec().text_blocks
    assert all(b.x_dots+b.width_dots <= 80 for b in blocks)
    window.arrange_text_blocks(False)
    blocks = window.spec().text_blocks
    assert all(a.y_dots+a.height_dots+4 <= b.y_dots for a, b in zip(blocks, blocks[1:]))
    assert blocks[-1].y_dots+blocks[-1].height_dots <= 96


def test_v2_template_roundtrip_preserves_all_blocks_and_raster(window, tmp_path):
    window.apply_spec(LabelSpec(length_mm=60, text_blocks=[
        TextBlock(text="电源线", x_dots=8, y_dots=8, width_dots=200, height_dots=72,
                  font_px=30, align="center"),
        TextBlock(text="A-012", x_dots=240, y_dots=24, width_dots=200, height_dots=40,
                  font_family="Arial", font_px=18, bold=False),
    ]))
    expected = window.spec().text_blocks
    raster = window.last_result.raster
    path = tmp_path/"two-blocks.mlabel"
    window.write_template(path)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 2
    window.apply_spec(LabelSpec())
    window.read_template(path)
    assert window.spec().text_blocks == expected
    assert window.last_result.raster == raster


def test_v1_template_migrates_without_changing_printed_pixels(window, tmp_path):
    legacy = LabelSpec(text="旧模板\n继续使用", length_mm=50, font_px=28, align="left")
    data = asdict(legacy)
    data.pop("text_blocks")
    path = tmp_path/"legacy.mlabel"
    atomic_json(path, {"format":"mijia-label-studio", "version":1, "spec":data})
    window.read_template(path)
    assert len(window.spec().text_blocks) == 1
    assert window.last_result.raster == render_label(legacy).raster


def test_multiple_blocks_and_blank_active_draft_survive_restart(application, tmp_path):
    first = MainWindow(offline=True, data_dir=tmp_path)
    first.text.setPlainText("保留的内容")
    first.add_text_block()
    first.text.clear()
    first.close()
    second = MainWindow(offline=True, data_dir=tmp_path)
    assert [b.text for b in second.spec().text_blocks] == ["保留的内容", ""]
    assert second.last_result is not None
    second.close()


def test_block_limit_and_last_block_cannot_be_deleted(window):
    window.delete_text_block()
    assert len(window.text_blocks) == 1
    window.apply_spec(LabelSpec(text_blocks=[TextBlock(text=str(i)) for i in range(32)]))
    window.add_text_block()
    window.duplicate_text_block()
    assert len(window.spec().text_blocks) == 32
    assert not window.add_block_button.isEnabled()


def test_clear_preview_is_high_resolution_and_does_not_change_print_data(window):
    window.apply_spec(LabelSpec(text="清晰文字 A-012", length_mm=60, font_px=30))
    original = window.last_result.raster
    spec = window.spec()
    assert window.preview.smooth
    assert window.preview._image.width() == 480*4
    window.preview_mode.setCurrentIndex(1)
    assert not window.preview.smooth
    assert window.preview._image.width() == 480
    assert window.last_result.raster == original
    assert window.spec() == spec
    window.preview_mode.setCurrentIndex(0)
    assert window.preview.smooth
    assert window.last_result.raster == original


def layout_blocks():
    return [
        TextBlock("乙", 104, 22, 85, 48, "宋体", 18, False, "right"),
        TextBlock("甲", 8, 5, 57, 70, "微软雅黑", 30, True, "center"),
        TextBlock("三行\n字\nA09", 218, 12, 77, 80, "黑体", 16, False, "left"),
    ]


def test_uniform_is_based_on_active_and_uses_one_actual_size(window):
    window.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    window.select_block(1)
    window.font_size.setValue(36)
    before = window.spec()
    window.uniform_button.click()
    blocks = window.spec().text_blocks
    px = blocks[0].font_px
    assert 8 <= px < 36
    assert window.active_block == 1
    assert window.font_size.value() == px
    assert window.last_result.block_font_sizes == [px] * 3
    assert blocks == [replace(b, font_family="微软雅黑", bold=True, font_px=px) for b in before.text_blocks]
    window.undo_layout_button.click()
    assert window.spec() == before


def test_disabled_autofit_does_not_force_unprintable_uniform_font(window):
    window.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    window.select_block(1)
    window.autofit.setChecked(False)
    window.render_preview()
    before = window.spec()
    raster = window.last_result.raster
    window.uniform_button.click()
    assert "未更改" in window.notice.text()
    assert window.spec() == before
    assert window.last_result.raster == raster
    assert not window.undo_layout_button.isEnabled()


def test_horizontal_spacing_preserves_order_size_and_selection_across_undo(window):
    window.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    before = window.spec().text_blocks
    window.gap.setValue(1.38)
    window.hspace_button.click()
    assert window.gap.value() == 1.375
    blocks = window.spec().text_blocks
    assert blocks == [replace(before[0], x_dots=76), before[1], replace(before[2], x_dots=172)]
    assert window.block_x.value() == 76/8
    window.edge_buttons["top"].click()
    assert window.spec().text_blocks == [replace(b, y_dots=5, valign="top") for b in blocks]
    window.select_block(2)
    window.undo_layout_button.click()
    assert window.spec().text_blocks == blocks
    assert window.active_block == 2
    window.gap.setValue(0)
    window.hspace_button.click()
    assert [b.x_dots for b in window.text_blocks] == [65, 8, 150]
    window.undo_layout_button.click()
    window.undo_layout_button.click()
    assert window.spec().text_blocks == before
    assert not window.undo_layout_button.isEnabled()


def test_adjust_length_is_explicit_and_can_be_undone(window):
    blocks = [TextBlock("01", 0, 6, 80, 80), TextBlock("02", 80, 6, 80, 80)]
    window.apply_spec(LabelSpec(length_mm=20, text_blocks=blocks))
    window.gap.setValue(1.125)
    window.hspace_button.click()
    assert window.spec().text_blocks == blocks
    assert window.length.value() == 20 and not window.extend_button.isHidden()
    window.extend_button.click()
    assert window.length.value() == 22
    assert window.spec().text_blocks == [blocks[0], replace(blocks[1], x_dots=89)]
    assert window.last_result.length_dots == 176
    window.undo_layout_button.click()
    assert window.spec().text_blocks == blocks
    assert window.length.value() == 20
    assert window.last_result.length_dots == 160
    window.gap.setValue(150)
    window.hspace_button.click()
    assert window.spec().text_blocks == blocks
    assert window.extend_button.isHidden()
    assert not window.undo_layout_button.isEnabled()


def test_vertical_spacing_slides_to_fit_and_rejects_overflow(window):
    blocks = [TextBlock("A", 17, 43, 80, 34), TextBlock("B", 32, 27, 86, 40)]
    window.apply_spec(LabelSpec(text_blocks=blocks))
    window.gap.setValue(1)
    window.vspace_button.click()
    assert window.spec().text_blocks == [replace(blocks[0], y_dots=62), replace(blocks[1], y_dots=14)]
    before = window.spec()
    window.gap.setValue(3)
    window.vspace_button.click()
    assert window.spec() == before
    assert window.extend_button.isHidden()
    assert "12 mm" in window.notice.text()


@pytest.mark.parametrize("edge", ["top", "center", "bottom"])
def test_alignment_template_roundtrip_and_subsequent_edits(window, tmp_path, edge):
    window.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    window.gap.setValue(.625)
    window.edge_buttons[edge].click()
    blocks = window.spec().text_blocks
    assert [b.x_dots for b in blocks] == [104, 8, 218]
    if edge == "top":
        assert all(b.y_dots == 5 for b in blocks)
    elif edge == "bottom":
        assert all(b.y_dots + b.height_dots == 92 for b in blocks)
    else:
        assert all(b.y_dots + b.height_dots // 2 == 48 for b in blocks)
    window.text.setPlainText("新")
    assert not window.undo_layout_button.isEnabled()
    window.select_block(2)
    window.select_block(0)
    assert all(b.valign == edge for b in window.spec().text_blocks)
    before = window.spec()
    raster = window.last_result.raster
    template = tmp_path/"layout.mlabel"
    window.write_template(template)
    assert json.loads(template.read_text(encoding="utf-8"))["version"] == (2 if edge == "center" else 3)
    window.apply_spec(LabelSpec(), 0)
    window.read_template(template)
    assert window.spec() == before
    assert window.gap.value() == .625 and window.last_result.raster == raster
    assert not window.undo_layout_button.isEnabled()


def test_layout_draft_roundtrip(application, tmp_path):
    first = MainWindow(offline=True, data_dir=tmp_path)
    first.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    first.gap.setValue(.25)
    first.hspace_button.click()
    first.uniform_button.click()
    first.edge_buttons["bottom"].click()
    expected = first.spec()
    raster = first.last_result.raster
    first.close()
    second = MainWindow(offline=True, data_dir=tmp_path)
    assert second.spec() == expected
    assert second.last_result.raster == raster and second.gap.value() == .25
    second.close()


def test_batch_controls_are_guarded_during_print_and_outside_text(window):
    assert not window.uniform_button.isEnabled()
    assert not window.hspace_button.isEnabled()
    window.apply_spec(LabelSpec(text_blocks=layout_blocks()))
    window.busy = "print_raster"
    window._enable_controls()
    assert not window.batch_panel.isEnabled()
    before = window.spec()
    window.distribute_blocks(True)
    window.unify_font()
    window.align_all("bottom")
    assert window.spec() == before
    window.busy = None
    window.tabs.setCurrentIndex(1)
    assert window.batch_panel.isHidden()
    window.distribute_blocks(False)
    window.unify_font()
    window.align_all("top")
    assert window.spec().text_blocks == before.text_blocks


def test_malformed_gap_cannot_replace_label(window, tmp_path):
    before = window.spec()
    template = tmp_path/"invalid.mlabel"
    atomic_json(template, {"format": "mijia-label-studio", "version": 3, "spec": {}, "gap_dots": True})
    with pytest.raises(ValueError, match="间距"):
        window.read_template(template)
    assert window.spec() == before


def test_last_connected_device_survives_restart_without_scanning(application, tmp_path):
    first = MainWindow(offline=True, data_dir=tmp_path)
    first._operation_done("connect", {"connected": True, "address": "AA:BB:CC:DD:EE:FF", "name": "MJBQDYJ1-WC"})
    first.close()

    second = MainWindow(offline=True, data_dir=tmp_path)
    assert second.last_address == "AA:BB:CC:DD:EE:FF"
    assert second.last_device_name == "MJBQDYJ1-WC"
    assert second.devices.count() == 1
    current = second.devices.currentItem()
    assert current is not None
    assert current.data(Qt.ItemDataRole.UserRole)["address"] == "AA:BB:CC:DD:EE:FF"
    assert second.connect_button.isEnabled()

    calls = []
    class DummyBridge:
        def submit(self, operation, *args):
            calls.append((operation, args))

        def close(self):
            pass

    second.bridge = DummyBridge()
    second.toggle_connection()
    assert calls == [("connect", ("AA:BB:CC:DD:EE:FF",))]
    second.close()


def test_qr_caption_multiline_drag_and_reset(window):
    window.apply_spec(LabelSpec(mode="qr", length_mm=50, qr_data="abc", qr_caption="第一行\n第二行"))
    assert window.qr_caption.toPlainText() == "第一行\n第二行"
    assert window.preview.interactive
    assert len(window.preview.blocks) == 1
    assert not window.reset_qr_caption_button.isEnabled()

    ox, oy, _, _ = window.preview.blocks[0]
    before_raster = window.last_result.raster
    window.move_text_block(0, ox + 16, max(0, oy - 6))
    assert window.spec().qr_caption_x_dots == ox + 16
    assert window.spec().qr_caption_y_dots == max(0, oy - 6)
    assert window.last_result.raster != before_raster
    assert window.reset_qr_caption_button.isEnabled()

    window.reset_qr_caption_position()
    assert window.spec().qr_caption_x_dots == -1
    assert window.spec().qr_caption_y_dots == -1
    assert window.last_result.raster == before_raster
    assert not window.reset_qr_caption_button.isEnabled()
