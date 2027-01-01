"""Thứ tự đọc theo khối layout (tùy chọn): chữ vẫn do parser đọc, chỉ thứ tự đổi. PDF dựng bằng pymupdf."""
import json
import sys
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.kltn_ai.integrations.parsing.pdf_parser import extract_pdf_elements, load_layout_boxes

BODY = 11
BOXES = [  # rank = thứ tự đọc do mô hình bố cục đưa ra: nửa trên (trái, ghi chú), nửa dưới (trái, ghi chú)
    {"rank": 0, "boxclass": "text", "bbox": [60, 80, 280, 170]},
    {"rank": 1, "boxclass": "text", "bbox": [390, 110, 520, 150]},
    {"rank": 2, "boxclass": "text", "bbox": [60, 380, 280, 470]},
    {"rank": 3, "boxclass": "text", "bbox": [390, 410, 520, 450]},
]


def _build_two_halves(tmp_path, name="t.pdf"):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Muc A tieu de", fontsize=14, fontname="hebo")
    for k in range(3):
        page.insert_text((72, 130 + 16 * k), f"trai A dong {k} noi dung dai mot chut", fontsize=BODY)
    page.insert_text((400, 130), "ghi chu cua A", fontsize=BODY)
    page.insert_text((400, 146), "them mot dong ghi chu A", fontsize=BODY)
    page.insert_text((72, 400), "Muc B tieu de", fontsize=14, fontname="hebo")
    for k in range(3):
        page.insert_text((72, 430 + 16 * k), f"trai B dong {k} noi dung dai mot chut", fontsize=BODY)
    page.insert_text((400, 430), "ghi chu cua B", fontsize=BODY)
    page.insert_text((400, 446), "them mot dong ghi chu B", fontsize=BODY)
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return str(path)


def _text(elements):
    return " ".join(e["raw_text"] for e in elements)


def test_khong_co_khoi_layout_thi_xep_nhu_cu(tmp_path):
    text = _text(extract_pdf_elements(_build_two_halves(tmp_path)))
    # đọc theo cột: ghi chú của A rơi sau phần trái của B (chính là lỗi cần sửa)
    assert text.index("ghi chu cua A") > text.index("trai B dong 2")


def test_khoi_layout_dat_ghi_chu_dung_nua_trang(tmp_path):
    text = _text(extract_pdf_elements(_build_two_halves(tmp_path), layout_boxes={1: BOXES}))
    assert text.index("trai A dong 2") < text.index("ghi chu cua A") < text.index("Muc B")
    assert text.index("Muc B") < text.index("trai B dong 0") < text.index("ghi chu cua B")


def test_khoi_layout_khong_them_bot_chu(tmp_path):
    path = _build_two_halves(tmp_path)
    cu = sorted(_text(extract_pdf_elements(path)).split())
    moi = sorted(_text(extract_pdf_elements(path, layout_boxes={1: BOXES})).split())
    assert cu == moi


def test_trang_khong_co_khoi_roi_ve_cach_cu(tmp_path):
    path = _build_two_halves(tmp_path)
    cu = _text(extract_pdf_elements(path))
    assert _text(extract_pdf_elements(path, layout_boxes={7: BOXES})) == cu    # khối của trang khác
    assert _text(extract_pdf_elements(path, layout_boxes={})) == cu


def test_doc_khoi_layout_tu_json(tmp_path):
    f = tmp_path / "khoi.json"
    f.write_text(json.dumps({"pages": [{"page_number": 1, "boxes": BOXES}]}), encoding="utf8")
    boxes = load_layout_boxes(str(f))
    assert boxes[1][1]["rank"] == 1
    text = _text(extract_pdf_elements(_build_two_halves(tmp_path), layout_boxes=boxes))
    assert text.index("ghi chu cua A") < text.index("Muc B")
