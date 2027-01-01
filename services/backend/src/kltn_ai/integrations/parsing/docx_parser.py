"""
Trích xuất cấu trúc từ file DOCX: tách thành danh sách các elements (heading/paragraph/caption/table),
mỗi elements kèm section_path (chương/mục chứa nó).

Đầu ra dùng chung schema với pdf_parser.py để chunking.py xử lý thống nhất.

Khác với PDF (phải suy luận cấu trúc từ tín hiệu hình ảnh như size/bold/toạ độ),
DOCX lưu sẵn cấu trúc ngữ nghĩa dưới dạng "style" (Heading 1, TOC 1, Caption...)
gắn trực tiếp vào từng đoạn văn, phần lớn logic ở đây là ĐỌC RA đúng style đã
có sẵn, không phải đoán như PDF.
Tuy vậy, DOCX có phát sinh vấn đề riêng: nội dung có thể nằm trong
Content Control (SDT, như ô điền sẵn "Click để nhập tên"),
cần duyệt đệ quy để không bị mất dữ liệu;
và DOCX không lưu số trang thật (dùng para_index thay page).
"""

from docx import Document   #dùng để mở file docx
from docx.table import Table    # dùng để kiểm tra có phải bảng không
from docx.text.paragraph import Paragraph   # dùng để kiểm tra đây có phải đoạn văn không (phân biệt với bảng)
from docx.oxml.ns import qn # dùng cho Content Control (SDT)
import re

from .text_normalization import (
    build_generation_key,
    build_parser_spec,
    normalize_with_mapping,
    resolve_document_version_id,
    sha256_text,
    stable_block_id,
    stable_element_key,
)

# Style Word gán khi chọn "Heading 1/2/3..." trên giao diện
# đọc thẳng để biết đây là heading, không cần đoán qua size/bold như PDF
HEADING_STYLE_RE = re.compile(r"^Heading\s+(\d+)$", re.IGNORECASE)

# Style Word tự gán cho từng dòng trong Mục lục khi dùng tính năng "Insert Table of Contents"
# (vd "TOC 1", "TOC Heading") - dùng để lọc bỏ TOC
TOC_STYLE_RE = re.compile(r"^TOC", re.IGNORECASE)

# Dò theo nội dung chữ (không phải style) - dùng làm lớp kiểm tra dự phòng,
# vì caption đôi khi bị gán sai style (như bị gán nhầm "Heading 4") trong thực tế,
# không thể chỉ tin tưởng vào style
CAPTION_TEXT_RE = re.compile(r"^(Hình ảnh|Hình|Bảng|Biểu đồ|Sơ đồ|Figure|Table|Chart)\s+\d", re.IGNORECASE)

# Style Word gán khi dùng tính năng "Insert Caption" cho ảnh/bảng
CAPTION_STYLE_RE = re.compile(r"^Caption$", re.IGNORECASE)

# Namespace của công thức Word (OMML - Office Math Markup Language).
# Công thức chèn bằng Insert > Equation là các thẻ <m:oMath> nằm cạnh các run chữ,
# python-docx (block.text / cell.text) bỏ qua hoàn toàn chúng nên cần tự đọc
OMML_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"

# Namespace của lớp tương thích (mc:AlternateContent). Word lưu hộp văn bản thành 2 bản cùng nội dung:
# mc:Choice (bản hiện đại) và mc:Fallback (bản cũ cho Word đời cũ); chỉ được đọc 1 bản để không lặp chữ
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"

# Tiêu đề các section chỉ mang tính điều hướng (Mục lục, Danh mục bảng biểu/hình vẽ)
NAV_SECTION_HEADING_RE = re.compile(
    r"^(MỤC LỤC|DANH MỤC\s+(BẢNG BIỂU|HÌNH VẼ|HÌNH ẢNH|BẢNG|HÌNH)|"
    r"TABLE OF CONTENTS|LIST OF (TABLES|FIGURES))\s*$",
    re.IGNORECASE
)


def iter_block_items(doc):
    """
    Duyệt qua mọi block-level item (paragraph/table) trong body của file docx,
    theo đúng thứ tự xuất hiện trong tài liệu.

    Content Control là 1 loại "ô điền sẵn có định dạng" của Word
    (hay dùng cho ô "Click để nhập tên" trên trang bìa theo template chuẩn của trường).
    API thông thường của python-docx (doc.paragraphs, doc.tables) bỏ qua hoàn toàn nội dung
    nằm trong Content Control - gây mất dữ liệu thật.
    Hàm này khắc phục bằng cách tự duyệt đệ quy xuống tận nội dung bên trong Content Control.
    """
    # hàm con, định nghĩa bên trong hàm cha - chỉ để dùng nội bộ
    def walk(parent_elm):
        for child in parent_elm.iterchildren(): # duyệt qua từng con trực tiếp của parent_elm
            # lấy "tên thẻ" đầy đủ (kèm namespace, dạng "{...}p"): nếu
                # 1. tên thẻ kết thúc bằng "}p" -> đây là <w:p> (đoạn văn)
                # 2. tên thẻ kết thúc bằng "}tbl" -> đây là <w:tbl> (bảng)
                # 3. tên thẻ kết thúc bằng "}sdt" -> đây là Content Control
            tag = child.tag
            if tag.endswith('}p'):
                yield Paragraph(child, doc)
            elif tag.endswith('}tbl'):
                yield Table(child, doc)
            elif tag.endswith('}sdt'):
                sdt_content = child.find(qn('w:sdtContent'))    # tìm thẻ con <w:sdtContent> bên trong sdt
                if sdt_content is not None:
                    yield from walk(sdt_content)    # đệ quy: gọi lại walk() cho nội dung bên trong sdt
    yield from walk(doc.element.body)   # bắt đầu duyệt từ gốc (body) của toàn bộ tài liệu


def _normalize_text(t):
    """
    Chuẩn hóa 1 chuỗi text:
        thay tab/xuống dòng bằng khoảng trắng thường
        gộp khoảng trắng thừa,
        xóa khoảng trắng đầu/cuối.
    """
    return normalize_with_mapping(t).text


def _omml_tag(node):
    """
    Trả về tên thẻ công thức đã bỏ namespace (vd "f", "sSub", "t"),
    hoặc chuỗi rỗng nếu node không thuộc namespace công thức (vd <w:rPr>, comment).
    """
    tag = node.tag
    if not isinstance(tag, str) or not tag.startswith("{" + OMML_NS + "}"):
        return ""
    return tag.rsplit("}", 1)[1]


def _omml_child(node, name):
    """Lấy thẻ con đầu tiên có tên công thức là name (vd "num", "den", "e"), không có thì trả None."""
    for child in node.iterchildren():
        if _omml_tag(child) == name:
            return child
    return None


def _omml_part(node, name):
    """Chữ tuyến tính của thẻ con name (vd tử số, mẫu số); rỗng nếu thẻ con không tồn tại."""
    child = _omml_child(node, name)
    return _omml_to_text(child) if child is not None else ""


def _omml_wrap(text):
    """Bọc ngoặc quanh biểu thức nhiều ký tự, để phân số/chỉ số đọc không nhập nhằng: x_(i+1), (a+b)/c."""
    return text if re.fullmatch(r"[\w.]+", text) else f"({text})"


def _omml_prop(node, props, name, default):
    """Đọc giá trị thuộc tính của công thức, vd <m:naryPr><m:chr m:val="∑"/> -> "∑"; không có thì trả default."""
    properties = _omml_child(node, props)
    prop = _omml_child(properties, name) if properties is not None else None
    return prop.get("{" + OMML_NS + "}val", default) if prop is not None else default


def _omml_to_text(node):
    """
    Chuyển 1 thẻ công thức (OMML) thành chữ tuyến tính một dòng, để công thức vào được văn bản.
    Ví dụ: phân số -> (tử)/(mẫu), chỉ số dưới -> x_i, mũ -> x^2, dấu tổng -> ∑_(i=1)^n ...
    Thẻ lạ không biết xử lý thì nối chữ của các thẻ con theo thứ tự, nên không làm mất chữ.
    Chỉ đọc chữ (m:t), không giữ định dạng.
    """
    if node.tag in (qn("w:hyperlink"), qn("w:smartTag")):
        # Word cho phép hyperlink/smartTag nằm bên trong công thức (MS-OI29500, oMath mục c)
        return "".join(t.text or "" for t in node.iter(qn("w:t")))
    tag = _omml_tag(node)
    if not tag or tag.endswith("Pr"):   # thẻ ngoài namespace công thức, hoặc thẻ thuộc tính (rPr, fPr...)
        return ""
    if tag == "t":
        return node.text or ""
    if tag == "f":
        numerator, denominator = _omml_part(node, "num"), _omml_part(node, "den")
        if _omml_prop(node, "fPr", "type", "bar") == "noBar":   # phân số không vạch = hệ số nhị thức
            return f"binom({numerator}, {denominator})"
        return f"{_omml_wrap(numerator)}/{_omml_wrap(denominator)}"
    if tag == "sSub":
        return _omml_part(node, "e") + "_" + _omml_wrap(_omml_part(node, "sub"))
    if tag == "sSup":
        return _omml_part(node, "e") + "^" + _omml_wrap(_omml_part(node, "sup"))
    if tag == "sSubSup":
        return (_omml_part(node, "e") + "_" + _omml_wrap(_omml_part(node, "sub"))
                + "^" + _omml_wrap(_omml_part(node, "sup")))
    if tag == "sPre":
        return ("_" + _omml_wrap(_omml_part(node, "sub")) + "^" + _omml_wrap(_omml_part(node, "sup"))
                + _omml_part(node, "e"))
    if tag == "rad":
        degree = _omml_part(node, "deg")
        root = "√" + _omml_wrap(_omml_part(node, "e"))
        return f"{_omml_wrap(degree)}{root}" if degree else root
    if tag == "nary":
        text = _omml_prop(node, "naryPr", "chr", "∫")
        sub, sup = _omml_part(node, "sub"), _omml_part(node, "sup")
        if sub:
            text += "_" + _omml_wrap(sub)
        if sup:
            text += "^" + _omml_wrap(sup)
        return text + " " + _omml_part(node, "e")
    if tag == "d":
        begin = _omml_prop(node, "dPr", "begChr", "(")
        end = _omml_prop(node, "dPr", "endChr", ")")
        separator = _omml_prop(node, "dPr", "sepChr", "|")
        items = [_omml_to_text(child) for child in node.iterchildren() if _omml_tag(child) == "e"]
        return begin + separator.join(items) + end
    if tag == "func":
        name, argument = _omml_part(node, "fName"), _omml_part(node, "e")
        return name + argument if argument.startswith("(") else f"{name} {argument}"
    if tag in ("limLow", "limUpp"):
        return _omml_part(node, "e") + ("_" if tag == "limLow" else "^") + _omml_wrap(_omml_part(node, "lim"))
    if tag == "eqArr":
        return "; ".join(_omml_to_text(child) for child in node.iterchildren() if _omml_tag(child) == "e")
    if tag == "m":
        rows = []
        for row in node.iterchildren():
            if _omml_tag(row) == "mr":
                rows.append(" ".join(_omml_to_text(cell) for cell in row.iterchildren() if _omml_tag(cell) == "e"))
        return "[" + "; ".join(rows) + "]"
    if tag == "bar":   # gạch ngang trên/dưới biểu thức, vd x̄ (trung bình mẫu)
        base = _omml_part(node, "e")
        top = _omml_prop(node, "barPr", "pos", "top") != "bot"
        if len(base) == 1:   # 1 ký tự: dùng ký tự gạch kết hợp (U+0304 trên, U+0332 dưới) -> x̄
            return base + ("\u0304" if top else "\u0332")
        return f"{'overline' if top else 'underline'}({base})"
    if tag == "acc":   # dấu trên đầu (mũ, ngã, chấm, mũi tên vector...), vd x̂
        base = _omml_part(node, "e")
        mark = _omml_prop(node, "accPr", "chr", "\u0302")   # mặc định của Word là dấu mũ
        return base + mark if len(base) == 1 else f"({base}){mark}"
    if tag == "groupChr":   # ký tự bao cả cụm (ngoặc nhọn trên/dưới biểu thức)
        base = _omml_part(node, "e")
        mark = _omml_prop(node, "groupChrPr", "chr", "\u23df")   # mặc định của Word là ngoặc nhọn dưới
        return base + mark if len(base) == 1 else f"{mark}({base})"
    if tag == "borderBox":   # biểu thức trong khung viền
        return "[" + _omml_part(node, "e") + "]"
    if tag == "phant":   # biểu thức "ma": nếu thuộc tính show tắt thì không hiển thị nên bỏ qua
        if _omml_prop(node, "phantPr", "show", "1") in ("0", "false", "off"):
            return ""
        return _omml_part(node, "e")
    if tag == "oMathPara":   # khối công thức riêng 1 dòng, có thể gồm nhiều <m:oMath>
        return " ".join(_omml_to_text(child) for child in node.iterchildren() if _omml_tag(child) == "oMath")
    # Các thẻ còn lại (oMath, r, e, num, den, acc, bar, box...) chỉ chứa nội dung bên trong
    return "".join(_omml_to_text(child) for child in node.iterchildren())


def _paragraph_text_with_equations(paragraph):
    """
    Lấy toàn bộ chữ của 1 đoạn văn, gồm cả chữ thường lẫn công thức, theo đúng thứ tự xuất hiện.

    python-docx (paragraph.text) chỉ đọc các run chữ và hyperlink, bỏ qua công thức
    nên câu bị đứt, và đoạn chỉ chứa công thức bị coi là rỗng rồi bị bỏ.
    Hàm này đọc run/hyperlink y như python-docx (nên đoạn không có công thức cho chữ y hệt),
    và chèn chữ tuyến tính của công thức vào đúng chỗ, cách chữ kề bên 1 khoảng trắng.
    Ngoài ra đọc thêm <w:fldSimple> (số thứ tự tự đánh của caption) mà python-docx bỏ qua.
    """
    text = ""
    after_equation = False
    for child in paragraph._p.iterchildren():
        if child.tag in (qn("w:r"), qn("w:hyperlink"), qn("w:fldSimple"), qn("w:sdt")):
            if child.tag == qn("w:sdt"):
                # Content control nằm giữa đoạn văn, vd trích dẫn chèn bằng Insert Citation của Word
                # (chữ "[2]" hay "(Lewis, 2020)" nằm trong <w:sdtContent>): python-docx bỏ qua nên chunk mất dấu trích dẫn.
                content = child.find(qn("w:sdtContent"))
                piece = "" if content is None else "".join(
                    run.text if run.tag == qn("w:r") else
                    "".join(r.text for r in run.iterchildren(qn("w:r")))
                    for run in content.iterchildren()
                    if run.tag in (qn("w:r"), qn("w:hyperlink"), qn("w:fldSimple"))
                )
            elif child.tag == qn("w:fldSimple"):
                # Trường tự động của Word (số thứ tự caption "SEQ Bảng", số trang...):
                # chữ kết quả nằm trong các <w:r> con, python-docx bỏ qua nên caption mất số "Bảng 1" -> "Bảng "
                piece = "".join(run.text for run in child.iterchildren(qn("w:r")))
            else:
                piece = child.text
            if not piece:
                continue
            if after_equation and not piece[0].isspace() and piece[0] not in ".,;:)]}":
                text += " "
            text += piece
            after_equation = False
        elif _omml_tag(child) in ("oMath", "oMathPara"):
            equation = _omml_to_text(child).strip()
            if not equation:
                continue
            if text and not text[-1].isspace() and text[-1] not in "([{":
                text += " "
            text += equation
            after_equation = True
    return text


def _is_unused_alternative(node):
    """
    True nếu node nằm trong nhánh thay thế KHÔNG được đọc của một mc:AlternateContent.
    Quy tắc: chỉ đọc mc:Choice đầu tiên; mc:Fallback chỉ đọc khi thẻ bao ngoài không có mc:Choice nào.
    """
    for ancestor in node.iterancestors():
        parent = ancestor.getparent()
        if parent is None or parent.tag != "{%s}AlternateContent" % MC_NS:
            continue
        choices = [c for c in parent.iterchildren() if c.tag == "{%s}Choice" % MC_NS]
        if ancestor.tag == "{%s}Fallback" % MC_NS and choices:
            return True
        if ancestor.tag == "{%s}Choice" % MC_NS and ancestor is not choices[0]:
            return True
    return False


def _textbox_text(box):
    """Chữ trong 1 hộp văn bản (w:txbxContent): các đoạn cách nhau bằng xuống dòng; bảng trong hộp thì ô cách nhau bằng Tab."""
    lines = []
    for child in box.iterchildren():
        if child.tag == qn("w:p"):
            text = _paragraph_text_with_equations(Paragraph(child, None))
            if text.strip():
                lines.append(text)
        elif child.tag == qn("w:tbl"):
            seen_cells = set()
            for row in Table(child, None).rows:
                cells = []
                for cell in row.cells:
                    if cell._tc in seen_cells:
                        cells.append("")
                    else:
                        seen_cells.add(cell._tc)
                        cells.append(_cell_text_with_equations(cell))
                if any(cell.strip() for cell in cells):
                    lines.append("\t".join(cells))
    return "\n".join(lines)


def _paragraph_textboxes_text(paragraph):
    """
    Gom chữ của mọi hộp văn bản neo trong đoạn văn này thành 1 chuỗi (các hộp cách nhau bằng xuống dòng).
    python-docx không đọc hộp văn bản vì nó nằm lồng bên trong run, không phải khối cấp cao của tài liệu.
    Bỏ qua bản Fallback trùng lặp của Word (xem _is_unused_alternative).
    """
    texts = []
    for box in paragraph._p.iter(qn("w:txbxContent")):
        if _is_unused_alternative(box):
            continue
        text = _textbox_text(box)
        if text.strip():
            texts.append(text)
    return "\n".join(texts)


def _cell_textboxes_text(cell):
    """Chữ trong các hộp văn bản neo ở đoạn văn của 1 ô bảng (python-docx không đọc, xem _paragraph_textboxes_text)."""
    texts = (_paragraph_textboxes_text(paragraph) for paragraph in cell.paragraphs)
    return "\n".join(text for text in texts if text.strip())


def _cell_text_with_equations(cell):
    """
    Chữ của 1 ô bảng: các đoạn trong ô nối bằng xuống dòng như cell.text của python-docx, nhưng đọc cả công thức.
    Bỏ qua đoạn không có chữ (vd đoạn chỉ chứa ảnh) để không sinh dòng trống thừa.
    """
    texts = (_paragraph_text_with_equations(paragraph) for paragraph in cell.paragraphs)
    return "\n".join(text for text in texts if text.strip())


def _build_docx_element(
    *,
    element_type,
    raw_text,
    section_path,
    order,
    block_index,
    document_version_id,
    parser_spec,
    generation_key,
    paragraph_index=None,
    table_index=None,
    level=None,
    preserve_newlines=False,
    extra=None,
):
    normalized = normalize_with_mapping(
        raw_text,
        preserve_newlines=preserve_newlines,
    )
    raw_digest = sha256_text(raw_text)
    source_coordinate = {
        "block_index": block_index,
        "paragraph_index": paragraph_index,
        "table_index": table_index,
    }
    block_id = stable_block_id(
        document_version_id=document_version_id,
        source_kind="docx",
        source_coordinate=source_coordinate,
        raw_text_sha256=raw_digest,
    )
    locator = {
        "locator_version": 1,
        "source_kind": "docx",
        "coordinate_system": {
            "text": "unicode_code_point",
            "bbox": None,
        },
        "offset_convention": "half_open",
        "page_index": None,
        "page_number": None,
        "page_label": None,
        "bbox": None,
        "section_path": list(section_path),
        "block_id": block_id,
        "block_index": block_index,
        "paragraph_index": paragraph_index,
        "table_index": table_index,
        "raw_char_start": 0,
        "raw_char_end": len(raw_text),
    }
    element_key = stable_element_key(
        document_version_id=document_version_id,
        element_type=element_type,
        raw_text_sha256=raw_digest,
        locator=locator,
        level=level,
    )
    element = {
        "schema_version": 2,
        "document_version_id": document_version_id,
        "element_key": element_key,
        "element_id": element_key,
        "order": order,
        "type": element_type,
        "element_type": element_type.upper(),
        "raw_text": raw_text,
        "normalized_text": normalized.text,
        "text": normalized.text,
        "raw_text_sha256": raw_digest,
        "normalized_text_sha256": sha256_text(normalized.text),
        "section_path": list(section_path),
        "structure_path": list(section_path),
        "locator": locator,
        "normalization_map": normalized.normalization_map,
        "parser_spec": dict(parser_spec),
        "generation_key": generation_key,
        # The legacy field represented the mixed block order, not only
        # paragraphs.  Preserve that behavior until downstream migration.
        "para_index": block_index,
    }
    if level is not None:
        element["level"] = level
    if extra:
        element.update(extra)
    return element


def extract_docx_elements(file_path, document_version_id=None):
    """
    Đọc file DOCX, trả về danh sách elements (heading/paragraph/caption/table),
    mỗi phần tử kèm section_path (chương/mục chứa nó).
    Thứ tự kiểm tra khi phân loại 1 đoạn văn: Kiểm tra caption trước heading.
    Nếu nội dung khớp pattern caption (như "Hình 1.1...", hoặc style "Caption") thì luôn coi là caption,
    bất kể style Word gán cho nó có trùng "Heading N" hay không.
    Vì trên thực tế, caption đôi khi bị gán nhầm style "Heading N"
    (không tự dùng tính năng Insert Caption của Word), nên không thể chỉ tin tưởng style.
    """
    resolved_document_version_id = resolve_document_version_id(
        file_path,
        document_version_id,
    )
    parser_spec = build_parser_spec(
        name="python-docx-structure-parser",
        version="2.1.0",
        config={
            "schema_version": 2,
            "equations": "omml-linearized",
            "textboxes": "choice-else-fallback",
            "recursive_content_controls": True,
            "filter_toc": True,
            "filter_navigation_sections": True,
            "normalization": "unicode-nfkc-zero-width-whitespace",
            "table_row_delimiter": "\\n",
            "table_cell_delimiter": "\\t",
        },
    )
    generation_key = build_generation_key(
        document_version_id=resolved_document_version_id,
        parser_spec=parser_spec,
    )

    doc = Document(file_path)
    elements = []
    section_path = []
    skip_nav_section = False
    skip_level = None
    paragraph_index = -1
    table_index = -1

    def add_textbox_element(box_text, block_index, paragraph_index, table_index=None):
        """Thêm 1 element loại "textbox" (gom mọi hộp văn bản neo ở đoạn này), đặt ngay sau đoạn neo của nó."""
        if not box_text or skip_nav_section:
            return
        elements.append(_build_docx_element(
            element_type="textbox",
            raw_text=box_text,
            section_path=[s[1] for s in section_path],
            order=len(elements),
            block_index=block_index,
            paragraph_index=paragraph_index,
            table_index=table_index,
            document_version_id=resolved_document_version_id,
            parser_spec=parser_spec,
            generation_key=generation_key,
            preserve_newlines=True,
        ))

    # Chạy vòng lặp để lấy các block Paragraph, Table trong file
    for block_index, block in enumerate(iter_block_items(doc)):
        # Xử lý trường hợp block Paragraph
        if isinstance(block, Paragraph):
            paragraph_index += 1
            # Chữ của đoạn (đã gồm công thức) trước khi chuẩn hóa. Đoạn không có
            # công thức cho kết quả y hệt block.text của python-docx.
            raw_text = _paragraph_text_with_equations(block)
            text = _normalize_text(raw_text)
            box_text = _paragraph_textboxes_text(block)   # chữ trong hộp văn bản neo ở đoạn này (nếu có)
            if not text:
                add_textbox_element(box_text, block_index, paragraph_index)
                continue

            # Lấy style của block
            style_name = block.style.name if block.style else ""

            # Lọc TOC
            if TOC_STYLE_RE.match(style_name):
                continue

            # Xét caption và heading
            is_caption = bool(CAPTION_TEXT_RE.match(text)) or bool(CAPTION_STYLE_RE.match(style_name))
            heading_match = None if is_caption else HEADING_STYLE_RE.match(style_name)

            # Xử lý heading, bỏ qua nội dung của nav_section
            # Xây section_path, thêm nội dung vào elements
            if heading_match:
                level = int(heading_match.group(1))
                if skip_nav_section and level <= skip_level:
                    skip_nav_section = False

                section_path = [s for s in section_path if s[0] < level]
                section_path.append((level, text))
                elements.append(_build_docx_element(
                    element_type="heading",
                    raw_text=raw_text,
                    section_path=[s[1] for s in section_path[:-1]],
                    order=len(elements),
                    block_index=block_index,
                    paragraph_index=paragraph_index,
                    document_version_id=resolved_document_version_id,
                    parser_spec=parser_spec,
                    generation_key=generation_key,
                    level=level,
                ))

                if NAV_SECTION_HEADING_RE.match(text):
                    skip_nav_section = True
                    skip_level = level
                add_textbox_element(box_text, block_index, paragraph_index)
                continue

            if skip_nav_section:
                continue

            if is_caption:
                elements.append(_build_docx_element(
                    element_type="caption",
                    raw_text=raw_text,
                    section_path=[s[1] for s in section_path],
                    order=len(elements),
                    block_index=block_index,
                    paragraph_index=paragraph_index,
                    document_version_id=resolved_document_version_id,
                    parser_spec=parser_spec,
                    generation_key=generation_key,
                ))
            else:
                elements.append(_build_docx_element(
                    element_type="paragraph",
                    raw_text=raw_text,
                    section_path=[s[1] for s in section_path],
                    order=len(elements),
                    block_index=block_index,
                    paragraph_index=paragraph_index,
                    document_version_id=resolved_document_version_id,
                    parser_spec=parser_spec,
                    generation_key=generation_key,
                ))
            add_textbox_element(box_text, block_index, paragraph_index)

        # Xử lý block Table, cần cải tiến phần bảng có ô merge
        elif isinstance(block, Table):
            table_index += 1
            # Bỏ qua nội dung nav_section
            if skip_nav_section:
                continue

            raw_rows = []
            rows_data = []  # Lưu trữ nội dung theo hàng
                            # rows_data là list của list — mỗi hàng là 1 list các ô đã chuẩn hoá

            # Duyệt từng hàng trong bảng
            # python-docx trả lại CÙNG 1 ô cho mọi vị trí mà ô gộp (dọc hoặc ngang) bao phủ,
            # nên chữ bị lặp. Khử lặp theo danh tính ô (cell._tc): ô đã gặp trong bảng này thì ghi
            # chuỗi rỗng, nên số cột của hàng vẫn giữ nguyên. Cách này không cần dò vMerge/gridSpan.
            seen_cells = set()
            cell_boxes = []   # chữ trong hộp văn bản neo ở các ô của bảng này (nếu có)
            for row in block.rows:
                raw_cells = []
                for cell in row.cells:
                    if cell._tc in seen_cells:
                        raw_cells.append("")
                    else:
                        seen_cells.add(cell._tc)
                        raw_cells.append(_cell_text_with_equations(cell))
                        box_text = _cell_textboxes_text(cell)
                        if box_text:
                            cell_boxes.append(box_text)
                raw_rows.append(raw_cells)
                cells_text = [_normalize_text(cell) for cell in raw_cells]
                rows_data.append(cells_text)

            # Raw serialization is deterministic and reversible at cell/row
            # boundaries for the common case where cell text has no literal
            # tabs. ``raw_rows`` remains authoritative if it does.
            raw_text = "\n".join("\t".join(row) for row in raw_rows)
            elements.append(_build_docx_element(
                element_type="table",
                raw_text=raw_text,
                section_path=[s[1] for s in section_path],
                order=len(elements),
                block_index=block_index,
                table_index=table_index,
                document_version_id=resolved_document_version_id,
                parser_spec=parser_spec,
                generation_key=generation_key,
                preserve_newlines=True,
                extra={"raw_rows": raw_rows, "rows": rows_data},
            ))
            # Hộp văn bản trong ô bảng: đặt thành 1 element "textbox" ngay sau bảng, không đụng vào chữ của bảng.
            add_textbox_element("\n".join(cell_boxes), block_index, None, table_index)
    return elements
