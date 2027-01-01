"""Kiểm tra parser PDF ở các điểm dễ sai: số thập phân bị nhận nhầm thành heading, khoảng trắng giữa
các span, PDF scan không có chữ, caption, gạch đầu dòng và số thứ tự trong breadcrumb.

Mọi file PDF được dựng ngay trong test bằng pymupdf (insert_text), nên không có file nhị phân trong repo
và không dính dữ liệu thật. Văn bản chỉ dùng chữ không dấu vì font mặc định của pymupdf không có tiếng Việt.
Kết quả mong đợi do người viết test viết tay, không lấy từ output của parser.
"""
import sys
from pathlib import Path

import pymupdf as fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.kltn_ai.integrations.parsing.pdf_parser import (
    _section_label,
    extract_pdf_elements,
)

BODY = 11
LEFT = 72


def _filler(page, y0, n=12):
    """Chèn n dòng thân bài cỡ BODY để cỡ chữ phổ biến nhất của file là BODY."""
    for k in range(n):
        page.insert_text((LEFT, y0 + 14 * k), f"noi dung than bai so {k} cua doan van dai", fontsize=BODY)
    return y0 + 14 * n


def _make_pdf(tmp_path, build, name="t.pdf"):
    doc = fitz.open()
    page = doc.new_page()
    _filler(page, 600, 12)   # phần thân bài ở cuối trang, phần test ở nửa trên
    build(page)
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return str(path)


def _texts(elements, etype=None):
    return [e["text"] for e in elements if etype is None or e["type"] == etype]


def test_so_thap_phan_khong_thanh_heading(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "1.1 Gioi thieu", fontsize=BODY)
        page.insert_text((LEFT, 114), "ket qua do duoc la", fontsize=BODY)
        page.insert_text((LEFT, 128), "0.85 0.90 0.95", fontsize=BODY)
        page.insert_text((LEFT, 300), "12.12.2025", fontsize=BODY)
        page.insert_text((LEFT, 400), "1.2", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    headings = _texts(elements, "heading")
    assert headings == ["1.1 Gioi thieu"]
    assert "0.85 0.90 0.95" in " ".join(_texts(elements, "paragraph"))
    assert "12.12.2025" in " ".join(_texts(elements, "paragraph"))


def test_dong_so_thap_phan_dai_va_ket_thuc_bang_dau_phay_khong_la_heading(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "2.5 lan so voi truoc day, theo so lieu cua ba nam gan nhat da duoc cong bo", fontsize=BODY)
        page.insert_text((LEFT, 300), "3.2 Phuong phap nghien cuu,", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert _texts(elements, "heading") == []


def test_so_thu_tu_bi_bo_khoi_breadcrumb_nhung_giu_trong_heading(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "Chapter 1. OVERVIEW", fontsize=BODY * 1.5)
        page.insert_text((LEFT, 160), "1.1 Muc tieu", fontsize=BODY)
        page.insert_text((LEFT, 200), "doan van trong muc tieu", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    heading_texts = _texts(elements, "heading")
    assert "Chapter 1. OVERVIEW" in heading_texts and "1.1 Muc tieu" in heading_texts
    para = [e for e in elements if e["text"] == "doan van trong muc tieu"][0]
    assert para["section_path"] == ["OVERVIEW", "Muc tieu"]
    h11 = [e for e in elements if e["text"] == "1.1 Muc tieu"][0]
    assert h11["section_path"] == ["OVERVIEW"]
    assert h11["level"] == 2


@pytest.mark.parametrize("raw,expected", [
    ("3.2.1 Du lieu", "Du lieu"),
    ("Chapter 1. OVERVIEW", "OVERVIEW"),
    ("Chapter 2: Methods", "Methods"),
    ("Part 3", "Part 3"),          # bỏ số xong còn rỗng thì giữ nguyên
    ("Tong ket", "Tong ket"),
])
def test_section_label(raw, expected):
    assert _section_label(raw) == expected


def test_span_lien_nhau_khong_bi_chen_khoang_trang(tmp_path):
    def build(page):
        width = fitz.get_text_length("Hel", fontname="helv", fontsize=BODY)
        page.insert_text((LEFT, 100), "Hel", fontsize=BODY)
        page.insert_text((LEFT + width, 100), "lo", fontsize=BODY)           # liền nhau -> "Hello"
        w2 = fitz.get_text_length("Hello", fontname="helv", fontsize=BODY)
        page.insert_text((LEFT + w2 + 6, 100), "world", fontsize=BODY)       # có khoảng hở -> có dấu cách

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert any(e["text"] == "Hello world" for e in elements)


def test_pdf_khong_co_chu_bao_loi(tmp_path):
    doc = fitz.open()
    doc.new_page()
    path = tmp_path / "blank.pdf"
    doc.save(str(path))
    doc.close()
    with pytest.raises(ValueError, match="no extractable text"):
        extract_pdf_elements(str(path))


def test_pdf_scan_chi_co_anh_bao_loi_va_dem_trang_anh(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pix.clear_with(200)
    page.insert_image(fitz.Rect(50, 50, 150, 150), pixmap=pix)
    path = tmp_path / "scan.pdf"
    doc.save(str(path))
    doc.close()
    with pytest.raises(ValueError, match=r"image_only_pages=1"):
        extract_pdf_elements(str(path))


def test_pdf_co_trang_anh_xen_trang_chu_van_tra_ve_phan_tu(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((LEFT, 100), "doan van co chu", fontsize=BODY)
    page2 = doc.new_page()
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pix.clear_with(200)
    page2.insert_image(fitz.Rect(50, 50, 150, 150), pixmap=pix)
    path = tmp_path / "mixed.pdf"
    doc.save(str(path))
    doc.close()
    assert _texts(extract_pdf_elements(str(path))) == ["doan van co chu"]


def test_caption_nhan_dien_va_khong_nuot_dong_ke_tiep(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "Table 3: Mo ta du lieu", fontsize=BODY)
        page.insert_text((LEFT, 114), "dong van ban ngay sau caption", fontsize=BODY)
        page.insert_text((LEFT, 300), "Table 2 cho thay ket qua tot", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert _texts(elements, "caption") == ["Table 3: Mo ta du lieu"]
    assert "dong van ban ngay sau caption" in _texts(elements, "paragraph")
    assert "Table 2 cho thay ket qua tot" in _texts(elements, "paragraph")


def test_moi_gach_dau_dong_la_mot_phan_tu(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "- alpha mot", fontsize=BODY)
        page.insert_text((LEFT, 114), "- beta hai", fontsize=BODY)
        page.insert_text((LEFT, 128), "o gamma ba", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    paragraphs = _texts(elements, "paragraph")
    assert "- alpha mot" in paragraphs
    assert "- beta hai" in paragraphs
    assert "o gamma ba" in paragraphs


def test_khong_mat_chu(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "1.1 Muc tieu", fontsize=BODY)
        page.insert_text((LEFT, 130), "Table 1: Ten bang", fontsize=BODY)
        page.insert_text((LEFT, 200), "- gach dau dong", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    joined = " ".join(e["text"] for e in elements)
    for piece in ["1.1 Muc tieu", "Table 1: Ten bang", "- gach dau dong"]:
        assert piece in joined


# --- chỉ số trên / dưới ---------------------------------------------------

def _chu_so(page, x, y, base, script, kind):
    """Chèn chữ chính `base` rồi chỉ số `script` nhỏ hơn, lệch xuống ('_') hoặc lên ('^')."""
    page.insert_text((x, y), base, fontsize=BODY)
    w = fitz.get_text_length(base, fontname="helv", fontsize=BODY)
    dy = 3 if kind == "_" else -4
    page.insert_text((x + w, y + dy), script, fontsize=7)
    return x + w + fitz.get_text_length(script, fontname="helv", fontsize=7)


def test_chi_so_duoi_ghi_dang_gach_duoi(tmp_path):
    def build(page):
        x = _chu_so(page, LEFT, 100, "x", "i", "_")
        page.insert_text((x + 3, 100), "la gia tri", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert any(e["text"] == "x_i la gia tri" for e in elements)


def test_chi_so_duoi_nhieu_ky_tu_co_ngoac_nhon(tmp_path):
    def build(page):
        _chu_so(page, LEFT, 100, "x", "i+1", "_")

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert any(e["text"] == "x_{i+1}" for e in elements)


def test_chi_so_tren_ghi_dang_mu(tmp_path):
    def build(page):
        _chu_so(page, LEFT, 100, "x", "2", "^")

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert any(e["text"] == "x^2" for e in elements)


def test_chi_so_khong_tach_thanh_hang_rieng(tmp_path):
    def build(page):
        _chu_so(page, LEFT, 100, "x", "i", "_")

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    texts = [e["text"] for e in elements]
    assert "i" not in texts and "x" not in texts


def test_chu_nho_khong_lech_duong_co_so_khong_phai_chi_so(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "chu lon", fontsize=BODY)
        w = fitz.get_text_length("chu lon ", fontname="helv", fontsize=BODY)
        page.insert_text((LEFT + w, 100), "chu nho", fontsize=7)   # cùng đường cơ sở

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    joined = " ".join(e["text"] for e in elements)
    assert "_" not in joined and "^" not in joined


def test_gach_dau_dong_tach_khoi_chu_theo_sau(tmp_path):
    def build(page):
        page.insert_text((LEFT, 100), "-", fontsize=BODY)
        page.insert_text((LEFT + 12, 100), "muc mot", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert any(e["text"] == "- muc mot" for e in elements)


# --- bảng -----------------------------------------------------------------

def _ve_bang(page, x0, y0, rows, col_w=90, row_h=24):
    """Vẽ bảng có đường kẻ (find_tables cần đường kẻ) và ghi chữ vào từng ô."""
    n_cols = len(rows[0])
    for r in range(len(rows) + 1):
        page.draw_line((x0, y0 + r * row_h), (x0 + n_cols * col_w, y0 + r * row_h))
    for c in range(n_cols + 1):
        page.draw_line((x0 + c * col_w, y0), (x0 + c * col_w, y0 + len(rows) * row_h))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text:
                page.insert_text((x0 + c * col_w + 5, y0 + r * row_h + 16), text, fontsize=BODY)


def test_bang_co_duong_ke_thanh_element_table(tmp_path):
    def build(page):
        page.insert_text((LEFT, 80), "doan van truoc bang", fontsize=BODY)
        _ve_bang(page, LEFT, 120, [["Ten", "Gia tri"], ["alpha", "1.5"], ["beta", "2.5"]])
        page.insert_text((LEFT, 260), "doan van sau bang", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    tables = [e for e in elements if e["type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["raw_rows"] == [["Ten", "Gia tri"], ["alpha", "1.5"], ["beta", "2.5"]]
    assert tables[0]["rows"] == tables[0]["raw_rows"]
    assert tables[0]["raw_text"] == "Ten\tGia tri\nalpha\t1.5\nbeta\t2.5"
    # chữ trong bảng không bị lặp trong đoạn văn, và bảng nằm giữa hai đoạn văn
    kinds = [e["type"] for e in elements]
    idx = kinds.index("table")
    assert elements[idx - 1]["text"] == "doan van truoc bang"
    assert elements[idx + 1]["text"] == "doan van sau bang"
    assert not any("alpha" in e["text"] for e in elements if e["type"] != "table")


def test_bang_trong_mot_o_gop_khong_lam_vo_hang(tmp_path):
    def build(page):
        _ve_bang(page, LEFT, 120, [["Cot A", "", "Cot C"], ["x", "y", "z"]])

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    table = [e for e in elements if e["type"] == "table"][0]
    assert table["raw_rows"][1] == ["x", "y", "z"]
    assert "Cot A" in table["raw_rows"][0] and "Cot C" in table["raw_rows"][0]


def test_bang_khong_co_chu_khong_tao_element(tmp_path):
    def build(page):
        _ve_bang(page, LEFT, 120, [["", ""], ["", ""]])

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert [e for e in elements if e["type"] == "table"] == []


def test_bang_khong_lam_mat_chu(tmp_path):
    def build(page):
        page.insert_text((LEFT, 80), "truoc", fontsize=BODY)
        _ve_bang(page, LEFT, 120, [["a1", "b1"], ["a2", "b2"]])
        page.insert_text((LEFT, 260), "sau", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    words = " ".join(e["text"] for e in elements).split()
    for w in ["truoc", "a1", "b1", "a2", "b2", "sau"]:
        assert w in words


# --- đoạn văn / bảng bị ngắt qua trang --------------------------------------

DONG_DAI = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut"


def _pdf_hai_trang(tmp_path, build1, build2):
    doc = fitz.open()
    build1(doc.new_page())
    build2(doc.new_page())
    path = tmp_path / "hai_trang.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


def _dong_dai(page, y_dau, so_dong, dong_cuoi=None):
    for k in range(so_dong):
        text = DONG_DAI if k < so_dong - 1 or dong_cuoi is None else dong_cuoi
        page.insert_text((LEFT, y_dau + 16 * k), text, fontsize=BODY)


def test_doan_van_ngat_qua_trang_duoc_noi(tmp_path):
    def trang1(page):
        _dong_dai(page, 600, 12, dong_cuoi=DONG_DAI + " va")   # không kết thúc câu

    def trang2(page):
        page.insert_text((LEFT, 72), "tiep tuc cua doan van.", fontsize=BODY)

    elements = extract_pdf_elements(_pdf_hai_trang(tmp_path, trang1, trang2))
    paragraphs = [e for e in elements if e["type"] == "paragraph"]
    assert len(paragraphs) == 1
    assert paragraphs[0]["text"].endswith("va tiep tuc cua doan van.")


def test_doan_van_ket_thuc_cau_o_cuoi_trang_khong_bi_noi(tmp_path):
    def trang1(page):
        _dong_dai(page, 600, 12, dong_cuoi=DONG_DAI + " het cau.")

    def trang2(page):
        page.insert_text((LEFT, 72), "doan van moi o trang sau", fontsize=BODY)

    elements = extract_pdf_elements(_pdf_hai_trang(tmp_path, trang1, trang2))
    assert len([e for e in elements if e["type"] == "paragraph"]) == 2


def test_bang_ngat_qua_trang_duoc_noi_va_bo_hang_tieu_de_lap(tmp_path):
    def trang1(page):
        _ve_bang(page, LEFT, 680, [["Ten", "Gia tri"], ["a", "1"], ["b", "2"]])

    def trang2(page):
        _ve_bang(page, LEFT, 72, [["Ten", "Gia tri"], ["c", "3"]])

    elements = extract_pdf_elements(_pdf_hai_trang(tmp_path, trang1, trang2))
    tables = [e for e in elements if e["type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["raw_rows"] == [["Ten", "Gia tri"], ["a", "1"], ["b", "2"], ["c", "3"]]
    assert tables[0]["raw_text"] == "Ten\tGia tri\na\t1\nb\t2\nc\t3"


def test_hai_bang_khac_nhau_co_chu_o_giua_khong_bi_noi(tmp_path):
    def trang1(page):
        _ve_bang(page, LEFT, 680, [["Ten", "Gia tri"], ["a", "1"], ["b", "2"]])

    def trang2(page):
        page.insert_text((LEFT, 60), "Table 2: bang khac", fontsize=BODY)
        _ve_bang(page, LEFT, 72, [["Cot", "Dem"], ["c", "3"]])

    elements = extract_pdf_elements(_pdf_hai_trang(tmp_path, trang1, trang2))
    assert len([e for e in elements if e["type"] == "table"]) == 2


def test_hai_bang_khac_rong_khong_bi_noi(tmp_path):
    def trang1(page):
        _ve_bang(page, LEFT, 680, [["Ten", "Gia tri"], ["a", "1"], ["b", "2"]])

    def trang2(page):
        _ve_bang(page, LEFT + 60, 72, [["Cot", "Dem"], ["c", "3"]])   # lệch lề

    elements = extract_pdf_elements(_pdf_hai_trang(tmp_path, trang1, trang2))
    assert len([e for e in elements if e["type"] == "table"]) == 2


# --- bảng không có đường kẻ -------------------------------------------------

def _bang_khong_vien(page, x0, y0, rows, col_w=120, row_h=16):
    """Ghi chữ theo hàng/cột nhưng KHÔNG vẽ đường kẻ."""
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if text:
                page.insert_text((x0 + c * col_w, y0 + r * row_h), text, fontsize=BODY)


def test_bang_khong_vien_duoc_nhan_ra(tmp_path):
    def build(page):
        page.insert_text((LEFT, 80), "doan van truoc bang", fontsize=BODY)
        _bang_khong_vien(page, LEFT, 120, [["Ten", "Gia tri", "Ghi chu"], ["alpha", "1.5", "tot"], ["beta", "2.5", "kha"], ["gamma", "3.5", "xau"]])
        page.insert_text((LEFT, 300), "doan van sau bang", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    tables = [e for e in elements if e["type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["raw_rows"] == [
        ["Ten", "Gia tri", "Ghi chu"], ["alpha", "1.5", "tot"], ["beta", "2.5", "kha"], ["gamma", "3.5", "xau"],
    ]
    assert not any("alpha" in e["text"] for e in elements if e["type"] != "table")
    kinds = [e["type"] for e in elements]
    idx = kinds.index("table")
    assert elements[idx - 1]["text"] == "doan van truoc bang"
    assert elements[idx + 1]["text"] == "doan van sau bang"


def test_o_xuong_hang_trong_bang_khong_vien_duoc_noi_vao_o(tmp_path):
    def build(page):
        _bang_khong_vien(page, LEFT, 120, [["a", "mo ta mot"], ["b", "mo ta hai"]])
        page.insert_text((LEFT + 120, 120 + 32), "tiep theo cua mo ta hai", fontsize=BODY)   # dòng xuống hàng
        _bang_khong_vien(page, LEFT, 120 + 48, [["c", "mo ta ba"]])

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    table = [e for e in elements if e["type"] == "table"][0]
    assert table["raw_rows"] == [
        ["a", "mo ta mot"],
        ["b", "mo ta hai tiep theo cua mo ta hai"],
        ["c", "mo ta ba"],
    ]


def test_hai_hang_thang_cot_khong_du_ba_hang_khong_la_bang(tmp_path):
    def build(page):
        _bang_khong_vien(page, LEFT, 120, [["Ten", "Gia tri"], ["alpha", "1.5"]])

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert [e for e in elements if e["type"] == "table"] == []


def test_van_xuoi_khong_bi_nhan_thanh_bang(tmp_path):
    def build(page):
        for k in range(5):
            page.insert_text((LEFT, 100 + 14 * k), "day la mot cau van xuoi binh thuong khong co cot nao het", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert [e for e in elements if e["type"] == "table"] == []


def test_dong_muc_luc_khong_bi_nhan_thanh_bang(tmp_path):
    def build(page):
        for k in range(5):
            page.insert_text((LEFT, 100 + 16 * k), f"1.{k + 1} Muc so {k}", fontsize=BODY)
            page.insert_text((LEFT + 300, 100 + 16 * k), f"............ {k + 3}", fontsize=BODY)

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    assert [e for e in elements if e["type"] == "table"] == []


def test_bang_khong_vien_khong_lam_mat_chu(tmp_path):
    def build(page):
        _bang_khong_vien(page, LEFT, 120, [["a1", "b1"], ["a2", "b2"], ["a3", "b3"]])

    elements = extract_pdf_elements(_make_pdf(tmp_path, build))
    words = " ".join(e["text"] for e in elements).split()
    for w in ["a1", "b1", "a2", "b2", "a3", "b3"]:
        assert w in words


# --- Bảng không viền giả: văn xuôi hai cột không được nhận thành bảng ---

def _two_column_prose_pdf(tmp_path):
    """Hai cột văn xuôi, mỗi cột là một khối chữ riêng (như bài báo thật): dòng cột trái và cột phải thẳng hàng."""
    doc = fitz.open()
    page = doc.new_page()
    left = ("the extractor tends to ignore the first loss because it is relatively large and therefore we give it "
            "a bigger weight in the combined objective used for training and we also reduce the batch size to "
            "eight for stability during the long final stage of the whole procedure")
    right = ("the abstracter reads the whole article and produces a summary that is shorter than the source while "
             "keeping the main points of the original text intact for later evaluation by the human judges who "
             "compare every candidate summary against the reference one by one")
    page.insert_textbox(fitz.Rect(72, 90, 280, 330), left, fontsize=10)
    page.insert_textbox(fitz.Rect(320, 90, 528, 330), right, fontsize=10)
    path = tmp_path / "hai_cot.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


def test_van_xuoi_hai_cot_khong_thanh_bang(tmp_path):
    elements = extract_pdf_elements(_two_column_prose_pdf(tmp_path))
    assert not [e for e in elements if e["type"] == "table"]
    text = " ".join(e["raw_text"] for e in elements)
    assert "extractor tends to ignore" in text and "abstracter reads the whole article" in text
    # cột trái đọc hết rồi mới sang cột phải: câu không bị xé xen kẽ
    assert text.index("whole procedure") < text.index("abstracter reads")


# --- Cỡ chữ thân bài đếm theo mốc, khối chữ lệch lề ---

def test_co_chu_than_bai_gom_theo_moc_khong_bi_chu_trong_hinh_thang(tmp_path):
    """Chữ thân bài có cỡ lẻ (10.0/10.1/9.9) tách thành nhiều mốc; chữ trong hình cỡ 7.5 đồng nhất không được thắng."""
    doc = fitz.open()
    for sz, n in ((7.5, 60), (10.0, 24), (10.1, 24), (9.9, 24)):
        page = doc.new_page()
        for k in range(n):
            page.insert_text((72, 60 + 11 * k), f"dong chu {sz} so {k} noi dung van ban thuong", fontsize=sz)
    path = tmp_path / "co_chu.pdf"
    doc.save(str(path))
    doc.close()
    elements = extract_pdf_elements(str(path))
    assert not [e for e in elements if e["type"] == "heading"]


def _body_margin_pages(doc, lines=24):
    """Bốn trang thân bài bắt đầu ở bốn lề trái khác nhau (72, 90, 100, 110): một vị trí x khác (330) không lọt top-4 lề."""
    for x0 in (72, 90, 100, 110):
        page = doc.new_page()
        for k in range(lines):
            page.insert_text((x0, 60 + 12 * k), f"van ban than bai dong {k} cua tai lieu mau", fontsize=10)


def test_khoi_chu_lech_le_cau_xuong_dong_thanh_mot_doan(tmp_path):
    doc = fitz.open()
    _body_margin_pages(doc)
    page = doc.new_page()
    box = ("The person in the image is Jensen Huang, the CEO and co-founder of NVIDIA. He is holding and "
           "presenting a product from NVIDIA, likely a graphics processing unit (GPU).")
    page.insert_textbox(fitz.Rect(330, 100, 480, 220), box, fontsize=10)
    path = tmp_path / "khung_lech.pdf"
    doc.save(str(path))
    doc.close()
    elements = extract_pdf_elements(str(path))
    hit = [e for e in elements if "Jensen Huang" in e["raw_text"]]
    assert len(hit) == 1 and "processing unit (GPU)" in hit[0]["raw_text"]


def test_danh_sach_muc_ngan_lech_le_khong_bi_dinh_thanh_mot_doan(tmp_path):
    doc = fitz.open()
    _body_margin_pages(doc)
    page = doc.new_page()
    for k, item in enumerate(["ZW1011 tray 40MM", "ZW1013 tray 44MM", "ZW1005 cradle", "ZW1017 OEM kit"]):
        page.insert_text((330, 100 + 12 * k), item, fontsize=10)
    path = tmp_path / "danh_sach.pdf"
    doc.save(str(path))
    doc.close()
    elements = extract_pdf_elements(str(path))
    assert not [e for e in elements if "ZW1011" in e["raw_text"] and "ZW1013" in e["raw_text"]]


# ---------- heading đánh số bằng số đơn ("4 Experiments") ----------

def _headings(elements):
    return [e["raw_text"] for e in elements if e["type"] == "heading"]


def _single_number_pdf(tmp_path, draw):
    def build(page):
        draw(page)
        page.insert_text((LEFT, 130), "doan van ngay duoi tieu de de kiem tra tach dong", fontsize=BODY)
    return _make_pdf(tmp_path, build)


@pytest.mark.parametrize("font,size", [("hebo", 12), ("hebo", BODY), ("helv", 12.5)])
def test_heading_so_don_in_dam_hoac_to_hon_than_bai_duoc_nhan(tmp_path, font, size):
    path = _single_number_pdf(tmp_path, lambda p: p.insert_text((LEFT, 100), "4 Experiments", fontsize=size, fontname=font))
    elements = extract_pdf_elements(path)
    assert "4 Experiments" in _headings(elements)
    assert not any(e["type"] == "paragraph" and e["raw_text"].startswith("4 Experiments") for e in elements)


def test_heading_so_don_dai_va_ket_thuc_bang_hai_cham(tmp_path):
    title = "3 Ket qua thuc nghiem tren ba tap du lieu khac nhau cua nhom:"
    path = _single_number_pdf(tmp_path, lambda p: p.insert_text((LEFT, 100), title, fontsize=12, fontname="hebo"))
    assert title in _headings(extract_pdf_elements(path))


def test_cau_van_bat_dau_bang_so_cung_co_chu_than_bai_khong_la_heading(tmp_path):
    path = _single_number_pdf(
        tmp_path, lambda p: p.insert_text((LEFT, 100), "5 sinh vien tham gia khao sat nay", fontsize=BODY))
    assert not any(h.startswith("5 sinh vien") for h in _headings(extract_pdf_elements(path)))


def test_chi_so_dau_dong_in_dam_con_ca_dong_in_thuong_khong_la_heading(tmp_path):
    def draw(page):
        page.insert_text((LEFT, 100), "5", fontsize=BODY, fontname="hebo")
        page.insert_text((LEFT + 10, 100), "students took part in the survey", fontsize=BODY)
    elements = extract_pdf_elements(_single_number_pdf(tmp_path, draw))
    assert not any(h.startswith("5 ") for h in _headings(elements))


def test_dong_in_dam_ket_thuc_bang_dau_cham_khong_la_heading_so_don(tmp_path):
    path = _single_number_pdf(
        tmp_path, lambda p: p.insert_text((LEFT, 100), "7 Day la mot cau van in dam.", fontsize=12, fontname="hebo"))
    assert not any(h.startswith("7 Day la") for h in _headings(extract_pdf_elements(path)))


def test_so_don_theo_sau_la_chu_so_hoac_phan_tram_khong_la_heading():
    from src.kltn_ai.integrations.parsing.pdf_parser import _is_single_number_heading
    big = {"all_bold": True, "min_size": 14}
    for text in ("5 % tang so voi nam truoc", "10 2000 muc tieu", "3.5 ty dong"):
        assert not _is_single_number_heading({"text": text, **big}, 11), text
    for text in ("4 Experiments", "1\tGioi thieu", "2 (Phan mo dau)", "6 \u201cPrompt\u201d design"):
        assert _is_single_number_heading({"text": text, **big}, 11), text


def _pdf_footer_trang(tmp_path, footers, name="footer.pdf"):
    """Mỗi trang có thân bài + 1 dòng footer riêng (footers[i] là chữ footer của trang i)."""
    doc = fitz.open()
    for i, footer in enumerate(footers):
        page = doc.new_page()
        for k in range(12):
            page.insert_text((LEFT, 100 + 14 * k), f"noi dung than bai trang {i} dong {k} cua doan van", fontsize=BODY)
        page.insert_text((LEFT, 780), footer, fontsize=9)
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return str(path)


@pytest.mark.parametrize("mau", ["Page {n} of 3", "Trang {n}/3", "{n} / 3", "{n} of 3", "page {n} of 3"])
def test_footer_so_trang_kem_tong_so_trang_bi_loc(tmp_path, mau):
    path = _pdf_footer_trang(tmp_path, [mau.format(n=i + 1) for i in range(3)])
    texts = [e["raw_text"] for e in extract_pdf_elements(path)]
    assert texts, "phai con noi dung than bai"
    assert not any(" of 3" in t or "/3" in t or "/ 3" in t or t.lower().startswith(("page", "trang")) for t in texts)
    assert all("than bai" in t for t in texts)


def test_cau_van_nhac_den_trang_khong_bi_loc(tmp_path):
    # Dòng có thêm chữ khác ngoài "số trang / tổng số trang" là nội dung thật, không được lọc.
    footers = ["see page 3 of the report", "Page 9 of 3", "Page 2 of 3"]
    path = _pdf_footer_trang(tmp_path, footers)
    text = " ".join(e["raw_text"] for e in extract_pdf_elements(path))
    assert "see page 3 of the report" in text      # câu có chữ khác: giữ
    assert "Page 9 of 3" in text                   # số trang lớn hơn tổng: không phải số trang, giữ
    assert "Page 2 of 3" not in text
