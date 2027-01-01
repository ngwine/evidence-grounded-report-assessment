"""Conservative citation marker ↔ bibliography candidate provenance tests."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.kltn_ai.integrations.indexing.chunking import chunk_elements  # noqa: E402
from src.kltn_ai.integrations.parsing.citation_markers import (  # noqa: E402
    extract_citation_candidates,
)
from src.kltn_ai.integrations.parsing.docx_parser import extract_docx_elements  # noqa: E402
from src.kltn_ai.integrations.parsing.text_normalization import (  # noqa: E402
    normalize_with_mapping,
)


def _element(raw: str, key: str, *, path: list[str], page: int = 0) -> dict:
    normalized = normalize_with_mapping(raw)
    return {
        "schema_version": 2,
        "document_version_id": "version-test-1",
        "generation_key": "parser-generation-test-1",
        "element_key": key,
        "type": "paragraph",
        "raw_text": raw,
        "normalized_text": normalized.text,
        "normalization_map": normalized.normalization_map,
        "structure_path": path,
        "locator": {
            "locator_version": 1,
            "source_kind": "pdf",
            "offset_convention": "half_open",
            "page_index": page,
            "page_label": str(page + 1),
            "bbox": [1, 2, 3, 4],
            "block_id": key,
            "section_path": path,
        },
    }


def _chunks(*elements: dict) -> list[dict]:
    return chunk_elements(elements, max_tokens=400, min_tokens=0)


def _by_text(items: list[dict], text: str) -> dict:
    return next(item for item in items if item["normalized_text"] == text)


def test_numeric_and_author_year_candidates_keep_exact_parser_spans():
    report = (
        "Kết quả trong [1, 2–3] và (Oﬃce, 2020) cần kiểm chứng. "
        "Một đoạn khác nhắc Smith (2021)."
    )
    elements = [
        _element(report, "body", path=["Nội dung"], page=1),
        _element("[1] A source.", "ref1", path=["TÀI LIỆU THAM KHẢO"], page=2),
        _element("[2] B source.", "ref2", path=["TÀI LIỆU THAM KHẢO"], page=2),
        _element("[3] Office, J. (2020). C source.", "ref3", path=["TÀI LIỆU THAM KHẢO"], page=3),
        _element("Smith, A. (2021). D source.", "ref4", path=["TÀI LIỆU THAM KHẢO"], page=3),
    ]
    output = extract_citation_candidates(_chunks(*elements))
    assert len(output["markers"]) == 3
    assert len(output["bibliography_entries"]) == 4

    numeric = _by_text(output["markers"], "[1, 2–3]")
    assert numeric["keys"] == ["numeric:1", "numeric:2", "numeric:3"]
    assert numeric["link_status"] == "CANDIDATE_LINK"
    assert len(numeric["candidate_entry_ids"]) == 3
    assert numeric["verification_status"] == "UNKNOWN"
    assert numeric["span"]["element_key"] == "body"
    assert numeric["span"]["locator"]["page_index"] == 1
    assert numeric["span"]["locator"]["bbox"] == [1, 2, 3, 4]
    raw_start = numeric["span"]["element_raw_char_start"]
    raw_end = numeric["span"]["element_raw_char_end"]
    assert report[raw_start:raw_end] == numeric["raw_text"] == "[1, 2–3]"

    unicode_citation = _by_text(output["markers"], "(Office, 2020)")
    assert unicode_citation["raw_text"] == "(Oﬃce, 2020)"
    assert unicode_citation["link_status"] == "CANDIDATE_LINK"
    assert unicode_citation["keys"] == ["author-year:office:2020"]
    raw_start = unicode_citation["span"]["element_raw_char_start"]
    raw_end = unicode_citation["span"]["element_raw_char_end"]
    assert report[raw_start:raw_end] == "(Oﬃce, 2020)"

    narrative = _by_text(output["markers"], "Smith (2021)")
    assert narrative["link_status"] == "CANDIDATE_LINK"
    assert narrative["span"]["element_key"] == "body"
    assert all(entry["verification_status"] == "UNKNOWN" for entry in output["bibliography_entries"])


def test_unknown_duplicate_and_unsupported_keys_do_not_become_verified():
    elements = [
        _element("Xem [1], [9], [1-], [2-60] và (Smith, 2020).", "body", path=["Nội dung"]),
        _element("[1] Smith, J. (2020). First.", "ref1", path=["References"]),
        _element("[1] Smith, A. (2020). Duplicate.", "ref2", path=["References"]),
    ]
    result = extract_citation_candidates(_chunks(*elements))
    markers = result["markers"]
    assert _by_text(markers, "[1]")["link_status"] == "UNRESOLVED_AMBIGUOUS"
    assert len(_by_text(markers, "[1]")["ambiguous_entry_ids"]) == 2
    assert _by_text(markers, "[9]")["link_status"] == "UNRESOLVED_NOT_FOUND"
    assert _by_text(markers, "[1-]")["link_status"] == "UNRESOLVED_UNSUPPORTED_FORMAT"
    assert _by_text(markers, "[2-60]")["link_status"] == "UNRESOLVED_UNSUPPORTED_FORMAT"
    assert _by_text(markers, "(Smith, 2020)")["link_status"] == "UNRESOLVED_AMBIGUOUS"
    assert all(item["verification_status"] == "UNKNOWN" for item in markers)
    assert all(item["confidence_calibrated"] is False for item in markers)


def test_reference_section_is_explicit_and_no_bibliography_stays_unresolved():
    elements = [
        _element("As stated in [7].", "body", path=["Methods"]),
        _element("[7] Looks like a reference but remains body text.", "not-ref", path=["Results"]),
    ]
    result = extract_citation_candidates(_chunks(*elements))
    assert result["bibliography_entries"] == []
    assert all(marker["link_status"] == "UNRESOLVED_NO_BIBLIOGRAPHY" for marker in result["markers"])


def test_joined_chunk_keeps_element_not_synthetic_joiner_offsets():
    first = _element("First paragraph with [1].", "body-a", path=["Methods"])
    second = _element("Second paragraph with [2].", "body-b", path=["Methods"])
    reference = _element("[1] Source A.", "ref-a", path=["References"])
    chunks = _chunks(first, second, reference)
    assert any(len(chunk["source_spans"]) == 2 for chunk in chunks)
    result = extract_citation_candidates(chunks)
    marker = _by_text(result["markers"], "[2]")
    assert marker["span"]["element_key"] == "body-b"
    a, b = marker["span"]["element_raw_char_start"], marker["span"]["element_raw_char_end"]
    assert second["raw_text"][a:b] == "[2]"
    assert marker["link_status"] == "UNRESOLVED_NOT_FOUND"


def test_result_is_deterministic_when_chunk_iteration_order_changes():
    chunks = _chunks(
        _element("See [1].", "body", path=["Methods"]),
        _element("[1] Source A.", "ref", path=["References"]),
    )
    forward = extract_citation_candidates(chunks)
    backward = extract_citation_candidates(reversed(chunks))
    assert json.dumps(forward, sort_keys=True) == json.dumps(backward, sort_keys=True)


@pytest.mark.parametrize("damage", ["mixed_version", "missing_map", "duplicate_chunk"])
def test_malformed_or_mixed_provenance_fails_closed(damage):
    chunks = _chunks(
        _element("See [1].", "body", path=["Methods"]),
        _element("[1] Source A.", "ref", path=["References"]),
    )
    if damage == "mixed_version":
        chunks[-1]["document_version_id"] = "another-version"
    elif damage == "missing_map":
        chunks[0]["normalization_map"] = {}
    else:
        chunks.append(chunks[0])
    with pytest.raises(ValueError):
        extract_citation_candidates(chunks)


def test_real_docx_parser_output_roundtrips_citation_provenance(tmp_path):
    from docx import Document

    path = tmp_path / "citations.docx"
    document = Document()
    document.add_heading("Background", level=1)
    document.add_paragraph("Smith (2020) reports a result [1].")
    document.add_heading("References", level=1)
    document.add_paragraph("[1] Smith, J. (2020). Title.")
    document.save(path)

    elements = extract_docx_elements(path)
    result = extract_citation_candidates(chunk_elements(elements))
    assert len(result["bibliography_entries"]) == 1
    assert {item["normalized_text"] for item in result["markers"]} == {"Smith (2020)", "[1]"}
    assert all(item["link_status"] == "CANDIDATE_LINK" for item in result["markers"])
    for marker in result["markers"]:
        assert marker["span"]["locator"]["source_kind"] == "docx"
        assert marker["span"]["locator"]["page_index"] is None


def _docx_with_reference_table(path, rows, *, heading="References", in_body=False):
    from docx import Document

    document = Document()
    document.add_heading("Background", level=1)
    document.add_paragraph("Retrieval is covered in [1] and also in [2], but not in [5].")
    if in_body:
        table = document.add_table(rows=len(rows), cols=2)
        for index, (number, text) in enumerate(rows):
            table.cell(index, 0).text, table.cell(index, 1).text = number, text
        document.add_heading(heading, level=1)
    else:
        document.add_heading(heading, level=1)
        table = document.add_table(rows=len(rows), cols=2)
        for index, (number, text) in enumerate(rows):
            table.cell(index, 0).text, table.cell(index, 1).text = number, text
    document.save(path)


def test_bracket_numbered_reference_table_becomes_bibliography_entries(tmp_path):
    path = tmp_path / "table_refs.docx"
    _docx_with_reference_table(path, [
        ("[1] ", "Smith, J., \u201cFirst work\u201d, 2020. [Online]. Available: https://example.org/a."),
        ("[2] ", "Jones, K., Second work, 2021."),
    ])
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    entries = result["bibliography_entries"]
    # Entries come back sorted by id (a hash), so compare as a set of keys.
    assert sorted(entry["keys"][0] for entry in entries) == ["numeric:1", "numeric:2"]
    assert all(entry["parse_status"] == "PARSED" for entry in entries)
    markers = {item["normalized_text"]: item for item in result["markers"]}
    assert markers["[1]"]["link_status"] == "CANDIDATE_LINK"
    assert markers["[2]"]["link_status"] == "CANDIDATE_LINK"
    assert markers["[5]"]["link_status"] == "UNRESOLVED_NOT_FOUND"
    # The entry offsets must point back to the exact parser-element text.
    for entry in entries:
        assert entry["raw_text"].startswith("[")
        assert entry["span"]["locator"]["source_kind"] == "docx"


def test_reference_table_row_with_line_break_inside_cell_stays_one_entry(tmp_path):
    path = tmp_path / "table_refs_break.docx"
    _docx_with_reference_table(path, [
        ("[1] ", "Smith, J., First work.\nAvailable: https://example.org/a."),
        ("[2] ", "Jones, K., Second work."),
    ])
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    entries = result["bibliography_entries"]
    assert len(entries) == 2
    first = next(entry for entry in entries if entry["keys"] == ["numeric:1"])
    assert "https://example.org/a" in first["normalized_text"]


def test_table_outside_references_is_not_read_as_bibliography(tmp_path):
    path = tmp_path / "body_table.docx"
    _docx_with_reference_table(path, [("[1] ", "Looks like a reference."), ("[2] ", "So does this.")], in_body=True)
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    assert result["bibliography_entries"] == []
    assert all(item["link_status"] == "UNRESOLVED_NO_BIBLIOGRAPHY" for item in result["markers"])


def _docx_author_year(path, body, entries):
    from docx import Document

    document = Document()
    document.add_heading("Cơ sở lý thuyết", level=1)
    document.add_paragraph(body)
    document.add_heading("TÀI LIỆU THAM KHẢO", level=1)
    for text in entries:
        document.add_paragraph(text)
    document.save(path)


LONG_AUTHORS = (
    "Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., "
    "Kaiser, L., Polosukhin, I., Brown, T., Mann, B. (2017). Attention is all you need."
)


def test_author_year_entry_with_many_authors_still_gets_its_year_key(tmp_path):
    path = tmp_path / "many_authors.docx"
    _docx_author_year(path, "Mô hình Transformer (Vaswani et al., 2017) được dùng rộng rãi.", [LONG_AUTHORS])
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    assert LONG_AUTHORS.index("(2017)") > 100  # the year lies beyond the old 100-character window
    assert [entry["keys"] for entry in result["bibliography_entries"]] == [["author-year:vaswani:2017"]]
    assert [item["link_status"] for item in result["markers"]] == ["CANDIDATE_LINK"]


@pytest.mark.parametrize("phrase", ["và cộng sự", "và cs.", "và nnk", "cùng cộng sự"])
def test_vietnamese_et_al_phrases_keep_the_first_author_as_key(tmp_path, phrase):
    path = tmp_path / "vn_et_al.docx"
    _docx_author_year(
        path,
        f"Kiến trúc RAG được Lewis {phrase} (2020) đề xuất, xem thêm (Lewis {phrase}, 2020).",
        ["Lewis, P., Perez, E., Piktus, A., Petroni, F., Karpukhin, V. (2020). Retrieval-augmented generation."],
    )
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    keys = [tuple(item["keys"]) for item in result["markers"]]
    assert keys == [("author-year:lewis:2020",)] * 2, keys
    assert all(item["link_status"] == "CANDIDATE_LINK" for item in result["markers"])


def test_group_labels_in_reference_list_are_not_entries(tmp_path):
    path = tmp_path / "labels.docx"
    _docx_author_year(path, "Xem (Hochreiter & Schmidhuber, 1997).", [
        "Tiếng Việt", "…", "Tiếng Anh",
        "Hochreiter, S., & Schmidhuber, J. (1997). Long Short-term Memory. Neural Computation, 9, 1735–1780.",
    ])
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    assert [entry["keys"] for entry in result["bibliography_entries"]] == [["author-year:hochreiter:1997"]]
    assert [item["link_status"] for item in result["markers"]] == ["CANDIDATE_LINK"]



LEWIS_ENTRY = "Lewis, P., Perez, E., Piktus, A. (2020). Retrieval-augmented generation. NeurIPS."


def _markers_for(tmp_path, body):
    path = tmp_path / "pages.docx"
    _docx_author_year(path, body, [LEWIS_ENTRY])
    return extract_citation_candidates(chunk_elements(extract_docx_elements(path)))["markers"]


@pytest.mark.parametrize("shown", [
    "(Lewis, 2020, p. 5)", "(Lewis, 2020, pp. 5-9)", "(Lewis, 2020, tr. 5)", "(Lewis, 2020, trang 5)",
    "(Lewis et al., 2020, p. 12)",
])
def test_page_locator_after_the_year_still_links_to_the_entry(tmp_path, shown):
    markers = _markers_for(tmp_path, f"Mô hình truy xuất {shown} đạt kết quả tốt.")
    assert [m["keys"] for m in markers] == [["author-year:lewis:2020"]]
    assert markers[0]["link_status"] == "CANDIDATE_LINK"


def test_year_alone_in_parentheses_does_not_borrow_the_previous_word_as_author(tmp_path):
    # Word's "suppress author" option leaves only "(2020)"; the word before it is not an author.
    markers = _markers_for(tmp_path, "Mô hình truy xuất (2020) đạt kết quả tốt.")
    assert markers == []


def test_narrative_citation_with_capitalised_author_still_works(tmp_path):
    markers = _markers_for(tmp_path, "Theo Lewis (2020), mô hình truy xuất đạt kết quả tốt.")
    assert [m["keys"] for m in markers] == [["author-year:lewis:2020"]]


def _docx_with_word_citations(path, shown_texts):
    """Mimic Word's Insert Citation: the shown text sits inside an inline content control with a CITATION field."""
    from docx import Document
    from lxml import etree

    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    document = Document()
    document.add_heading("Cơ sở lý thuyết", level=1)
    for shown in shown_texts:
        paragraph = document.add_paragraph("Mô hình truy xuất ")
        paragraph._p.append(etree.fromstring(
            f'<w:sdt xmlns:w="{ns}"><w:sdtPr><w:citation/></w:sdtPr><w:sdtContent>'
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText xml:space="preserve"> CITATION Lew20 </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            f"<w:r><w:t>{shown}</w:t></w:r>"
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:sdtContent></w:sdt>'
        ))
        paragraph.add_run(" đạt kết quả tốt.")
    document.add_heading("TÀI LIỆU THAM KHẢO", level=1)
    document.add_paragraph("[1] Lewis, P., Perez, E., Piktus, A. (2020). Retrieval-augmented generation. NeurIPS.")
    document.save(path)


def test_docx_parser_keeps_text_of_word_inserted_citations(tmp_path):
    path = tmp_path / "word_citation.docx"
    _docx_with_word_citations(path, ["(Lewis, 2020, p. 5)", "[1]"])
    texts = [e["raw_text"] for e in extract_docx_elements(path)]
    assert "Mô hình truy xuất (Lewis, 2020, p. 5) đạt kết quả tốt." in texts
    assert "Mô hình truy xuất [1] đạt kết quả tốt." in texts


def test_word_inserted_citations_are_linked_like_typed_ones(tmp_path):
    path = tmp_path / "word_citation_link.docx"
    _docx_with_word_citations(path, ["(Lewis, 2020, p. 5)", "[1]"])
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    assert sorted(m["keys"][0] for m in result["markers"]) == ["author-year:lewis:2020", "numeric:1"]
    assert all(m["link_status"] == "CANDIDATE_LINK" for m in result["markers"])


TWO_LEWIS = [
    "Lewis, P., Perez, E. (2020). Retrieval-augmented generation. NeurIPS.",
    "Lewis, M., Liu, Y. (2020). BART: denoising sequence-to-sequence pre-training. ACL.",
]


def _link_two_lewis(tmp_path, body, entries=TWO_LEWIS):
    path = tmp_path / "two_lewis.docx"
    _docx_author_year(path, body, entries)
    result = extract_citation_candidates(chunk_elements(extract_docx_elements(path)))
    names = {e["id"]: e["raw_text"][:12] for e in result["bibliography_entries"]}
    return result["markers"], names


@pytest.mark.parametrize("shown,expected", [
    ("(Lewis & Perez, 2020)", "Lewis, P., P"),
    ("(Lewis and Liu, 2020)", "Lewis, M., L"),
    ("(Lewis và Perez, 2020)", "Lewis, P., P"),
])
def test_second_author_separates_entries_with_same_first_author_and_year(tmp_path, shown, expected):
    markers, names = _link_two_lewis(tmp_path, f"Mô hình truy xuất {shown} đạt kết quả tốt.")
    assert markers[0]["link_status"] == "CANDIDATE_LINK"
    assert [names[i] for i in markers[0]["candidate_entry_ids"]] == [expected]


@pytest.mark.parametrize("shown", ["(Lewis, 2020)", "(Lewis et al., 2020)", "(Lewis & Nguyen, 2020)"])
def test_entries_stay_ambiguous_when_the_marker_cannot_tell_them_apart(tmp_path, shown):
    markers, names = _link_two_lewis(tmp_path, f"Mô hình truy xuất {shown} đạt kết quả tốt.")
    assert markers[0]["link_status"] == "UNRESOLVED_AMBIGUOUS"
    assert markers[0]["candidate_entry_ids"] == []
    assert len(markers[0]["ambiguous_entry_ids"]) == 2


def test_identical_entries_are_never_picked_between(tmp_path):
    same = ["Lewis, P., Perez, E. (2020). Paper A. NeurIPS.", "Lewis, P., Perez, E. (2020). Paper B. ACL."]
    markers, _ = _link_two_lewis(tmp_path, "Mô hình truy xuất (Lewis & Perez, 2020) đạt kết quả tốt.", same)
    assert markers[0]["link_status"] == "UNRESOLVED_AMBIGUOUS"
    assert len(markers[0]["ambiguous_entry_ids"]) == 2


def test_links_mark_flagged_chunks_with_and_without_citations(tmp_path):
    from src.kltn_ai.integrations.parsing.citation_markers import link_citations_to_similarity_report

    path = tmp_path / "links.docx"
    _docx_author_year(path, "Mô hình truy xuất (Lewis & Perez, 2020) đạt kết quả tốt.", TWO_LEWIS)
    chunks = chunk_elements(extract_docx_elements(path))
    context = extract_citation_candidates(chunks)
    cited = chunks[0]["chunk_key"]
    report = {
        "matches": [{"report_chunk_id": cited}, {"report_chunk_id": "chk-no-citation"}, {"report_chunk_id": cited}],
        "review_source_groups": [{"report_chunk_ids": ["chk-from-group", cited]}],
    }
    result = link_citations_to_similarity_report(report, context)
    by_id = {item["report_chunk_id"]: item for item in result["chunks"]}
    assert list(by_id) == [cited, "chk-no-citation", "chk-from-group"]  # each flagged chunk once, in order
    assert by_id[cited]["has_citation_marker"] is True
    marker = by_id[cited]["markers"][0]
    assert marker["link_status"] == "CANDIDATE_LINK"
    assert [e["text"][:12] for e in marker["candidate_entries"]] == ["Lewis, P., P"]
    assert by_id["chk-no-citation"]["has_citation_marker"] is False
    assert (result["flagged_report_chunk_count"], result["flagged_chunks_with_citation_marker"]) == (3, 1)
    assert "plagiarism_unknown" in result["policy"]
    assert "similarity" not in json.dumps(result).lower().replace("similarity_", "")  # does not copy scores or labels


def test_links_keep_ambiguous_candidates_visible(tmp_path):
    from src.kltn_ai.integrations.parsing.citation_markers import link_citations_to_similarity_report

    path = tmp_path / "links_amb.docx"
    _docx_author_year(path, "Mô hình truy xuất (Lewis, 2020) đạt kết quả tốt.", TWO_LEWIS)
    chunks = chunk_elements(extract_docx_elements(path))
    context = extract_citation_candidates(chunks)
    result = link_citations_to_similarity_report({"matches": [{"report_chunk_id": chunks[0]["chunk_key"]}]}, context)
    marker = result["chunks"][0]["markers"][0]
    assert marker["link_status"] == "UNRESOLVED_AMBIGUOUS"
    assert marker["candidate_entries"] == [] and len(marker["ambiguous_entries"]) == 2
