"""
Trích xuất cấu trúc từ file PDF: tách thành danh sách các elements (heading/paragraph),
mỗi elements kèm section_path (chương/mục chứa nó).

Đầu ra dùng chung schema với docx_parser.py để chunking.py xử lý thống nhất.

PDF không lưu cấu trúc ngữ nghĩa (chỉ có toạ độ chữ trên trang), nên toàn bộ logic
ở đây là suy luận cấu trúc từ tín hiệu hình ảnh: kích thước font, độ đậm, toạ độ,
khoảng cách dòng, số thứ tự trong text...
"""

import pymupdf as fitz # PyMuPDF — đọc toạ độ glyph trực tiếp, tránh lỗi chèn khoảng trắng sai (kerning)
            # khi extract text
import re   # nhận diện Mục lục (dot leader), số trang La Mã, số thứ tự heading ("1.1", "1.1.1"...)
from collections import Counter

from .text_normalization import (
    build_generation_key,
    build_parser_spec,
    normalize_with_mapping,
    resolve_document_version_id,
    sha256_text,
    stable_block_id,
    stable_element_key,
)

# Dòng kết thúc bằng chữ cái + dấu "-" -> khả năng cao là từ bị ngắt dòng giữa chừng
# do PDF word-wrap (vd: "rep-" ở cuối dòng, "resent" ở dòng sau)
_HYPHEN_END_RE = re.compile(r"[A-Za-zÀ-ỹà-ỹ]-$")

# Tiêu đề các section chỉ mang tính điều hướng (Mục lục, Danh mục bảng biểu/hình vẽ)
NAV_SECTION_HEADING_RE = re.compile(
    r"^(MỤC LỤC|MUC LUC|DANH MỤC\s+(BẢNG BIỂU|HÌNH VẼ|HÌNH ẢNH|BẢNG|HÌNH)|"
    r"DANH MUC\s+(BANG BIEU|HINH VE|HINH ANH|BANG|HINH)|"
    r"TABLE OF CONTENTS|CONTENTS|LIST OF (TABLES|FIGURES))\s*$",
    re.IGNORECASE
)

# Dòng có dạng "tiêu đề....số trang" => dòng mục lục
TOC_LINE_RE = re.compile(r"(?:\.\s?){3,}\s*\d+\s*$")

# Các kiểu dòng mục lục khác ngoài dấu chấm dẫn "....": dấu chấm dẫn dạng khác (· … _), nhiều khoảng trắng/tab
# trước số trang, hoặc số trang nằm cách xa chữ (hai span cách nhau theo toạ độ x).
TOC_LEADER_RE = re.compile(r"(?:[.\u00b7\u2022\u2026_]\s?){3,}\s*(?:\d{1,4}|[ivxlcdm]{1,6})\s*$", re.IGNORECASE)
TOC_SPACED_PAGE_RE = re.compile(r"\S(?:[ \u00a0]{3,}|\t+)(?:\d{1,4}|[ivxlcdm]{1,6})\s*$", re.IGNORECASE)
TOC_PAGE_TOKEN_RE = re.compile(r"^(?:\d{1,4}|[ivxlcdm]{1,6})$", re.IGNORECASE)
TOC_GAP_FACTOR = 3.0         # khoảng hở trước số trang tối thiểu = 3 lần cỡ chữ
NAV_ZONE_SENTENCE_WORDS = 8  # dòng thường từ 8 từ trở lên (không phải dòng mục lục) = đã vào thân bài

# Dòng bắt đầu bằng số thứ tự nhiều cấp (bắt buộc ≥1 dấu chấm)
# ví dụ: "1.1", "1.1.1"...
NUMBERED_HEADING_RE = re.compile(r"^(\d+(\.\d+){1,4})\b")

# Bản chặt hơn của NUMBERED_HEADING_RE, dùng để QUYẾT ĐỊNH một dòng có phải heading không:
# sau số thứ tự (có thể kèm 1 dấu chấm) phải có khoảng trắng rồi một CHỮ CÁI.
# Nhờ vậy các dòng bắt đầu bằng số thập phân / ngày tháng như "0.85 0.90", "1.2",
# "12.12.2025", "2.5 lần ..." không bị nhận nhầm thành heading.
# (Trường hợp "3.14 là hằng số" vẫn khớp -- không phân biệt được chỉ bằng text.)
NUMBERED_HEADING_STRICT_RE = re.compile(r"^(\d+(\.\d+){1,4})\.?\s+[^\W\d_]")

# Heading thật rất hiếm khi dài hơn số từ này (trên 1 dòng); dòng dài hơn là câu văn
MAX_HEADING_LINE_WORDS = 15

# Heading đánh số bằng SỐ ĐƠN ("4 Experiments", "1⇥Giới thiệu"): khác "3.2 ..." ở chỗ rất dễ lẫn với câu văn
# ("5 sinh viên tham gia ..."), nên ngoài chữ còn phải có kiểu chữ nổi hơn thân bài (xem _is_single_number_heading).
SINGLE_NUMBER_HEADING_RE = re.compile(r"^\d{1,2}[ \t\u00a0]+(?:[^\W\d_]|[(\"“‘\[])")
SINGLE_NUMBER_HEADING_MIN_SIZE_RATIO = 1.05


def _is_single_number_heading(line, body_size):
    """
    True nếu dòng là heading số đơn. Cần đủ: bắt đầu bằng 1-2 chữ số + khoảng trắng/tab + chữ cái (hoặc ngoặc/nháy mở),
    không quá MAX_HEADING_LINE_WORDS từ, không kết thúc bằng "." "," ";" (dấu ":" vẫn được vì kiểu chữ đã nổi hơn
    thân bài), và CẢ DÒNG cùng in đậm hoặc cùng cỡ chữ lớn hơn thân bài (không chỉ số đứng đầu).
    """
    t = line["text"].strip()
    if not SINGLE_NUMBER_HEADING_RE.match(t) or len(t.split()) > MAX_HEADING_LINE_WORDS:
        return False
    if t.endswith((".", ",", ";")):
        return False
    return bool(line.get("all_bold")) or line.get("min_size", 0) >= body_size * SINGLE_NUMBER_HEADING_MIN_SIZE_RATIO

# Caption trong PDF: "Bảng 3.2: ...", "Hình 1. ...", "Figure 2 - ...".
# Chặt hơn CAPTION_TEXT_RE của docx_parser: bắt buộc có dấu phân cách sau số,
# để không nhận nhầm câu văn như "Bảng 2 cho thấy ..." thành caption.
PDF_CAPTION_RE = re.compile(
    r"^(Hình ảnh|Hình|Bảng|Biểu đồ|Sơ đồ|Figure|Table|Chart)\s+\d+(\.\d+)*\s*[:.\-–—]\s*\S",
    re.IGNORECASE,
)

# Dòng bắt đầu một gạch đầu dòng: ký hiệu bullet, "-"/"–" + chữ, hoặc "o " + chữ
# (bullet cấp 2 của Word xuất ra PDF thành chữ "o")
BULLET_START_RE = re.compile(r"^(?:[•▪●○◦■□►➢✓]|[-–—]\s*[^\W\d_]|o\s+[^\W\d_])")

# Số thứ tự đứng đầu heading, bỏ đi khi dựng section_path (breadcrumb),
# để khớp với DOCX (DOCX không có số trong text heading)
HEADING_NUMBER_PREFIX_RE = re.compile(
    r"^(?:(?:Chương|Chapter|Phần|Part)\s+\d+\s*[:.\-–—]?\s*|\d+(?:\.\d+){1,4}\.?\s+)",
    re.IGNORECASE,
)

# Dòng bắt đầu bằng nhãn chương, (Chương|Chapter|Phần|Part) + >= 1 space + >= 1 chữ liên tiếp
# ví dụ: "Chương|Chapter|Phần|Part 1: Tổng quan", "CHƯƠNG|CHAPTER|PHẦN|PART 1"
# còn case "Chương 1.5, có thể siết chắc re.compile hoặc quy định heading phải đúng định dạng từ đầu"
CHAPTER_LABEL_RE = re.compile(r"^(Chương|Chapter|Phần|Part)\s+\d+\b", re.IGNORECASE)

# Số trang dạng số La Mã đứng riêng 1 dòng (i, ii, iii...) trong mấy trang đầu
# "Page 3 of 20", "Trang 3/20", "3 / 20", "3 of 20": cả dòng chỉ là số trang kèm tổng số trang (số trang <= tổng số trang)
PAGE_N_OF_M_RE = re.compile(
    r"^(?:(?:page|pg\.?|trang)\s*)?(\d{1,4})\s*(?:/|of|trên)\s*(\d{1,4})$", re.IGNORECASE
)

ROMAN_PAGE_RE = re.compile(
    r"^(?=[mdclxvi])m{0,4}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$",
    re.IGNORECASE
)

_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


# ---------------------------------------------------------------------------
# Hàm phụ
# ---------------------------------------------------------------------------

def _roman_to_int(s):
    """
    Chuyển số La Mã thành số nguyên,
    để lọc thêm các trường hợp đúng cú pháp nhưng vô lý làm số trang
    (vd "mix" đúng cú pháp, có giá trị 1009 — không luận văn nào dài vậy).
    """
    s = s.lower()
    total = 0
    for i, ch in enumerate(s):
        val = _ROMAN_VALUES[ch]
        if i + 1 < len(s) and _ROMAN_VALUES[s[i + 1]] > val:
            total -= val
        else:
            total += val
    return total

def _join_paragraph_lines(lines_text):
    """
    Nối hiều dòng thành 1 đoạn văn hoàn chỉnh.

    Nếu 1 dòng kết thúc bằng '-' do bị ngắt dòng giữa chừng thì nối liền không chèn dấu cách
    và bỏ '-'.

    Các trường hợp còn lại nối có dấu cách.
    """
    result = lines_text[0]
    for t in lines_text[1:]:
        if _HYPHEN_END_RE.search(result) and t[:1].islower():
            result = result[:-1] + t
        else:
            result = result + " " + t
    return result

def _normalize(text):
    """
    Chuẩn hóa 1 chuỗi text: tách ligature (NFKC - PDF hay gộp nhiều chữ cái
    thành 1 ký tự duy nhất, cần tách ngược lại về chữ cái rời để so khớp/tìm kiếm đúng),
    xóa ký tự "vô hình" sót lại từ Word (zero-width space...), gộp khoảng trắng thừa,
    xóa khoảng trắng đầu/cuối.
    """
    return normalize_with_mapping(text).text


def _layout_box_rank(line, boxes):
    """Hạng (thứ tự đọc) của khối layout chứa tâm dòng; nhiều khối chồng nhau thì lấy khối nhỏ nhất.
    Dòng nằm ngoài mọi khối thì gán khối gần nhất."""
    x0, y0, x1, y1 = line["bbox"]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    inside = [
        b for b in boxes
        if b["bbox"][0] - 1 <= cx <= b["bbox"][2] + 1 and b["bbox"][1] - 1 <= cy <= b["bbox"][3] + 1
    ]
    if inside:
        best = min(inside, key=lambda b: (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]))
        return best["rank"]

    def dist2(b):
        bx0, by0, bx1, by1 = b["bbox"]
        dx = max(bx0 - cx, 0, cx - bx1)
        dy = max(by0 - cy, 0, cy - by1)
        return dx * dx + dy * dy

    return min(boxes, key=dist2)["rank"]


def load_layout_boxes(json_path):
    """Đọc file JSON khối layout (do script luu_khoi_layout.py hoặc compute_layout_boxes tạo ra)
    thành {số trang (từ 1): [khối]}; mỗi khối có `rank` (thứ tự đọc), `bbox`, `boxclass`."""
    import json

    with open(json_path, encoding="utf8") as f:
        data = json.load(f)
    return {p["page_number"]: p["boxes"] for p in data["pages"]}


def compute_layout_boxes(file_path):
    """Chạy mô hình bố cục (gói tùy chọn pymupdf-layout + pymupdf4llm) để lấy khối và thứ tự đọc.
    Trả về cùng dạng với load_layout_boxes, hoặc None nếu chưa cài gói / mô hình lỗi (khi đó parser
    dùng cách xếp thứ tự theo luật như cũ). Chậm hơn khoảng 5 lần so với parser thường."""
    try:
        import json

        import pymupdf.layout  # noqa: F401  (bật phân tích bố cục)
        import pymupdf4llm

        data = json.loads(pymupdf4llm.to_json(str(file_path)))
        return {
            p["page_number"]: [
                {"rank": i, "boxclass": b["boxclass"], "bbox": [b["x0"], b["y0"], b["x1"], b["y1"]]}
                for i, b in enumerate(p["boxes"])
            ]
            for p in data["pages"]
        }
    except Exception:
        return None


def _sort_page_lines_reading_order(lines, page_width, layout_boxes=None):
    """Return deterministic single- or two-column reading order.

    Nếu có `layout_boxes` (các khối của trang này từ mô hình bố cục) thì sắp theo thứ tự khối, trong khối
    theo (y, x); chữ vẫn do parser đọc, mô hình chỉ quyết định thứ tự.

    PyMuPDF commonly emits each column as a separate block, but sorting every
    line only by ``y`` interleaves left and right columns.  We enable the
    column-major path only when both sides contain at least two narrow lines;
    full-width lines are kept as separators between column bands.
    """

    if layout_boxes and lines:
        return sorted(lines, key=lambda line: (_layout_box_rank(line, layout_boxes), line["y"], line["x"]))

    if len(lines) < 4 or page_width <= 0:
        return sorted(lines, key=lambda line: (line["y"], line["x"]))

    midpoint = page_width / 2
    narrow = [
        line
        for line in lines
        if (line["bbox"][2] - line["bbox"][0]) <= page_width * 0.62
    ]
    left = [line for line in narrow if line["bbox"][0] < midpoint * 0.8]
    right = [line for line in narrow if line["bbox"][0] > midpoint * 0.9]
    if len(left) < 2 or len(right) < 2:
        return sorted(lines, key=lambda line: (line["y"], line["x"]))

    spanning = [
        line
        for line in lines
        if (line["bbox"][2] - line["bbox"][0]) > page_width * 0.62
    ]
    regular = [line for line in lines if line not in spanning]

    def column_sort(items):
        return sorted(
            items,
            key=lambda line: (
                0 if line["bbox"][0] < midpoint else 1,
                line["y"],
                line["x"],
            ),
        )

    ordered = []
    lower_y = float("-inf")
    for separator in sorted(spanning, key=lambda line: (line["y"], line["x"])):
        band = [line for line in regular if lower_y <= line["y"] < separator["y"]]
        ordered.extend(column_sort(band))
        ordered.append(separator)
        lower_y = separator["y"]
    ordered.extend(column_sort([line for line in regular if line["y"] >= lower_y]))
    return ordered


def _toc_entry_kind(line, in_nav_zone):
    """Nhận diện dòng mục lục. Trả về "leader" | "spaced" | "gap" hoặc None.

    Dòng có dấu chấm dẫn bị coi là mục lục ở mọi nơi (như trước). Dạng nhiều khoảng trắng/tab và dạng số trang
    cách xa chữ dễ nhầm với văn bản thường nên chỉ xét khi đang ở ngay sau một tiêu đề điều hướng ("Contents",
    "Mục lục", "Danh mục hình vẽ"...), tức in_nav_zone là True.
    """
    text = line["text"]
    if TOC_LINE_RE.search(text) or TOC_LEADER_RE.search(text):
        return "leader"
    if not in_nav_zone or len(text.split()) < 2:
        return None
    if TOC_SPACED_PAGE_RE.search(line.get("raw_text") or text):
        return "spaced"
    tail = (line.get("tail_text") or "").strip()
    if tail and TOC_PAGE_TOKEN_RE.match(tail) and (line.get("tail_gap") or 0) >= TOC_GAP_FACTOR * line["size"]:
        return "gap"
    return None


def _rows_look_like_toc(rows):
    """Bảng ≥ 2 hàng mà ô cuối của mọi hàng là số trang (số Ả Rập hoặc La Mã) và ô đầu có chữ: thực chất là mục lục.

    Mục lục dùng tab/khoảng cách xa giữa tiêu đề và số trang thường bị bộ dò bảng không viền nhận thành bảng 2 cột.
    """
    rows = [r for r in (rows or []) if r and any((c or "").strip() for c in r)]
    if len(rows) < 2:
        return False
    for row in rows:
        cells = [(c or "").strip() for c in row]
        if len(cells) < 2 or not cells[0] or not TOC_PAGE_TOKEN_RE.match(cells[-1]):
            return False
    return True


def _is_body_start_line(line, skip_after=None):
    """Dòng đủ giống thân bài để kết thúc vùng bỏ qua mục lục: không kết thúc bằng số trang, và là heading
    hoặc là câu dài (>= NAV_ZONE_SENTENCE_WORDS từ). Dòng ngắn không có chấm dẫn vẫn có thể là mục lục
    (vd "2 Input Modes 10") nên chưa kết thúc. Riêng dòng nằm sang trang mới sau dòng mục lục cuối cùng
    thì chỉ cần không kết thúc bằng số trang là đủ (thân bài toàn dòng ngắn, không có heading)."""
    text = line["text"]
    words = text.split()
    if not words or TOC_PAGE_TOKEN_RE.match(words[-1]):
        return False
    if skip_after and line["page"] > skip_after[0]:
        return True
    return line["type"] == "heading" or len(words) >= NAV_ZONE_SENTENCE_WORDS


def _is_header_footer_candidate(line):
    """Limit repetition filtering to page margins, never repeated body text."""

    page_height = line.get("page_height") or 0
    if page_height <= 0:
        return False
    return line["bbox"][1] <= page_height * 0.15 or line["bbox"][3] >= page_height * 0.85


def _combine_pdf_lines(lines, *, dehyphenate=False, preserve_newlines=False):
    """Combine extracted PDF lines while preserving raw offsets and boxes."""

    raw_text_parts = []
    fragments = []
    cursor = 0
    for line in lines:
        if raw_text_parts:
            raw_text_parts.append("\n")
            cursor += 1
        raw_line = line["raw_text"]
        start = cursor
        raw_text_parts.append(raw_line)
        cursor += len(raw_line)
        fragments.append({
            "raw_char_start": start,
            "raw_char_end": cursor,
            "page_index": line["page_index"],
            "page_number": line["page"],
            "page_label": line["page_label"],
            "bbox": list(line["bbox"]),
        })

    raw_text = "".join(raw_text_parts)
    normalized = normalize_with_mapping(
        raw_text,
        preserve_newlines=preserve_newlines,
        dehyphenate_line_breaks=dehyphenate,
    )
    boxes = [fragment["bbox"] for fragment in fragments]
    bbox = [
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    ]
    return raw_text, normalized, fragments, bbox


def _build_pdf_element(
    *,
    element_type,
    source_lines,
    section_path,
    order,
    document_version_id,
    parser_spec,
    generation_key,
    level=None,
    dehyphenate=False,
    preserve_newlines=False,
    extra=None,
):
    raw_text, normalized, fragments, bbox = _combine_pdf_lines(
        source_lines,
        dehyphenate=dehyphenate,
        preserve_newlines=preserve_newlines,
    )
    raw_digest = sha256_text(raw_text)
    source_coordinate = {
        "page_index": source_lines[0]["page_index"],
        "page_label": source_lines[0]["page_label"],
        "bbox": bbox,
        "fragments": fragments,
    }
    block_id = stable_block_id(
        document_version_id=document_version_id,
        source_kind="pdf",
        source_coordinate=source_coordinate,
        raw_text_sha256=raw_digest,
    )
    locator = {
        "locator_version": 1,
        "source_kind": "pdf",
        "coordinate_system": {
            "text": "unicode_code_point",
            "bbox": "pdf_points_top_left",
        },
        "offset_convention": "half_open",
        "page_index": source_lines[0]["page_index"],
        "page_number": source_lines[0]["page"],
        "page_label": source_lines[0]["page_label"],
        "bbox": bbox,
        "section_path": list(section_path),
        "block_id": block_id,
        "raw_char_start": 0,
        "raw_char_end": len(raw_text),
        "fragments": fragments,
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
        # Legacy one-based page alias retained for current chunker/demo code.
        "page": source_lines[0]["page"],
    }
    if level is not None:
        element["level"] = level
    if extra:
        element.update(extra)
    return element

def _heading_start_match(text):
    """
    Trả về ("numbered", match) hoặc ("chapter", match) nếu dòng là điểm bắt đầu heading,
    ngược lại None. Dòng quá dài hoặc kết thúc bằng "," / ";" bị coi là câu văn.
    """
    t = text.strip()
    if len(t.split()) > MAX_HEADING_LINE_WORDS or t.endswith((",", ";")):
        return None
    m = NUMBERED_HEADING_STRICT_RE.match(t)
    if m:
        return ("numbered", m)
    m = CHAPTER_LABEL_RE.match(t)
    if m:
        return ("chapter", m)
    return None


def _looks_like_heading_start(text):
    """
    True nếu dòng bắt đầu bằng Stt hoặc nhãn (Chương|Chapter|Phần|Part).

    Dùng để phân biệt 1 dòng heading có phải điểm bắt đầu của 1 heading mới hay không,
    tránh gộp nhầm 2 heading khác nhau làm 1 khi chúng ở gần nhau.
    """
    return _heading_start_match(text) is not None

def _infer_level_from_text(text, fallback_level):
    """
    Suy luận level heading từ STT trong text.
    Nếu text không có số thứ tự, dùng lại cấp độ đã suy luận từ font size (fallback_level).
    Ví dụ: 1.1 => level 2, 1.1.1 => level 3
    """
    found = _heading_start_match(text)
    if found is not None:
        kind, m = found
        if kind == "numbered":
            return m.group(1).count(".") + 1
        return 1
    return fallback_level


def _section_label(text):
    """
    Nhãn dùng trong section_path: bỏ số thứ tự đầu heading ("3.2.1 ", "CHƯƠNG 1. ")
    để khớp với DOCX. Nếu bỏ xong còn rỗng thì giữ nguyên text gốc.
    """
    stripped = HEADING_NUMBER_PREFIX_RE.sub("", text.strip(), count=1).strip()
    return stripped or text


def _is_bullet_start(text):
    return bool(BULLET_START_RE.match(text.strip()))


def _clean_table_rows(raw_rows):
    """
    Làm sạch kết quả `Table.extract()` của PyMuPDF: ô None (ô gộp) và xuống dòng trong ô thành chuỗi
    một dòng, bỏ hàng rỗng và cột rỗng hoàn toàn. Trả về list các hàng (mỗi hàng là list chuỗi),
    hoặc [] nếu bảng không có chữ (bảng chỉ chứa ảnh).
    """
    rows = []
    for raw_row in raw_rows:
        row = [re.sub(r"\s+", " ", (cell or "")).strip() for cell in raw_row]
        if any(row):
            rows.append(row)
    if not rows:
        return []
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    keep = [j for j in range(width) if any(row[j] for row in rows)]
    return [[row[j] for j in keep] for row in rows]


BORDERLESS_MIN_ROWS = 3         # bảng không viền: tối thiểu số hàng thật
BORDERLESS_CELL_MAX_WORDS = 12  # ô dài hơn thế là văn xuôi, không phải ô bảng
BORDERLESS_GAP_FACTOR = 1.5     # khoảng hở giữa 2 span > hệ số × cỡ chữ thì sang ô mới
BORDERLESS_ANCHOR_TOL = 4.0     # sai lệch x (pt) để coi 2 ô cùng cột
BORDERLESS_ROW_SAME_Y = 0.3     # hai span cùng hàng nếu lệch đường cơ sở ≤ hệ số × cỡ chữ


def _borderless_page_rows(page_dict, exclude_tables):
    """
    Gom span của trang thành các hàng (theo đường cơ sở, KHÔNG phân biệt block vì bảng không viền
    thường được Word xuất theo từng cột/block), mỗi hàng tách thành các ô bằng khoảng hở lớn.
    Bỏ span nằm trong bảng có viền đã tìm được.
    """
    spans = []
    for block in page_dict["blocks"]:
        for line in block.get("lines", []):
            for sp in line.get("spans", []):
                if not sp.get("text", "").strip():
                    continue
                if exclude_tables and _span_in_tables(sp["bbox"], exclude_tables):
                    continue
                spans.append(sp)
    spans.sort(key=lambda sp: (sp["origin"][1], sp["bbox"][0]))
    groups = []
    for sp in spans:
        if groups and abs(sp["origin"][1] - groups[-1][0]["origin"][1]) <= BORDERLESS_ROW_SAME_Y * sp["size"]:
            groups[-1].append(sp)
        else:
            groups.append([sp])
    rows = []
    for group in groups:
        group.sort(key=lambda sp: sp["bbox"][0])
        cells = []
        for sp in group:
            if cells and sp["bbox"][0] - cells[-1]["x1"] <= BORDERLESS_GAP_FACTOR * max(sp["size"], cells[-1]["size"]):
                gap = sp["bbox"][0] - cells[-1]["x1"]
                cells[-1]["text"] += (" " if gap > 0.15 * sp["size"] and not cells[-1]["text"].endswith(" ") else "") + sp["text"]
                cells[-1]["x1"] = sp["bbox"][2]
            else:
                cells.append({"text": sp["text"], "x0": sp["bbox"][0], "x1": sp["bbox"][2], "size": sp["size"]})
        rows.append({
            "y0": min(sp["bbox"][1] for sp in group),
            "y1": max(sp["bbox"][3] for sp in group),
            "size": group[0]["size"],
            "cells": cells,
            "text": " ".join(c["text"] for c in cells),
        })
    return rows


def _find_borderless_tables(page_dict, exclude_tables):
    """
    Dò bảng KHÔNG có đường kẻ bằng hình học: ≥3 hàng liên tiếp, mỗi hàng có ≥2 ô (cách nhau bởi
    khoảng hở lớn), các ô thẳng hàng theo cột. Dòng mục lục (dấu chấm dẫn) và ô dài như văn xuôi bị
    loại. Hàng chỉ có 1 ô, nằm ngay dưới và thẳng cột với một cột KHÔNG phải cột đầu, được coi là
    dòng xuống hàng của ô đó (cột đầu bị loại để không nuốt dòng văn xuôi ngay sau bảng).
    """
    tables = []
    run = []            # list hàng; mỗi hàng {"row": ..., "cells_by_col": ...}
    anchors = []

    def close_run():
        nonlocal run, anchors
        real = [r for r in run if not r["continuation"]]
        if len(real) >= BORDERLESS_MIN_ROWS and len(anchors) >= 2:
            tables.append(_borderless_table(run, anchors))
        run, anchors = [], []

    def col_of(x):
        for k, a in enumerate(anchors):
            if abs(x - a) <= BORDERLESS_ANCHOR_TOL:
                return k
        return None

    for row in _borderless_page_rows(page_dict, exclude_tables):
        cells = row["cells"]
        short = all(len(c["text"].split()) <= BORDERLESS_CELL_MAX_WORDS for c in cells)
        is_row = len(cells) >= 2 and short and not TOC_LINE_RE.search(row["text"])
        if run and (row["y0"] - run[-1]["y0"]) <= 2.6 * row["size"]:
            if is_row:
                matched = sum(1 for c in cells if col_of(c["x0"]) is not None)
                if matched >= 2 and matched >= 0.6 * len(cells):
                    for c in cells:
                        if col_of(c["x0"]) is None:
                            anchors.append(c["x0"])
                    run.append({**row, "continuation": False})
                    continue
            elif len(cells) == 1 and short and not TOC_LINE_RE.search(row["text"]):
                k = col_of(cells[0]["x0"])
                if k is not None and k != 0 and row["y0"] - run[-1]["y0"] <= 1.6 * row["size"]:
                    run.append({**row, "continuation": True})
                    continue
        if run:
            close_run()
        if is_row:
            anchors = [c["x0"] for c in cells]
            run = [{**row, "continuation": False}]
    if run:
        close_run()
    return tables


def _borderless_table(run, anchors):
    order = sorted(range(len(anchors)), key=lambda k: anchors[k])
    sorted_anchors = [anchors[k] for k in order]

    def col_of(x):
        return min(range(len(sorted_anchors)), key=lambda k: abs(sorted_anchors[k] - x))

    rows = []
    for item in run:
        if item["continuation"] and rows:
            cell = item["cells"][0]
            col = col_of(cell["x0"])
            rows[-1][col] = (rows[-1][col] + " " + cell["text"]).strip()
            continue
        row = [""] * len(sorted_anchors)
        for cell in item["cells"]:
            col = col_of(cell["x0"])
            row[col] = (row[col] + " " + cell["text"]).strip() if row[col] else cell["text"]
        rows.append(row)
    x0 = min(c["x0"] for item in run for c in item["cells"])
    x1 = max(c["x1"] for item in run for c in item["cells"])
    return {
        "bbox": (x0, min(r["y0"] for r in run), x1, max(r["y1"] for r in run)),
        "raw_rows": _clean_table_rows(rows),
    }


WRAPPED_PROSE_END_PUNCT = (".", "!", "?", ":", ";", "…", ")", "”", '"')


def _rows_look_like_wrapped_prose(rows, min_cell_chars=25, min_ratio=0.5, min_continued=2):
    """True nếu "bảng không viền" thật ra là văn xuôi nhiều cột bị gom nhầm: trong một cột, dòng trên chưa
    kết thúc câu (hoặc kết thúc bằng "-") và dòng dưới bắt đầu bằng chữ thường, tức hai dòng liền nhau là một
    câu bị xuống dòng chứ không phải hai ô riêng."""
    width = max((len(r) for r in rows), default=0)
    for c in range(width):
        cells = [(r[c] if c < len(r) else "").strip() for r in rows]
        transitions = continued = 0
        for above, below in zip(cells, cells[1:]):
            if not above or not below or len(above) < min_cell_chars:
                continue
            transitions += 1
            if (above.endswith("-") or not above.endswith(WRAPPED_PROSE_END_PUNCT)) and below[:1].islower():
                continued += 1
        if continued >= min_continued and transitions and continued / transitions >= min_ratio:
            return True
    return False


def _find_page_tables(page, page_dict=None):
    """
    Tìm bảng trên trang: bảng có đường kẻ bằng `find_tables()`, rồi bảng không viền bằng hình học
    trên phần chữ còn lại. Trả về list dict {bbox, raw_rows}, theo thứ tự từ trên xuống.
    Lỗi của PyMuPDF khi dò bảng không được làm hỏng cả file: coi như trang không có bảng.
    """
    ruled = _find_ruled_tables(page)
    if page_dict is None:
        page_dict = page.get_text("dict")
    borderless = [
        t for t in _find_borderless_tables(page_dict, ruled)
        if t["raw_rows"] and not _rows_look_like_wrapped_prose(t["raw_rows"])
    ]
    return sorted(ruled + borderless, key=lambda t: (t["bbox"][1], t["bbox"][0]))


def _find_ruled_tables(page):
    """Bảng có đường kẻ, bằng `find_tables()` của PyMuPDF."""
    try:
        found = page.find_tables().tables
    except (RuntimeError, ValueError, AttributeError):
        return []
    tables = []
    for table in found:
        try:
            rows = _clean_table_rows(table.extract())
        except (RuntimeError, ValueError):
            continue
        if rows:
            tables.append({"bbox": tuple(table.bbox), "raw_rows": rows})
    return tables


SENTENCE_END_CHARS = (".", "!", "?", ":", ";", "…")


def _paragraph_continues_next_page(buf, nxt, right_edge, body_size):
    """
    True nếu dòng đầu trang sau (nxt) là phần tiếp của đoạn văn đang gộp (buf) bị ngắt qua trang:
    dòng cuối đoạn nằm sát đáy trang, chạm lề phải (đang xuống dòng giữa chừng) và không kết thúc
    câu; dòng nxt nằm sát đầu trang kế tiếp.
    """
    if buf[0]["type"] != "paragraph" or nxt["page"] != buf[-1]["page"] + 1:
        return False
    last = buf[-1]
    page_height = last["source_lines"][-1].get("page_height") or 0
    if page_height <= 0:
        return False
    if last["bbox"][3] < page_height * 0.8 or nxt["y"] > page_height * 0.25:
        return False
    if last["text"].rstrip().endswith(SENTENCE_END_CHARS):
        return False
    return last["bbox"][2] >= right_edge - 2 * body_size


def _merge_tables_across_pages(entries):
    """
    Nối bảng bị ngắt qua trang: bảng cuối trang N và bảng đầu trang N+1 đứng liền nhau trong thứ
    tự đọc (không có chữ nào ở giữa), cùng lề trái/phải thì là một bảng. Hàng tiêu đề lặp lại ở
    đầu trang sau (Word "lặp hàng tiêu đề") được bỏ.
    """
    merged = []
    for entry in entries:
        prev = merged[-1] if merged else None
        if (
            prev is not None
            and prev["type"] == "table"
            and entry["type"] == "table"
            and entry["page_index"] == prev["end_page_index"] + 1
            and prev["end_bottom"] >= entry["source_lines"][0]["page_height"] * 0.85
            and entry["bbox"][1] <= entry["source_lines"][0]["page_height"] * 0.2
            and abs(entry["bbox"][0] - prev["bbox"][0]) <= 5
            and abs(entry["bbox"][2] - prev["bbox"][2]) <= 5
            and len(entry["raw_rows"][0]) == len(prev["raw_rows"][0])
        ):
            rows = entry["raw_rows"]
            if rows[0] == prev["raw_rows"][0] and len(rows) > 1:
                rows = rows[1:]
            piece = dict(entry["source_lines"][0])
            piece["raw_text"] = piece["text"] = _table_raw_text(rows)
            prev["raw_rows"] = prev["raw_rows"] + rows
            prev["source_lines"] = prev["source_lines"] + [piece]
            prev["end_page_index"] = entry["page_index"]
            prev["end_bottom"] = entry["bbox"][3]
            prev["raw_text"] = prev["text"] = _table_raw_text(prev["raw_rows"])
            continue
        merged.append(entry)
    return merged


def _table_raw_text(rows):
    return "\n".join("\t".join(cell.replace("\t", " ") for cell in row) for row in rows)


def _span_in_tables(span_bbox, tables):
    cx = (span_bbox[0] + span_bbox[2]) / 2
    cy = (span_bbox[1] + span_bbox[3]) / 2
    return any(
        t["bbox"][0] - 1 <= cx <= t["bbox"][2] + 1 and t["bbox"][1] - 1 <= cy <= t["bbox"][3] + 1
        for t in tables
    )


SCRIPT_SIZE_RATIO = 0.85   # span nhỏ hơn cỡ chữ chính tỷ lệ này mới xét là chỉ số trên/dưới
SCRIPT_SHIFT_RATIO = 0.1   # và lệch đường cơ sở quá tỷ lệ này (× cỡ chữ chính)


def _attach_script_groups(groups):
    """
    Chỉ số trên/dưới (x_i, x^2) có cỡ chữ nhỏ và lệch y so với chữ chính, nên bước gom theo y
    tách chúng thành "hàng" riêng. Hàm này gộp lại: một nhóm chỉ gồm span nhỏ được nhập vào nhóm
    chính cùng block nếu tâm dọc của nó nằm trong khoảng dọc của nhóm chính và nó nằm trong
    phạm vi ngang của nhóm đó (nhích 1pt).
    """
    def stats(g):
        return {
            "size": max(sp["size"] for sp in g),
            "y0": min(sp["bbox"][1] for sp in g),
            "y1": max(sp["bbox"][3] for sp in g),
            "x0": min(sp["bbox"][0] for sp in g),
            "x1": max(sp["bbox"][2] for sp in g),
            "block": g[0]["block_index"],
        }

    infos = [stats(g) for g in groups]
    merged_into = {}
    for gi, (g, a) in enumerate(zip(groups, infos)):
        best = None
        for ci, (c, b) in enumerate(zip(groups, infos)):
            if ci == gi or ci in merged_into or b["block"] != a["block"]:
                continue
            if a["size"] >= b["size"] * SCRIPT_SIZE_RATIO:
                continue
            center = (a["y0"] + a["y1"]) / 2
            if not (b["y0"] <= center <= b["y1"]):
                continue
            if not (b["x0"] - 1 <= a["x0"] <= b["x1"] + 1):
                continue
            best = ci
            break
        if best is not None:
            merged_into[gi] = best
    result = []
    for gi, g in enumerate(groups):
        if gi in merged_into:
            continue
        result.append(list(g))
    index_of = {id(g): k for k, g in enumerate(result)}
    for gi, ci in merged_into.items():
        # ci có thể chính là nhóm đã được giữ lại; tìm nó trong result theo nội dung ban đầu
        target = groups[ci]
        for r in result:
            if r and r[0] is target[0]:
                r.extend(groups[gi])
                break
    return result


def _build_line_text(line):
    """
    Nối các span của 1 hàng (đã sắp theo x) thành chuỗi. Span nhỏ và lệch đường cơ sở xuống/lên
    được ghi dạng x_i / x_{i+1} (dưới) và x^2 (trên) để công thức PDF giữ được chỉ số.
    """
    main_size = max(sp["size"] for sp in line)
    mains = [sp for sp in line if sp["size"] >= main_size * SCRIPT_SIZE_RATIO]
    base_y = mains[0]["origin_y"]
    for sp in line:
        sp["script"] = None
        if sp["size"] < main_size * SCRIPT_SIZE_RATIO:
            dy = sp["origin_y"] - base_y
            if dy > SCRIPT_SHIFT_RATIO * main_size:
                sp["script"] = "_"
            elif dy < -SCRIPT_SHIFT_RATIO * main_size:
                sp["script"] = "^"
    out = ""
    k = 0
    while k < len(line):
        sp = line[k]
        if sp["script"] is None:
            sep = "" if k == 0 else _span_separator(out, line[k - 1], sp)
            out += sep + sp["text"]
            k += 1
            continue
        # gom các span chỉ số liền nhau cùng loại thành 1 cụm
        run = sp["text"]
        k += 1
        while k < len(line) and line[k]["script"] == sp["script"]:
            run += _span_separator(run, line[k - 1], line[k]) + line[k]["text"]
            k += 1
        run = run.strip()
        if out.endswith(" "):
            out = out.rstrip(" ")
        out += sp["script"] + (run if len(run) == 1 else "{" + run + "}")
    return out


def _span_separator(raw_text, prev, cur):
    """
    Chuỗi chèn giữa 2 span liền nhau trên cùng 1 hàng: "" hoặc " ".
    Dựa vào khoảng hở thật giữa 2 span (toạ độ x) thay vì luôn chèn khoảng trắng,
    để chữ bị tách span giữa chừng (đổi font/đậm) không bị vỡ thành 2 từ.
    Khi cỡ chữ 2 span khác nhau rõ (chỉ số trên/dưới) giữ cách cũ (chèn khoảng trắng).
    """
    if raw_text in ("-", "–", "—"):
        return " "      # dấu gạch đầu dòng đứng riêng một span: tách khỏi chữ theo sau
    if raw_text == "" or raw_text.endswith((" ", "-")):
        return ""
    if cur["text"][:1].isspace():
        return ""
    big = max(prev["size"], cur["size"])
    if not (prev.get("script") or cur.get("script")) and abs(prev["size"] - cur["size"]) > 0.1 * big:
        return " "
    gap = cur["bbox"][0] - prev["bbox"][2]
    return " " if gap > 0.15 * big else ""

def _strip_page_number(text):
    """
    Bỏ số đứng ở ĐẦU hoặc CUỐI dòng — số trang có thể nằm ở header hoặc
    footer, và trong mỗi trường hợp lại có thể đứng trước hoặc sau text
    thương hiệu/tiêu đề, tuỳ cách trình bày của từng file (vd "GeoBase® 6"
    hay "6 GeoBase®" đều cần nhận ra chung 1 "lõi" là "GeoBase®").
    """
    t = re.sub(r"^\s*\d+[\s\-–]*", "", text)
    t = re.sub(r"[\s\-–]*\d+\s*$", "", t)
    return t.strip()

# ---------------------------------------------------------------------------
# Hàm chính
# ---------------------------------------------------------------------------

# file_path : đường dẫn của file pdf
# line_gap_factor :
# indent_threshold_factor : 1 dòng có bị thụt đầu dòng hay không
# => lề trái phải lệch ít nhất 1.5 lần cỡ chữ so với lề chuẩn mới coi là thụt đầu dòng
# heading_merge_gap_factor : quyết định 2 dòng heading liên tiếp có nên gộp thành 1 heading không

def extract_pdf_elements(file_path, line_gap_factor=2.0, indent_threshold_factor=1.5,
                         heading_merge_gap_factor=3.0, y_tolerance=2.0,
                         document_version_id=None, layout_boxes=None):

    """
    Tham số:
        - line_gap_factor: khoảng cách dòng tối đa (= cỡ chữ * hệ số này)
            => để xét 2 dòng liên tiếp có cùng 1 đoạn văn không.
        - indent_threshold_factor: độ thụt lề tối thiểu (= cỡ chữ * hệ số này)
            => kiểm tra bắt đầu đoạn văn mới bằng thụt đầu dòng
        - heading_merge_gap_factor: khoảng cách tối đa (= cỡ chữ * hệ số này) giữa
            2 dòng heading liên tiếp để xem có gộp thành 1 heading hay không
        - y_tolerance: sai lệch toạ độ y tối đa (điểm PDF, không nhân cỡ chữ) để
            coi 2 span là cùng 1 hàng ngang
        - layout_boxes: tùy chọn, {số trang: [khối]} từ load_layout_boxes / compute_layout_boxes.
            Có thì thứ tự đọc theo khối layout (chữ vẫn do parser đọc); None là xếp theo luật như cũ.
    """

    resolved_document_version_id = resolve_document_version_id(
        file_path,
        document_version_id,
    )
    parser_config = {
        "schema_version": 2,
        "line_gap_factor": line_gap_factor,
        "indent_threshold_factor": indent_threshold_factor,
        "heading_merge_gap_factor": heading_merge_gap_factor,
        "y_tolerance": y_tolerance,
        "normalization": "unicode-nfkc-zero-width-whitespace",
        "paragraph_dehyphenation": True,
        "span_spacing": "x-gap-0.15em",
        "heading_start": "numbered-strict-max15words",
        "captions": "pdf-caption-regex",
        "bullets": "split-per-bullet",
        "section_path_numbers": "stripped",
        "sub_superscript": "underscore-caret-braces",
        "tables": "pymupdf-find-tables+borderless-geometry",
        "cross_page_merge": "paragraph-and-table",
    }
    if layout_boxes:
        parser_config["reading_order"] = "layout-boxes"
    parser_spec = build_parser_spec(
        name="pymupdf-layout-parser",
        version="2.1.0",
        config=parser_config,
    )
    generation_key = build_generation_key(
        document_version_id=resolved_document_version_id,
        parser_spec=parser_spec,
    )

    doc = fitz.open(file_path)
    n_pages = len(doc)
    pages_lines = []
    table_items = []        # bảng tìm được (đã tách khỏi dòng chữ), chèn lại theo thứ tự trang/y
    image_only_pages = 0    # số trang không có chữ nhưng có ảnh (nghi là trang scan)

    for page_index, page in enumerate(doc):
        try:
            page_label = page.get_label() or str(page_index + 1)
        except (AttributeError, RuntimeError, ValueError):
            page_label = str(page_index + 1)
        # Lấy toàn bộ nội dung của 1 trang dưới dạng cấu trúc "dict"
        # d (dict):
            # "width", "height" => kích thước trang
            # "blocks" (list) => danh sách các khối văn bản trên trang
                # mỗi block có "lines" (list) => các dòng trong khối
                    # mỗi line có "spans" (list) => các đoạn chữ cùng định dạng trong dòng đó
                        # mỗi span có "text", "size", "flags" (đậm/nghiêng), "bbox" (tọa độ)
        d = page.get_text("dict")
        page_tables = _find_page_tables(page, d)
        raw_spans = []
        seen_span_keys = set()  # (chữ, tọa độ) đã gặp: loại span chồng lên nhau (vd chữ trắng đổ bóng dưới chữ thật)
        for block_index, block in enumerate(d["blocks"]):
            for line in block.get("lines", []):
                for s in line.get("spans", []):
                    t = s.get("text", "")
                    # bỏ qua span rỗng SAU KHI loại các ký tự "vô hình" thường sót lại
                    # từ Word (zero-width space, zero-width joiner/non-joiner, BOM...)
                    # -- .strip() thường KHÔNG coi các ký tự này là khoảng trắng, nên
                    # phải loại thủ công, nếu không chúng bị nhận nhầm thành heading
                    # khi vô tình mang cỡ chữ lớn.
                    cleaned = re.sub(r"[\u200b\u200c\u200d\u2060\ufeff]", "", t)
                    if not cleaned.strip():
                        continue
                    if page_tables and _span_in_tables(s["bbox"], page_tables):
                        continue    # chữ trong bảng được đọc riêng thành element `table`
                    span_key = (cleaned.strip(), tuple(round(v) for v in s["bbox"]))
                    if span_key in seen_span_keys:
                        continue    # trùng cả chữ lẫn tọa độ => chỉ giữ 1 bản
                    seen_span_keys.add(span_key)
                    raw_spans.append({
                        "text": t,
                        "size": s["size"],
                        "bold": bool(s["flags"] & 2**4),
                        "x0": s["bbox"][0],
                        "y": s["bbox"][1],
                        "bbox": tuple(s["bbox"]),
                        "origin_y": s["origin"][1],
                        "block_index": block_index,
                    })


        # B1: Gom span theo hàng (dựa vào tọa độ y)
        raw_spans.sort(key=lambda s: (s["y"], s["x0"]))
        raw_line_groups = []   # raw_line_group (list): lưu trữ các hàng đã thêm span vào xong
        raw_cur_line = []   # raw_cur_cluster (list): lưu trữ 1 hàng thêm span dang dở
                        # => tạm giữ các span đang nghi ngờ là cùng 1 hàng
        raw_cur_y = None    # raw_cur_y: tọa độ neo
        raw_cur_block = None
                        # => dùng làm mốc so sánh cho span tiếp theo: "span mới này có gần với hàng đang xây không?"

        for s in raw_spans:
            if (
                raw_cur_line
                and s["block_index"] == raw_cur_block
                and abs(s["y"] - raw_cur_y) <= y_tolerance
            ):
                raw_cur_line.append(s)
            else:
                if raw_cur_line:
                    raw_line_groups.append(raw_cur_line)
                raw_cur_line = [s]
                raw_cur_y = s["y"]
                raw_cur_block = s["block_index"]
        if raw_cur_line:
            raw_line_groups.append(raw_cur_line)

        raw_line_groups = _attach_script_groups(raw_line_groups)

        # B2: Trong từng hàng, sắp xếp lại theo x theo chiều từ trái sang phải và lưu các thuộc tính của chúng
        lines = [] # lines (list): lưu các hàng đã hoàn thành
        for line in raw_line_groups:
            line.sort(key=lambda s: s["x0"]) # sắp xếp các span lúc nãy theo x0
            size = max(s["size"] for s in line)
            bold = any(s["bold"] for s in line)
            all_bold = all(s["bold"] for s in line if s["text"].strip())
            min_size = min(s["size"] for s in line if s["text"].strip()) if any(s["text"].strip() for s in line) else size
            raw_text = _build_line_text(line)
            text = _normalize(raw_text)
            if text:
                bbox = (
                    min(span["bbox"][0] for span in line),
                    min(span["bbox"][1] for span in line),
                    max(span["bbox"][2] for span in line),
                    max(span["bbox"][3] for span in line),
                )
                tail_gap = line[-1]["bbox"][0] - line[-2]["bbox"][2] if len(line) >= 2 else 0.0
                lines.append({
                    "raw_text": raw_text,
                    "text": text,
                    "tail_gap": tail_gap,     # khoảng hở trước span cuối hàng (dùng nhận diện số trang của mục lục)
                    "tail_text": line[-1]["text"],
                    "size": size,
                    "bold": bold,
                    "all_bold": all_bold,
                    "min_size": min_size,
                    "x": line[0]["x0"],
                    "y": line[0]["y"],
                    "bbox": bbox,
                    "page_index": page_index,
                    "page": page_index + 1,
                    "page_label": page_label,
                    "page_height": d["height"],
                })
        lines = _sort_page_lines_reading_order(
            lines, d["width"], (layout_boxes or {}).get(page_index + 1) or None
        )
        pages_lines.append(lines)
        for table in page_tables:
            table_items.append({
                "page_index": page_index,
                "page": page_index + 1,
                "page_label": page_label,
                "page_height": d["height"],
                **table,
            })
        if not lines and not page_tables and page.get_images():
            image_only_pages += 1

    # Phát hiện Header/Footer
    # tìm các dòng text lặp lại trên phần lớn số trang rồi gán cho repeated_texts.
    # Kết quả sẽ được dùng để lọc bỏ ở bước sau.
    # LƯU Ý: chỉ so khớp CHÍNH XÁC là chưa đủ -- nếu header/footer bị dính liền
    # với số trang trên cùng 1 dòng (do bước gộp cụm theo y ở B1 vô tình gộp
    # luôn số trang vào, ví dụ "GeoBase® 6", "GeoBase® 7"...), mỗi trang sẽ ra
    # 1 chuỗi khác nhau (số trang khác nhau) nên không khớp được theo cách so
    # sánh y hệt. Cần thêm 1 lớp so khớp phụ: bỏ số trang ở đầu/cuối dòng rồi
    # so lại theo "lõi" chung (dùng _strip_page_number).
    text_positions = {}
    normalized_positions = {}
    # page_index: số trang của trang đó (bắt đầu từ 0)
    # lines: các dòng trong trang đó
    for page_index, lines in enumerate(pages_lines):
        for line in lines:
            if not _is_header_footer_candidate(line):
                continue
            # text_positions = {'National Hydro Network, Data Model � Edition 1.0 2004-06': {2}}
            # text_positions = {'National Hydro Network, Data Model � Edition 1.0 2004-06': {2, 3, ...}}
            text_positions.setdefault(line["text"], set()).add(page_index)
            norm = _strip_page_number(line["text"])
            if norm:
                normalized_positions.setdefault(norm, set()).add(page_index)

    threshold = max(2, int(n_pages * 0.6))
    repeated_texts = {
        t for t, pages_seen in text_positions.items()
        if n_pages > 1 and len(pages_seen) >= threshold
    }
    repeated_normalized = {
        t for t, pages_seen in normalized_positions.items()
        if n_pages > 1 and len(pages_seen) >= threshold
    }

    def is_repeated_header_footer(line):
        if not _is_header_footer_candidate(line):
            return False
        text = line["text"]
        if text in repeated_texts:
            return True
        norm = _strip_page_number(text)
        return bool(norm) and norm in repeated_normalized

    """
    True nếu cả dòng CHỈ LÀ số trang đứng riêng lẻ — dùng để lọc bỏ, không
    coi là nội dung thật. Chấp nhận 2 dạng: số Ả Rập (có thể kèm dấu gạch
    trang trí 2 đầu, vd "1", "- 1 -") hoặc số La Mã hợp lệ có giá trị hợp lý
    cho số trang (≤ max_roman_value, tránh nhận nhầm từ như "mix" = 1009).
    """
    def is_page_number_line(text, max_roman_value=50):
        t = text.strip()
        if re.fullmatch(r"[\-–]?\s*\d+\s*[\-–]?", t):
            return True
        if ROMAN_PAGE_RE.fullmatch(t) and _roman_to_int(t) <= max_roman_value:
            return True
        m = PAGE_N_OF_M_RE.fullmatch(t)
        if m and 1 <= int(m.group(1)) <= int(m.group(2)):
            return True
        return False

    size_counter = Counter()    # tìm cỡ chữ xuất hiện nhiều nhất
                                # => thường Paragraph chiếm nhiều nhất trong file
                                # => body_size => để phát hiện các heading
    x_counter = Counter()   # tìm tạo độ x xuất hiện nhiều nhất => tọa độ x đó là lề trái
                            # => body_left_x => để phát hiện indent
    for lines in pages_lines:
        for line in lines:
            if not is_repeated_header_footer(line) and not is_page_number_line(line["text"]):
                size_counter[round(line["size"] * 2) / 2] += 1    # gom theo mốc 0.5 điểm: 10.0 / 10.1 / 9.9 là cùng một cỡ
                x_counter[round(line["x"])] += 1
    body_size = size_counter.most_common(1)[0][0] if size_counter else 13.0
    body_left_x = x_counter.most_common(1)[0][0] if x_counter else 0
    body_left_candidates = [
        x
        for x, count in x_counter.most_common(4)
        if count >= 2
    ] or [body_left_x]

    # lề phải của nội dung: phân vị 90 của toạ độ x phải các dòng (bỏ qua dòng ngắn cuối đoạn)
    right_xs = sorted(l["bbox"][2] for lines in pages_lines for l in lines)
    right_edge = right_xs[int(0.9 * (len(right_xs) - 1))] if right_xs else 0.0

    def classify(size, bold):
        """
        Hàm quyết định xem dòng đó là heading hay là paragraph
        Tham số:
        - size: kích cỡ của line
        - bold: boolean
        Trả về 1 tuple gồm 2 giá trị (type, level)
        """
        if size >= body_size * 1.4:
            return "heading", 1
        elif size >= body_size * 1.15:
            return "heading", 2
        return "paragraph", None

    # lề phải của từng cột chữ (trang, x làm tròn): dùng để biết một dòng có "đầy" hết bề rộng khối chữ không
    right_by_column = {}    # điền khi dùng lần đầu, lúc clean_lines đã dựng xong

    def column_right(page, x):
        if not right_by_column:
            for cl in clean_lines:
                key = (cl["page"], round(cl["x"]))
                right_by_column[key] = max(right_by_column.get(key, 0.0), cl["bbox"][2])
        return right_by_column.get((page, round(x)))

    def continues_aligned_block(prev, nxt):
        """Khối chữ nằm lệch xa lề trái chung (khung trong hình, ô bên phải...): dòng dưới thẳng hàng với dòng
        trên và dòng trên đã chạy gần hết bề rộng khối (câu tự xuống dòng) thì là cùng một đoạn, dù cả khối
        cách xa lề chuẩn. Dòng ngắn (mục danh sách, mã hàng...) kết thúc sớm nên không được nối."""
        if abs(nxt["x"] - prev["x"]) > 0.5 * body_size or nxt["page"] != prev["page"]:
            return False
        block_right = column_right(prev["page"], prev["x"]) or prev["bbox"][2]
        full_width = block_right - prev["x"]
        prev_is_full = full_width > 0 and (prev["bbox"][2] - prev["bbox"][0]) >= 0.8 * full_width
        # câu đang viết dở: dòng dưới bắt đầu bằng chữ thường (hoặc dòng trên kết thúc bằng dấu gạch nối);
        # danh sách mục dài bằng nhau nhưng mỗi mục viết hoa/mã riêng thì không bị nối
        sentence_goes_on = nxt["text"][:1].islower() or prev["text"].rstrip().endswith("-")
        return prev_is_full and sentence_goes_on

    def is_indented(x):
        """
        Xét xem một dòng có đang thụt lùi đầu dòng hay không
        """
        nearest_margin = min(body_left_candidates, key=lambda margin: abs(x - margin))
        return abs(x - nearest_margin) >= body_size * indent_threshold_factor

    # Lọc rác (header/footer, số trang, nội dung trong mục lục) + phân loại heading/paragraph
    clean_lines = []
    nav_zone = None     # vùng ngay sau tiêu đề điều hướng: {"page", "last": (trang, y) của dòng mục lục cuối cùng}
    for lines in pages_lines:
        for line in lines:
            text = line["text"]

            # Nếu text này có trong set repeated_texts hoặc text là số trang thì bỏ qua, không phân loại heading
            if not text or is_repeated_header_footer(line) or is_page_number_line(text):
                continue

            # Nếu text là nội dung trong mục lục thì bỏ qua, không phân loại heading.
            # Dòng vẫn được đọc ra nhưng không đưa vào elements; vị trí dòng mục lục cuối cùng được ghi lại để
            # biết khi nào hết mục lục (xem nav_zone và skip_after ở vòng dựng element).
            if _toc_entry_kind(line, nav_zone is not None):
                if nav_zone is not None:
                    nav_zone["last"] = (line["page"], line["y"])
                continue

            # Vùng mục lục kết thúc khi gặp dòng không phải mục lục ở trang sau dòng mục lục cuối cùng
            # (hoặc quá 1 trang sau tiêu đề mà chưa thấy dòng mục lục nào). Không đóng vùng chỉ vì gặp một câu dài,
            # vì chú thích cuối trang cũng nằm trên trang mục lục.
            if nav_zone is not None and not NAV_SECTION_HEADING_RE.match(text):
                last_page = nav_zone["last"][0] if nav_zone["last"] else nav_zone["page"] + 1
                if line["page"] > last_page:
                    nav_zone = None
            if NAV_SECTION_HEADING_RE.match(text):
                nav_zone = {"page": line["page"], "last": None}

            # etype = heading/paragraph/caption, level = số cấp của heading/None
            # do đoạn này mình có xét đoạn văn có phải là heading hay không rồi => gán etype là heading luôn
            if _looks_like_heading_start(text):
                etype, level = "heading", _infer_level_from_text(text, 1)
                # print(f"_looks_like_heading_start: {text, etype, level}")
            elif _is_single_number_heading(line, body_size):
                etype, level = "heading", 1
            elif PDF_CAPTION_RE.match(text):
                etype, level = "caption", None
            else:
                etype, level = classify(line["size"], line["bold"])
            clean_lines.append({
                "page_index": line["page_index"],
                "page": line["page"],
                "page_label": line["page_label"],
                "y": line["y"],
                "x": line["x"],
                "size": line["size"],
                "bbox": line["bbox"],
                "raw_text": line["raw_text"],
                "text": text,
                "type": etype,
                "level": level,
                "nav_zone": nav_zone if NAV_SECTION_HEADING_RE.match(text) else None,
                "source_lines": [line],
            })

    # Gộp các dòng heading liên tiếp (không có paragraph xen giữa) thành 1
    # heading hoàn chỉnh, dừng lại khi gặp dòng tự bắt đầu 1 heading mới
    # vd:
    # Chapter 1
    # Introduction
    merged_lines = []
    i = 0
    while i < len(clean_lines):
        line = clean_lines[i]
        if line["type"] != "heading":
            merged_lines.append(line)
            i += 1
            continue
        cur_heading = [line] # cur_heading roup (list): tạm giữ các dòng heading nghi ngờ cùng 1 heading
        j = i + 1
        while j < len(clean_lines):
            nxt_line = clean_lines[j]

            # so sánh trang của dòng đang xét (nxt_line) với trang của phần tử mới nhất vừa được gộp vào cur_heading
            same_page = nxt_line["page"] == cur_heading[-1]["page"]

            # nếu same_page đúng, gap = khoảng cách y giữa 2 dòng;
            # nếu sai, gap = None (không tính được, vì khác trang thì so y không có ý nghĩa gì)"
            gap = nxt_line["y"] - cur_heading[-1]["y"] if same_page else None

            # lấy cỡ chữ lớn hơn trong 2 dòng đang so sánh
            # mối quan hệ giữa "cỡ chữ" và "khoảng cách dòng hợp lý" là quan hệ tỉ lệ thuận (chữ to gấp đôi => khoảng cách hợp lý cũng gấp đôi theo)
            # vd:
            # Chapter 1 (size 16pt)
            # Introduction (size 16pt)
            # khoảng cách dòng = cỡ chữ * (hệ số dòng đơn của font * n)
                # hệ số dòng đơn thường [1.15-1.3]
                # n là cách giãn dòng:
                    # giãn dòng đơn (hệ số dòng đơn * 1), giãn 1.5 (hệ số dòng đơn * 1.5), giãn dòng đôi (hệ số dòng đơn * 2.0)
            # ngưỡng cao nhất có thể là 1.3 * 2 = 2.6 => lấy hệ số "heading_merge_gap_factor" = 3.0
            max_gap = max(cur_heading[-1]["size"], nxt_line["size"]) * heading_merge_gap_factor

            # nếu cùng trang, khoảng cách không âm (dòng sau phải nằm dưới dòng trước, đúng thứ tự đọc)
            # và không vượt quá ngưỡng cho phép
            gap_ok = same_page and gap is not None and 0 <= gap <= max_gap

            if (nxt_line["type"] == "heading" and gap_ok and not _looks_like_heading_start(nxt_line["text"])):
                cur_heading.append(nxt_line)
                j += 1
            else:
                break

        source_lines = [
            source_line
            for heading_line in cur_heading
            for source_line in heading_line["source_lines"]
        ]
        _, merged_normalized, _, merged_bbox = _combine_pdf_lines(source_lines)
        merged_lines.append({
            "page_index": cur_heading[0]["page_index"],
            "page": cur_heading[0]["page"],
            "page_label": cur_heading[0]["page_label"],
            "y": cur_heading[0]["y"],
            "x": cur_heading[0]["x"],
            "size": max(g["size"] for g in cur_heading),
            "bbox": tuple(merged_bbox),
            "raw_text": "\n".join(line["raw_text"] for line in source_lines),
            "text": merged_normalized.text,
            "type": "heading", "level": min(g["level"] for g in cur_heading),
            "nav_zone": next((g.get("nav_zone") for g in cur_heading if g.get("nav_zone")), None),
            "source_lines": source_lines,
        })
        i = j

    clean_lines = merged_lines

    # Chèn các bảng vào đúng vị trí đọc (theo trang rồi toạ độ y trên cùng của bảng)
    for item in table_items:
        bbox = item["bbox"]
        raw_text = _table_raw_text(item["raw_rows"])
        pseudo = {
            "raw_text": raw_text,
            "text": raw_text,
            "size": body_size,
            "bold": False,
            "x": bbox[0],
            "y": bbox[1],
            "bbox": tuple(bbox),
            "page_index": item["page_index"],
            "page": item["page"],
            "page_label": item["page_label"],
            "page_height": item["page_height"],
        }
        entry = {
            "page_index": item["page_index"],
            "page": item["page"],
            "page_label": item["page_label"],
            "y": bbox[1],
            "x": bbox[0],
            "size": body_size,
            "bbox": tuple(bbox),
            "raw_text": raw_text,
            "text": raw_text,
            "type": "table",
            "level": None,
            "source_lines": [pseudo],
            "raw_rows": item["raw_rows"],
            "end_page_index": item["page_index"],
            "end_bottom": bbox[3],
        }
        position = len(clean_lines)
        for k, existing in enumerate(clean_lines):
            if (existing["page_index"], existing["y"]) > (item["page_index"], bbox[1]):
                position = k
                break
        clean_lines.insert(position, entry)
    clean_lines = _merge_tables_across_pages(clean_lines)

    # Xây dựng elements cuối cùng:
        # heading cập nhật section_path, paragraph gộp theo đoạn văn hoàn chỉnh,
        # bỏ qua nội dung thuộc section điều hướng NAV_SECTION_HEADING_RE
    elements = []   # kết quả cuối cùng
    section_path = []   # đường dẫn phân cấp ngữ cảnh
    skip_nav_section = False    # dùng để lọc nội dung điều hướng bên trong mục lục, danh mục bảng biểu/hình vẽ
                                # nếu True là đang trong nội dung của mục lục, danh mục bảng biểu/hình vẽ
                                # => bỏ qua nội dung đó => không thêm nó vào elements
    skip_after = None   # (trang, y) của dòng mục lục cuối cùng; nội dung nằm sau vị trí này là thân bài, hết bỏ qua
    skip_level = None   # lưu level của heading hiện tại
                        # => nếu gặp heading tiếp theo, so sánh
                        # nếu level của heading đó <= skip_level
                        # => skip_nav_section = False
    i = 0
    while i < len(clean_lines):
        line = clean_lines[i]

        # Với mỗi heading gặp được:
            # 1. Cập nhật section_path để dùng cho các nội dung bên trong heading.
            # 2. Ghi heading đó vào elements.
            # 3. Quản lý trạng thái "có đang bỏ qua nav_section hay không".

        # Kiểm tra có phải heading hay không
        if line["type"] == "heading":
            level = _infer_level_from_text(line["text"], line["level"]) # lấy level của heading

            #  Kiểm tra có nên thoát khỏi chế độ skip không
            if skip_nav_section and level <= skip_level:
                skip_nav_section = False
            # heading nằm sau dòng mục lục cuối cùng là heading của thân bài, kể cả khi cấp thấp hơn tiêu đề mục lục
            if skip_nav_section and skip_after and (line["page"], line["y"]) > skip_after and _is_body_start_line(line, skip_after):
                skip_nav_section = False

            # Xây section_path
                # 1. giữ lại section_path có level < level hiện tại => heading cùng cấp/sâu hơn bị loại vì đã hết phạm vi
                # 2. thêm heading cha vào section_path
            section_path = [s for s in section_path if s[0] < level]
            section_path.append((level, line["text"]))

            # Thêm heading vào elements. ``section_path`` của heading chỉ chứa
            # các heading cha để giữ tương thích với schema cũ.
            heading_path = [_section_label(s[1]) for s in section_path[:-1]]
            elements.append(_build_pdf_element(
                element_type="heading",
                source_lines=line["source_lines"],
                section_path=heading_path,
                order=len(elements),
                document_version_id=resolved_document_version_id,
                parser_spec=parser_spec,
                generation_key=generation_key,
                level=level,
            ))

            # Xét heading để xem nó có phải nav_section hay không
            # => xuống else sẽ bỏ qua nội dung nav_section
            if NAV_SECTION_HEADING_RE.match(line["text"]):
                skip_nav_section = True
                skip_level = level
                skip_after = (line.get("nav_zone") or {}).get("last")
            i += 1

        # Nếu không phải là heading
        else:
            # Bỏ qua nội dung của nav_section
            if skip_nav_section:
                if line["type"] == "table" and _rows_look_like_toc(line.get("raw_rows")):
                    # mục lục bị nhận thành bảng (số trang cách xa chữ): bỏ qua, và coi đó là dòng mục lục cuối cùng
                    skip_after = (line.get("end_page_index", line["page_index"]) + 1, line.get("end_bottom", line["y"]))
                    i += 1
                    continue
                if skip_after and (line["page"], line["y"]) > skip_after and _is_body_start_line(line, skip_after):
                    skip_nav_section = False    # đã qua dòng mục lục cuối cùng và gặp thân bài: đọc bình thường
                else:
                    i += 1
                    continue
            if line["type"] == "table":
                rows = line["raw_rows"]
                elements.append(_build_pdf_element(
                    element_type="table",
                    source_lines=line["source_lines"],
                    section_path=[_section_label(s[1]) for s in section_path],
                    order=len(elements),
                    document_version_id=resolved_document_version_id,
                    parser_spec=parser_spec,
                    generation_key=generation_key,
                    preserve_newlines=True,
                    extra={
                        "raw_rows": rows,
                        "rows": [[_normalize(cell) for cell in row] for row in rows],
                    },
                ))
                i += 1
                continue
            buf = [line]    # buffer (list): lưu trữ các dòng đang nghi ngờ thuộc cùng 1 đoạn văn
                            # => dùng cho việc gộp đoạn văn

            j = i + 1       # con trỏ chạy tiếp từ i+1 => dùng để xem có thể gộp đến dòng nào
            while j < len(clean_lines):
                nxt = clean_lines[j]

                # Xét xem có thể gộp đoạn văn không:
                    # 1. dòng này và dòng trước đó có cùng 1 trang không
                        # (hạn chế: đoạn văn ngắt qua trang sẽ KHÔNG được gộp, tách thành element riêng)
                    # 2. khoảng cách giữa hai dòng có nằm trong ngưỡng cho phép không
                    # 3. dòng này không bị thụt đầu dòng (thường đoạn mới sẽ thụt lùi đầu dòng)
                same_page = nxt["page"] == buf[-1]["page"]
                line_gap = nxt["y"] - buf[-1]["y"] if same_page else None
                normal_gap = buf[-1]["size"] * line_gap_factor
                gap_ok = same_page and line_gap is not None and 0 < line_gap <= normal_gap
                cross_page_ok = (not same_page) and _paragraph_continues_next_page(
                    buf, nxt, right_edge, body_size
                )
                continues = (
                    nxt["type"] == "paragraph"
                    and (gap_ok or cross_page_ok)
                    and (not is_indented(nxt["x"]) or continues_aligned_block(buf[-1], nxt))
                )
                if continues and _is_bullet_start(nxt["text"]):
                    continues = False
                if continues and buf[0]["type"] == "caption":
                    # caption chỉ kéo sang dòng sau nếu dòng trước đã chạm lề phải
                    # (caption ngắn đứng riêng 1 dòng, đoạn văn ngay sau nó là đoạn khác)
                    continues = (
                        buf[-1]["bbox"][2] >= right_edge - 2 * body_size
                        and abs(buf[-1]["size"] - nxt["size"]) < 0.5
                    )
                if continues:
                    buf.append(nxt)
                    j += 1
                else:
                    break

            # Lưu nguyên văn từng dòng với dấu xuống dòng; normalized_text mới
            # thực hiện nối dòng/dehyphenation và giữ mapping về raw_text.
            source_lines = [
                source_line
                for paragraph_line in buf
                for source_line in paragraph_line["source_lines"]
            ]
            elements.append(_build_pdf_element(
                element_type=buf[0]["type"],
                source_lines=source_lines,
                section_path=[_section_label(s[1]) for s in section_path],
                order=len(elements),
                document_version_id=resolved_document_version_id,
                parser_spec=parser_spec,
                generation_key=generation_key,
                dehyphenate=True,
            ))
            i = j
    doc.close()
    # PDF text can contain identical overlaid glyphs at the same coordinates.
    # They produce the same source identity and must not reach the chunker twice.
    unique_elements = []
    first_by_key = {}
    for element in elements:
        previous = first_by_key.get(element["element_key"])
        if previous is not None:
            current_identity = {key: value for key, value in element.items() if key != "order"}
            previous_identity = {key: value for key, value in previous.items() if key != "order"}
            if current_identity != previous_identity:
                raise ValueError("PDF elements share an element_key but differ in content")
            continue
        element["order"] = len(unique_elements)
        unique_elements.append(element)
        first_by_key[element["element_key"]] = element
    if not unique_elements:
        raise ValueError(
            f"PDF has no extractable text elements (pages={n_pages}, "
            f"image_only_pages={image_only_pages}); a scanned PDF needs OCR first"
        )
    return unique_elements
