"""Kiểm tra parser DOCX đọc đủ chữ mà python-docx bỏ sót: công thức (OMML), số tự đánh của caption,
ô bảng gộp, đoạn rỗng trong ô và hộp văn bản.

Mọi file DOCX được dựng ngay trong test bằng python-docx + XML thô, nên không có file nhị phân
trong repo và không dính dữ liệu thật. Kết quả mong đợi do người viết test viết tay từ cách Word lưu
(ECMA-376 Part 4, mục 7.1) chứ không lấy từ output của parser, nên không phụ thuộc phiên bản parser.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from src.kltn_ai.integrations.parsing.docx_parser import (
    CAPTION_TEXT_RE,
    _cell_text_with_equations,
    _is_unused_alternative,
    _paragraph_text_with_equations,
    extract_docx_elements,
)

M = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
FIXTURE = Path(__file__).parent / "fixtures" / "sample_thesis.docx"


# ---------- Hàm dựng XML ----------

def run(text):
    return f"<m:r><m:t>{text}</m:t></m:r>"


def omath(inner):
    return parse_xml(f"<m:oMath {M} {W}>{inner}</m:oMath>")


def equation_text(inner):
    """Dựng đoạn "(" + công thức + ")" rồi trả về chữ do parser đọc ra, bỏ 2 dấu ngoặc ngoài."""
    doc = Document()
    paragraph = doc.add_paragraph("(")
    paragraph._p.append(omath(inner))
    paragraph.add_run(")")
    text = _paragraph_text_with_equations(paragraph)
    assert text.startswith("(") and text.endswith(")")
    return text[1:-1]


def element(tag, base, properties=""):
    return f"<m:{tag}>{properties}<m:e>{base}</m:e></m:{tag}>"


def save_and_extract(doc, tmp_path):
    path = tmp_path / "test.docx"
    doc.save(path)
    return extract_docx_elements(str(path))


# ---------- Công thức ----------

def test_inline_equation_keeps_sentence_order():
    doc = Document()
    paragraph = doc.add_paragraph("Giá trị nhỏ nhất (")
    paragraph._p.append(omath(f"<m:sSub><m:e>{run('Q')}</m:e><m:sub>{run('1')}</m:sub></m:sSub>"))
    paragraph.add_run("): tứ phân vị dưới.")
    assert paragraph.text == "Giá trị nhỏ nhất (): tứ phân vị dưới."   # python-docx làm mất công thức
    assert _paragraph_text_with_equations(paragraph) == "Giá trị nhỏ nhất (Q_1): tứ phân vị dưới."


def test_equation_only_paragraph_is_kept_as_element(tmp_path):
    doc = Document()
    doc.add_paragraph("Công thức tính:")
    paragraph = doc.add_paragraph()
    paragraph._p.append(omath(
        f"{run('y=')}<m:f><m:num>{run('a+b')}</m:num><m:den>{run('c')}</m:den></m:f>"
    ))
    texts = [e["raw_text"] for e in save_and_extract(doc, tmp_path)]
    assert texts == ["Công thức tính:", "y=(a+b)/c"]


def test_equation_in_table_cell():
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).paragraphs[0]._p.append(omath(
        f"{run('E=m')}<m:sSup><m:e>{run('c')}</m:e><m:sup>{run('2')}</m:sup></m:sSup>"
    ))
    table.cell(0, 1).text = "(1)"
    assert _cell_text_with_equations(table.cell(0, 0)) == "E=mc^2"
    assert _cell_text_with_equations(table.cell(0, 1)) == "(1)"


@pytest.mark.parametrize("mark", ["̂", "̃", "̄", "̅", "̇", "̈", "⃗"])
def test_accent_characters_above_letter(mark):
    # mũ, ngã, gạch ngang (2 dạng ký tự kết hợp), chấm, hai chấm, mũi tên vector
    properties = f'<m:accPr><m:chr m:val="{mark}"/></m:accPr>'
    assert equation_text(element("acc", run("x"), properties)) == "x" + mark


def test_accent_default_is_hat_and_multichar_base():
    assert equation_text(element("acc", run("y"))) == "ŷ"   # Word mặc định là dấu mũ
    assert equation_text(element("acc", run("x+y"))) == "(x+y)̂"


def test_bar_over_and_under():
    assert equation_text(element("bar", run("x"), '<m:barPr><m:pos m:val="top"/></m:barPr>')) == "x̄"
    assert equation_text(element("bar", run("x"), '<m:barPr><m:pos m:val="bot"/></m:barPr>')) == "x̲"
    assert equation_text(element("bar", run("x+y"))) == "overline(x+y)"
    assert equation_text(element("bar", run("x+y"), '<m:barPr><m:pos m:val="bot"/></m:barPr>')) == "underline(x+y)"


def test_structures_sum_radical_delimiter_function_matrix():
    total = (
        f'<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub>{run("i=1")}</m:sub>'
        f"<m:sup>{run('n')}</m:sup><m:e>{run('x')}</m:e></m:nary>"
    )
    assert equation_text(total) == "∑_(i=1)^n x"
    assert equation_text(f'<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e>{run("x")}</m:e></m:rad>') == "√x"
    assert equation_text(f"<m:rad><m:deg>{run('3')}</m:deg><m:e>{run('x')}</m:e></m:rad>") == "3√x"
    assert equation_text(element("d", run("x"), '<m:dPr><m:begChr m:val="|"/><m:endChr m:val="|"/></m:dPr>')) == "|x|"
    assert equation_text(element("d", run("x"))) == "(x)"
    assert equation_text(f"<m:func><m:fName>{run('sin')}</m:fName><m:e>{run('x')}</m:e></m:func>") == "sin x"
    matrix = (
        f"<m:m><m:mr><m:e>{run('a')}</m:e><m:e>{run('b')}</m:e></m:mr>"
        f"<m:mr><m:e>{run('c')}</m:e><m:e>{run('d')}</m:e></m:mr></m:m>"
    )
    assert equation_text(matrix) == "[a b; c d]"
    assert equation_text(f"<m:eqArr><m:e>{run('x=1')}</m:e><m:e>{run('y=2')}</m:e></m:eqArr>") == "x=1; y=2"
    assert equation_text(f"<m:limLow><m:e>{run('lim')}</m:e><m:lim>{run('n→∞')}</m:lim></m:limLow>") == "lim_(n→∞)"
    assert equation_text(
        f"<m:sSubSup><m:e>{run('x')}</m:e><m:sub>{run('i')}</m:sub><m:sup>{run('2')}</m:sup></m:sSubSup>"
    ) == "x_i^2"


def test_group_character_border_box_phantom_and_binomial():
    assert equation_text(element("groupChr", run("x"))) == "x⏟"
    assert equation_text(element("groupChr", run("x+y"))) == "⏟(x+y)"
    assert equation_text(element("borderBox", run("x+y"))) == "[x+y]"
    assert equation_text(element("phant", run("x"), '<m:phantPr><m:show m:val="0"/></m:phantPr>')) == ""
    assert equation_text(element("phant", run("x"))) == "x"
    binomial = f'<m:f><m:fPr><m:type m:val="noBar"/></m:fPr><m:num>{run("n")}</m:num><m:den>{run("k")}</m:den></m:f>'
    assert equation_text(binomial) == "binom(n, k)"


def test_hyperlink_inside_equation_keeps_text():
    # Word cho phép hyperlink nằm trong công thức (MS-OI29500, oMath mục c)
    assert equation_text("<w:hyperlink><w:r><w:t>abc</w:t></w:r></w:hyperlink>") == "abc"


# ---------- Caption ----------

def test_caption_keeps_auto_number_field(tmp_path):
    doc = Document()
    paragraph = doc.add_paragraph("Bảng ", style="Caption")
    paragraph._p.append(parse_xml(
        f'<w:fldSimple {W} w:instr=" SEQ Bảng \\* ARABIC "><w:r><w:t>1</w:t></w:r></w:fldSimple>'
    ))
    paragraph.add_run(": Mô tả dữ liệu")
    assert paragraph.text == "Bảng : Mô tả dữ liệu"   # python-docx làm mất số
    elements = save_and_extract(doc, tmp_path)
    assert [(e["type"], e["raw_text"]) for e in elements] == [("caption", "Bảng 1: Mô tả dữ liệu")]


@pytest.mark.parametrize("text", ["Hình ảnh 14: x", "Hình 3: x", "Bảng 1: x", "Biểu đồ 2: x", "Table 2: x"])
def test_caption_pattern_matches(text):
    assert CAPTION_TEXT_RE.match(text)


@pytest.mark.parametrize("text", ["Hình ảnh: x", "Hình ảnh đẹp 2", "Ảnh 1: x"])
def test_caption_pattern_does_not_match(text):
    assert not CAPTION_TEXT_RE.match(text)


# ---------- Bảng ----------

def test_merged_cells_are_not_repeated(tmp_path):
    doc = Document()
    table = doc.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(1, 0))   # gộp dọc
    table.cell(0, 1).merge(table.cell(0, 2))   # gộp ngang
    table.cell(0, 0).paragraphs[0].text = "A"
    table.cell(0, 1).paragraphs[0].text = "B"
    table.cell(1, 1).text = "C"
    table.cell(1, 2).text = "D"
    (table_element,) = [e for e in save_and_extract(doc, tmp_path) if e["type"] == "table"]
    # Ô đã gặp ghi chuỗi rỗng, số cột mỗi hàng giữ nguyên
    assert table_element["raw_rows"] == [["A", "B", ""], ["", "C", "D"]]


def test_empty_paragraphs_in_cell_are_dropped():
    doc = Document()
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].text = "x"
    cell.add_paragraph("")   # vd đoạn chỉ chứa ảnh
    cell.add_paragraph("y")
    assert cell.text == "x\n\ny"
    assert _cell_text_with_equations(cell) == "x\ny"


# ---------- Hộp văn bản ----------

def paragraphs_xml(*texts):
    return "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in texts)


def textbox_run(choice=None, fallback=None, plain=None):
    """Run neo hộp văn bản. choice/fallback là nội dung w:p của 2 bản Word lưu; plain là hộp VML không có AlternateContent."""
    if plain is not None:
        inner = f"<w:pict><w:txbxContent>{plain}</w:txbxContent></w:pict>"
    else:
        parts = ""
        if choice is not None:
            parts += f'<mc:Choice Requires="wps"><w:txbxContent>{choice}</w:txbxContent></mc:Choice>'
        if fallback is not None:
            parts += f"<mc:Fallback><w:pict><w:txbxContent>{fallback}</w:txbxContent></w:pict></mc:Fallback>"
        inner = f"<mc:AlternateContent>{parts}</mc:AlternateContent>"
    return parse_xml(f"<w:r {W} {MC}>{inner}</w:r>")


def anchored(doc, text, run_xml):
    paragraph = doc.add_paragraph(text)
    paragraph._p.append(run_xml)
    return paragraph


def test_textbox_choice_and_fallback_read_once(tmp_path):
    doc = Document()
    box = paragraphs_xml("Hộp dòng 1", "Hộp dòng 2")
    anchored(doc, "Đoạn neo", textbox_run(choice=box, fallback=box))
    doc.add_paragraph("Đoạn sau")
    elements = save_and_extract(doc, tmp_path)
    assert [(e["type"], e["raw_text"]) for e in elements] == [
        ("paragraph", "Đoạn neo"),
        ("textbox", "Hộp dòng 1\nHộp dòng 2"),   # gom các đoạn trong hộp, đặt ngay sau đoạn neo
        ("paragraph", "Đoạn sau"),
    ]


def test_textbox_fallback_only_and_plain_vml(tmp_path):
    doc = Document()
    anchored(doc, "A", textbox_run(fallback=paragraphs_xml("Chỉ có bản dự phòng")))
    anchored(doc, "B", textbox_run(plain=paragraphs_xml("Hộp VML thường")))
    texts = [e["raw_text"] for e in save_and_extract(doc, tmp_path) if e["type"] == "textbox"]
    assert texts == ["Chỉ có bản dự phòng", "Hộp VML thường"]


def test_textbox_in_empty_paragraph_with_section_and_two_boxes(tmp_path):
    doc = Document()
    doc.add_heading("Chương 1", level=1)
    paragraph = doc.add_paragraph()   # đoạn neo không có chữ
    paragraph._p.append(textbox_run(choice=paragraphs_xml("Hộp 1")))
    paragraph._p.append(textbox_run(plain=paragraphs_xml("Hộp 2")))
    boxes = [e for e in save_and_extract(doc, tmp_path) if e["type"] == "textbox"]
    assert len(boxes) == 1   # mọi hộp của một đoạn gom thành một element để khóa element không trùng
    assert boxes[0]["raw_text"] == "Hộp 1\nHộp 2"
    assert boxes[0]["section_path"] == ["Chương 1"]


def test_only_first_choice_is_read():
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph._p.append(parse_xml(
        f'<w:r {W} {MC}><mc:AlternateContent>'
        f"<mc:Choice Requires=\"a\"><w:txbxContent>{paragraphs_xml('một')}</w:txbxContent></mc:Choice>"
        f"<mc:Choice Requires=\"b\"><w:txbxContent>{paragraphs_xml('hai')}</w:txbxContent></mc:Choice>"
        f"</mc:AlternateContent></w:r>"
    ))
    boxes = list(paragraph._p.iter(qn("w:txbxContent")))
    assert [_is_unused_alternative(b) for b in boxes] == [False, True]


# ---------- Bất biến: không mất chữ ----------

def xml_texts(root):
    """Mọi chữ trong thân tài liệu (w:t và m:t), bỏ qua bản Fallback trùng lặp của hộp văn bản."""
    tags = (qn("w:t"), "{http://schemas.openxmlformats.org/officeDocument/2006/math}t")
    for node in root.iter(*tags):
        if not _is_unused_alternative(node) and node.text and node.text.strip():
            yield node.text.strip()


def assert_no_text_lost(path):
    document = Document(str(path))
    combined = "\n".join(e["raw_text"] for e in extract_docx_elements(str(path)))
    missing = [t for t in xml_texts(document.element.body) if t not in combined]
    assert not missing, f"chữ có trong file nhưng không có trong element: {missing[:5]}"


def test_no_text_lost_on_mixed_document(tmp_path):
    doc = Document()
    doc.add_heading("Chương 1", level=1)
    paragraph = doc.add_paragraph("Trung bình ")
    paragraph._p.append(omath(element("acc", run("x"), '<m:accPr><m:chr m:val="̅"/></m:accPr>')))
    paragraph.add_run(" của mẫu.")
    caption = doc.add_paragraph("Bảng ", style="Caption")
    caption._p.append(parse_xml(f'<w:fldSimple {W} w:instr=" SEQ Bảng "><w:r><w:t>7</w:t></w:r></w:fldSimple>'))
    caption.add_run(": Mô tả")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(1, 0))
    table.cell(0, 0).paragraphs[0].text = "Tên đặc trưng"
    table.cell(0, 1).text = "Nhận xét 1"
    table.cell(1, 1).text = "Nhận xét 2"
    box = paragraphs_xml("Chữ trong hộp")
    anchored(doc, "Đoạn neo", textbox_run(choice=box, fallback=box))
    path = tmp_path / "mixed.docx"
    doc.save(path)
    assert_no_text_lost(path)


def test_plain_text_matches_python_docx_on_sample_thesis():
    """Đoạn và ô không có công thức/trường/đoạn rỗng phải cho chữ y hệt python-docx (không làm đổi gì ngoài chỗ cần sửa)."""
    document = Document(str(FIXTURE))
    for paragraph in document.paragraphs:
        assert _paragraph_text_with_equations(paragraph) == paragraph.text
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                expected = "\n".join(line for line in cell.text.split("\n") if line.strip())
                assert _cell_text_with_equations(cell) == expected


def test_no_text_lost_on_sample_thesis():
    assert_no_text_lost(FIXTURE)


def test_textbox_inside_table_cell_becomes_element_after_table(tmp_path):
    doc = Document()
    doc.add_heading("Chương 1", level=1)
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).paragraphs[0].text = "Ô 1"
    table.cell(0, 1).paragraphs[0].text = "Ô 2"
    table.cell(0, 1).paragraphs[0]._p.append(textbox_run(choice=paragraphs_xml("Chữ trong hộp"), fallback=paragraphs_xml("Chữ trong hộp")))
    doc.add_paragraph("Đoạn sau")
    elements = save_and_extract(doc, tmp_path)
    assert [(e["type"], e["raw_text"]) for e in elements[1:]] == [
        ("table", "Ô 1\tÔ 2"),                # chữ của bảng không bị đổi
        ("textbox", "Chữ trong hộp"),         # hộp trong ô: element riêng ngay sau bảng
        ("paragraph", "Đoạn sau"),
    ]
    assert elements[2]["section_path"] == ["Chương 1"]


def test_textbox_in_merged_cell_read_once(tmp_path):
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.paragraphs[0].text = "Ô gộp"
    merged.paragraphs[0]._p.append(textbox_run(plain=paragraphs_xml("Hộp một lần")))
    boxes = [e["raw_text"] for e in save_and_extract(doc, tmp_path) if e["type"] == "textbox"]
    assert boxes == ["Hộp một lần"]
