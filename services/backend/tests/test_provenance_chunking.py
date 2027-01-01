"""Regression tests for parser/chunker provenance schema v2."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.kltn_ai.integrations.indexing.chunking import (  # noqa: E402
    approx_token_count,
    chunk_elements,
)
from src.kltn_ai.integrations.parsing.text_normalization import (  # noqa: E402
    normalize_with_mapping,
    sha256_text,
    stable_element_key,
)


def _element(
    raw_text: str,
    *,
    block_index: int,
    element_type: str = "paragraph",
    section_path: list[str] | None = None,
    document_version_id: str = "doc-version-1",
    preserve_newlines: bool = False,
) -> dict:
    normalized = normalize_with_mapping(
        raw_text,
        preserve_newlines=preserve_newlines,
    )
    locator = {
        "locator_version": 1,
        "source_kind": "synthetic",
        "coordinate_system": {"text": "unicode_code_point", "bbox": None},
        "offset_convention": "half_open",
        "page_index": 0,
        "page_number": 1,
        "page_label": "1",
        "bbox": None,
        "section_path": list(section_path or []),
        "block_id": f"block-{block_index}",
        "block_index": block_index,
        "raw_char_start": 0,
        "raw_char_end": len(raw_text),
    }
    element_key = stable_element_key(
        document_version_id=document_version_id,
        element_type=element_type,
        raw_text_sha256=sha256_text(raw_text),
        locator=locator,
    )
    return {
        "schema_version": 2,
        "document_version_id": document_version_id,
        "generation_key": "parse-generation-1",
        "element_key": element_key,
        "order": block_index,
        "type": element_type,
        "raw_text": raw_text,
        "normalized_text": normalized.text,
        "text": normalized.text,
        "raw_text_sha256": sha256_text(raw_text),
        "normalized_text_sha256": sha256_text(normalized.text),
        "section_path": list(section_path or []),
        "structure_path": list(section_path or []),
        "locator": locator,
        "normalization_map": normalized.normalization_map,
    }


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_normalization_map_is_exact_for_nfkc_zero_width_and_whitespace():
    raw = "oﬃce\u200b   A"
    normalized = normalize_with_mapping(raw)

    assert normalized.text == "office A"
    segments = normalized.normalization_map["segments"]
    assert len(segments) == len(normalized.text)

    ligature_spans = [
        (segment["raw_start"], segment["raw_end"])
        for segment in segments[1:4]
    ]
    assert ligature_spans == [(1, 2), (1, 2), (1, 2)]
    assert raw[1:2] == "ﬃ"

    space_segment = segments[6]
    assert normalized.text[space_segment["normalized_start"]] == " "
    assert raw[space_segment["raw_start"] : space_segment["raw_end"]] == "   "


def test_chunks_are_byte_deterministic_and_use_stable_non_ordinal_ids():
    elements = [
        _element("Đoạn thứ nhất có đủ nội dung.", block_index=1, section_path=["A"]),
        _element("Đoạn thứ hai có thêm bằng chứng.", block_index=2, section_path=["A"]),
    ]

    first = chunk_elements(elements, max_tokens=40, min_tokens=0)
    second = chunk_elements(deepcopy(elements), max_tokens=40, min_tokens=0)

    assert _canonical(first) == _canonical(second)
    assert all(chunk["chunk_id"] == chunk["chunk_key"] for chunk in first)
    assert all(chunk["chunk_id"].startswith("chk-") for chunk in first)
    assert [chunk["order"] for chunk in first] == list(range(len(first)))

    reordered_metadata = deepcopy(elements)
    reordered_metadata[0]["order"] = 99
    reordered_metadata[1]["order"] = 100
    assert [chunk["chunk_key"] for chunk in chunk_elements(
        reordered_metadata, max_tokens=40, min_tokens=0
    )] == [chunk["chunk_key"] for chunk in first]

    ignored_heading = _element(
        "Phần không đóng góp nội dung chunk",
        block_index=0,
        element_type="heading",
        section_path=[],
    )
    with_preceding_heading = chunk_elements(
        [ignored_heading, *elements], max_tokens=40, min_tokens=0
    )
    assert [chunk["chunk_key"] for chunk in with_preceding_heading] == [
        chunk["chunk_key"] for chunk in first
    ]


def test_duplicate_text_at_distinct_locators_has_distinct_identity():
    text = "Nội dung giống nhau nhưng nằm ở hai vị trí khác nhau."
    elements = [
        _element(text, block_index=10, section_path=["A"]),
        _element(text, block_index=20, section_path=["B"]),
    ]

    chunks = chunk_elements(elements, max_tokens=100, min_tokens=0)

    assert len(chunks) == 2
    assert chunks[0]["normalized_text"] == chunks[1]["normalized_text"]
    assert chunks[0]["element_ids"] != chunks[1]["element_ids"]
    assert chunks[0]["chunk_key"] != chunks[1]["chunk_key"]


def test_long_paragraph_is_split_with_exact_half_open_source_spans():
    raw = "  " + " ".join(f"từ{i}" for i in range(120)) + "  "
    element = _element(raw, block_index=1, section_path=["Long"])

    chunks = chunk_elements([element], max_tokens=12, min_tokens=0)

    assert len(chunks) > 1
    assert all(chunk["token_count"] <= 12 for chunk in chunks)
    assert all(approx_token_count(chunk["normalized_text"]) <= 12 for chunk in chunks)
    assert all(len(chunk["source_spans"]) == 1 for chunk in chunks)

    previous_normalized_end = 0
    previous_raw_end = 0
    rebuilt_normalized = ""
    for chunk in chunks:
        span = chunk["source_spans"][0]
        assert span["element_normalized_char_start"] == previous_normalized_end
        assert span["element_raw_char_start"] >= previous_raw_end
        assert span["element_normalized_char_start"] < span["element_normalized_char_end"]
        assert span["element_raw_char_start"] < span["element_raw_char_end"]
        assert chunk["raw_text"] == raw[
            span["element_raw_char_start"] : span["element_raw_char_end"]
        ]
        rebuilt_normalized += chunk["normalized_text"]
        previous_normalized_end = span["element_normalized_char_end"]
        previous_raw_end = span["element_raw_char_end"]

    assert rebuilt_normalized.replace(" ", "") == element["normalized_text"].replace(" ", "")
    assert previous_normalized_end == len(element["normalized_text"])


def test_long_table_and_single_long_row_are_split_and_remain_table_chunks():
    rows = [
        "\t".join([f"hàng{i}", " ".join(f"giá_trị_{i}_{j}" for j in range(18))])
        for i in range(12)
    ]
    element = _element(
        "\n".join(rows),
        block_index=4,
        element_type="table",
        section_path=["Bảng"],
        preserve_newlines=True,
    )

    chunks = chunk_elements([element], max_tokens=15, min_tokens=0)

    assert len(chunks) > len(rows)
    assert all(chunk["type"] == "table" for chunk in chunks)
    assert all(chunk["token_count"] <= 15 for chunk in chunks)
    assert all(chunk["source_spans"][0]["element_key"] == element["element_key"] for chunk in chunks)


def test_chunk_normalization_map_and_source_spans_resolve_to_raw_text():
    element = _element(
        "oﬃce\u200b   A và nội dung tiếp theo",
        block_index=7,
        section_path=["Unicode"],
    )
    [chunk] = chunk_elements([element], max_tokens=100, min_tokens=0)

    char_map = chunk["normalization_map"]["normalized_char_to_raw_span"]
    assert len(char_map) == len(chunk["normalized_text"])
    for normalized_index, (raw_start, raw_end) in enumerate(char_map):
        assert 0 <= raw_start <= raw_end <= len(chunk["raw_text"])
        assert chunk["raw_text"][raw_start:raw_end]
        if chunk["normalized_text"][normalized_index] == " ":
            assert chunk["raw_text"][raw_start:raw_end].isspace()

    [source_span] = chunk["source_spans"]
    assert source_span["element_raw_char_start"] == 0
    assert source_span["element_raw_char_end"] == len(element["raw_text"])
    assert source_span["element_normalized_char_start"] == 0
    assert source_span["element_normalized_char_end"] == len(element["normalized_text"])


def test_legacy_elements_remain_supported_without_claiming_precise_page_index():
    elements = [
        {
            "type": "paragraph",
            "text": "Đầu vào legacy vẫn phải chạy.",
            "para_index": 3,
            "page": 8,
            "section_path": ["Legacy"],
        }
    ]

    [chunk] = chunk_elements(elements, max_tokens=100, min_tokens=0)

    assert chunk["document_version_id"].startswith("legacy:sha256:")
    assert chunk["locator"]["page_index"] is None
    assert chunk["source_spans"][0]["locator"]["legacy_page"] == 8
    assert chunk["source_refs"] == [3]


def test_invalid_config_mixed_versions_and_duplicate_element_keys_fail_closed():
    one = _element("Một", block_index=1, document_version_id="v1")
    two = _element("Hai", block_index=2, document_version_id="v2")

    with pytest.raises(ValueError, match="max_tokens"):
        chunk_elements([one], max_tokens=0)
    with pytest.raises(ValueError, match="min_tokens"):
        chunk_elements([one], min_tokens=-1)
    with pytest.raises(ValueError, match="mixed document_version_id"):
        chunk_elements([one, two])

    duplicate = deepcopy(one)
    duplicate["locator"]["block_index"] = 99
    with pytest.raises(ValueError, match="element_key values must be unique"):
        chunk_elements([one, duplicate])


# ---------- chunker 2.1.0: ranh giới tự nhiên khi phải cắt, gộp chunk nhỏ theo mục đầy đủ ----------

from src.kltn_ai.integrations.indexing.chunking import _sentence_starts  # noqa: E402


def _words(text: str) -> list[str]:
    return text.split()


def test_bang_dai_chi_cat_o_ranh_gioi_hang_khi_moi_hang_vua_ngan_sach():
    rows = [f"hang{i}\tgia tri a{i} gia tri b{i} gia tri c{i}" for i in range(10)]   # moi hang 8 tu
    element = _element("\n".join(rows), block_index=0, element_type="table",
                       section_path=["Bang"], preserve_newlines=True)
    chunks = chunk_elements([element], max_tokens=30, min_tokens=0)   # 30 token ~ 23 tu: toi da 2 hang
    expected_rows = [" ".join(row.split()) for row in rows]
    assert len(chunks) > 1
    seen = []
    for chunk in chunks:
        lines = chunk["normalized_text"].strip().split("\n")
        assert all(line in expected_rows for line in lines), lines    # khong dong nao bi cat giua hang
        seen.extend(lines)
    assert seen == expected_rows                                      # du hang, dung thu tu, khong lap


def test_hang_bang_qua_dai_van_bi_cat_theo_tu_va_khong_mat_chu():
    long_row = "hangdai\t" + " ".join(f"o{j}" for j in range(60))
    element = _element("\n".join(["a\tb", long_row, "c\td"]), block_index=0, element_type="table",
                       section_path=["Bang"], preserve_newlines=True)
    chunks = chunk_elements([element], max_tokens=15, min_tokens=0)
    assert all(chunk["token_count"] <= 15 for chunk in chunks)
    assert _words(" ".join(chunk["normalized_text"] for chunk in chunks)) == _words(element["normalized_text"])


def test_hai_muc_con_khac_nhau_khong_bi_gop_du_deu_ngan():
    first = _element("Doan ngan thuoc muc con mot.", block_index=0, section_path=["Chuong 1", "Muc 1.1"])
    second = _element("Doan ngan thuoc muc con hai.", block_index=1, section_path=["Chuong 1", "Muc 1.2"])
    chunks = chunk_elements([first, second], max_tokens=400, min_tokens=40)
    assert len(chunks) == 2
    assert [chunk["normalized_text"] for chunk in chunks] == [first["normalized_text"], second["normalized_text"]]


def test_hai_doan_ngan_cung_muc_van_duoc_gop():
    first = _element("Doan ngan thu nhat.", block_index=0, section_path=["Chuong 1", "Muc 1.1"])
    second = _element("Doan ngan thu hai.", block_index=1, section_path=["Chuong 1", "Muc 1.1"])
    assert len(chunk_elements([first, second], max_tokens=400, min_tokens=40)) == 1


def test_doan_van_dai_cat_o_dau_cau_thay_vi_giua_cau():
    sentences = [f"Cau so {i} noi ve mot y rieng biet trong bao cao nay cua nhom." for i in range(8)]   # moi cau 14 tu
    element = _element(" ".join(sentences), block_index=0, section_path=["Muc"])
    chunks = chunk_elements([element], max_tokens=50, min_tokens=0)       # 50 token ~ 38 tu: cat theo tu se roi giua cau thu 3
    assert len(chunks) > 1
    for chunk in chunks:
        text = chunk["normalized_text"].strip()
        assert text.startswith("Cau so") and text.endswith("nhom."), text
    assert _words(" ".join(chunk["normalized_text"] for chunk in chunks)) == _words(element["normalized_text"])


def test_khong_coi_viet_tat_so_thap_phan_va_nhan_hinh_la_het_cau():
    text = "Ket qua la 3.14 theo TS. Nguyen Van Anh. Hinh anh 12: Mo ta mau. Cau cuoi cung o day."
    starts = _sentence_starts(text, 0, len(text))
    assert [text[position:position + 4] for position in starts] == ["Hinh", "Cau "]


def test_dau_cau_qua_som_khong_duoc_dung_de_cat_ra_chunk_qua_nho():
    text = "Mot. " + " ".join(f"tu{j}" for j in range(80)) + "."
    element = _element(text, block_index=0, section_path=["Muc"])
    chunks = chunk_elements([element], max_tokens=50, min_tokens=0)
    assert chunks[0]["token_count"] >= 0.4 * 50
    assert all(chunk["token_count"] <= 50 for chunk in chunks)
    assert _words(" ".join(chunk["normalized_text"] for chunk in chunks)) == _words(element["normalized_text"])


def test_cau_dai_hon_ngan_sach_van_duoc_cat_theo_tu():
    element = _element(" ".join(f"tu{j}" for j in range(100)) + ".", block_index=0, section_path=["Muc"])
    chunks = chunk_elements([element], max_tokens=30, min_tokens=0)
    assert len(chunks) > 1 and all(chunk["token_count"] <= 30 for chunk in chunks)
    assert _words(" ".join(chunk["normalized_text"] for chunk in chunks)) == _words(element["normalized_text"])


def _table_element_with_rows(rows, **kwargs):
    raw_text = "\n".join("\t".join(row) for row in rows)
    element = _element(raw_text, block_index=9, element_type="table", section_path=["Bảng"], preserve_newlines=True)
    element["raw_rows"] = [list(row) for row in rows]
    return element


def test_table_splits_at_real_row_start_not_at_line_break_inside_a_cell():
    # Hàng 3 có ô nhiều dòng; điểm cắt phải rơi vào đầu hàng 3, không rơi vào dòng thứ hai trong ô.
    rows = [
        ["01", "một hai ba bốn năm sáu bảy tám chín mười mười_một mười_hai"],
        ["02", "a1 a2 a3 a4 a5 a6 a7 a8 a9 a10 a11 a12"],
        ["03", "b1 b2\nb3 b4 b5 b6 b7\nb8 b9 b10 b11 b12 b13 b14"],
    ]
    element = _table_element_with_rows(rows)
    chunks = chunk_elements([element], max_tokens=40, min_tokens=0)
    texts = [chunk["normalized_text"] for chunk in chunks]
    assert len(chunks) >= 2
    assert texts[0].rstrip().endswith("a12")       # chunk đầu kết thúc đúng cuối hàng 2
    assert texts[1].startswith("03")               # chunk sau bắt đầu đúng đầu hàng 3
    assert "".join(texts).replace("\n", "").replace(" ", "") == element["normalized_text"].replace("\n", "").replace(" ", "")


def test_table_without_matching_raw_rows_falls_back_to_line_breaks():
    rows = [["01", "x1 x2 x3 x4 x5 x6 x7 x8 x9 x10"], ["02", "y1 y2 y3 y4 y5 y6 y7 y8 y9 y10"]]
    element = _table_element_with_rows(rows)
    element["raw_rows"] = [["khác", "hẳn"]]        # không khớp raw_text -> không dùng
    chunks = chunk_elements([element], max_tokens=14, min_tokens=0)
    assert chunks[0]["normalized_text"].rstrip().endswith("x10")
    assert chunks[1]["normalized_text"].startswith("02")
