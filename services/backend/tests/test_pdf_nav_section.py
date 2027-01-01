"""Kiểm tra parser PDF không nuốt phần thân bài sau trang Mục lục ("Contents").

Lỗi gặp trên các báo cáo pháp lý Library of Congress (MMDocIR/doc_pdfs, ví dụ 2022666100.pdf):
sau heading "Contents", parser bật cờ bỏ qua nội dung mục lục và chỉ tắt khi gặp heading có cấp
bằng hoặc cao hơn heading "Contents". Nếu mọi heading phía sau đều có cấp thấp hơn (hoặc không có
heading nào), cờ không bao giờ tắt và cả phần thân bài bị bỏ (mất 97-99% chữ).

PDF dựng ngay trong test bằng pymupdf, không có dữ liệu thật. Văn bản chỉ dùng chữ không dấu.
Kết quả mong đợi do người viết test viết tay, không lấy từ output của parser.
"""
import sys
from pathlib import Path

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.kltn_ai.integrations.parsing.pdf_parser import extract_pdf_elements

BODY = 11
LEFT = 72
TITLE = 26
CONTENTS = 15
SUBHEAD = 12   # cỡ heading thân bài (nhỏ hơn "Contents" nên cấp heading sâu hơn)


def _body_page(doc, key, heading=None, heading_size=BODY, heading_font="helv"):
    """Trang thân bài: (tuỳ chọn) 1 heading rồi 14 dòng văn bản, mỗi dòng chứa mã `key` để dò."""
    page = doc.new_page()
    y = 90
    if heading:
        page.insert_text((LEFT, y), heading, fontsize=heading_size, fontname=heading_font)
        y += 28
    for k in range(14):
        page.insert_text((LEFT, y + 14 * k), f"noi dung {key} dong {k} cua doan van than bai dai", fontsize=BODY)
    return page


def _toc_page(doc):
    """Trang bìa riêng (tiêu đề cỡ lớn), rồi trang Mục lục riêng: 'Contents' đứng một mình trên trang như file thật."""
    cover = doc.new_page()
    cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
    page = doc.new_page()
    page.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
    entries = [("I. Gioi thieu", 1), ("II. Phuong phap", 2), ("III. Ket qua", 3), ("IV. Ket luan", 4)]
    for k, (title, no) in enumerate(entries):
        page.insert_text((LEFT, 175 + 18 * k), f"{title} " + "." * 60 + f" {no}", fontsize=BODY)
    return page


def _extract(tmp_path, build, name="t.pdf"):
    doc = fitz.open()
    build(doc)
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return extract_pdf_elements(str(path))


def _all_text(elements):
    return " ".join(e["raw_text"] for e in elements)


def test_than_bai_sau_muc_luc_khong_co_heading_van_con(tmp_path):
    """Dạng gây lỗi thật: sau Mục lục không có heading nào (hoặc chỉ có heading cấp thấp)."""
    def build(doc):
        _toc_page(doc)
        _body_page(doc, "alpha")
        _body_page(doc, "beta")

    text = _all_text(_extract(tmp_path, build))
    for key in ("alpha", "beta"):
        assert f"noi dung {key} dong 0" in text
        assert f"noi dung {key} dong 13" in text


def test_than_bai_sau_muc_luc_co_heading_cap_thap_hon_van_con(tmp_path):
    """Heading thân bài đậm cỡ 12, nhỏ hơn 'Contents' cỡ 15 nên cấp sâu hơn (đúng như file thật)."""
    def build(doc):
        _toc_page(doc)
        _body_page(doc, "alpha", heading="A. Gioi thieu", heading_size=SUBHEAD, heading_font="hebo")
        _body_page(doc, "beta")

    text = _all_text(_extract(tmp_path, build))
    for key in ("alpha", "beta"):
        assert f"noi dung {key} dong 0" in text
        assert f"noi dung {key} dong 13" in text


def test_than_bai_sau_muc_luc_co_heading_cung_cap_van_con(tmp_path):
    """Đối chứng: heading thân bài cùng cấp với 'Contents' (hiện đã chạy đúng)."""
    def build(doc):
        _toc_page(doc)
        _body_page(doc, "alpha", heading="I. Gioi thieu", heading_size=CONTENTS, heading_font="hebo")
        _body_page(doc, "beta")

    text = _all_text(_extract(tmp_path, build))
    assert "noi dung alpha dong 0" in text
    assert "noi dung beta dong 13" in text


def test_dong_muc_luc_van_bi_bo(tmp_path):
    """Sửa lỗi trên không được làm mục lục lọt vào nội dung: các dòng 'tiêu đề ..... số trang' phải bị bỏ."""
    def build(doc):
        _toc_page(doc)
        _body_page(doc, "alpha")

    elements = _extract(tmp_path, build)
    text = _all_text(elements)
    assert "Phuong phap ......" not in text
    assert "Ket luan ......" not in text
    assert "noi dung alpha dong 0" in text


def test_khong_mat_chu_trang_than_bai_khi_co_muc_luc(tmp_path):
    """Bất biến 'không mất chữ': số dòng thân bài ra khỏi parser >= 95% số dòng thân bài đưa vào (42 dòng)."""
    def build(doc):
        _toc_page(doc)
        for key in ("alpha", "beta", "gamma"):
            _body_page(doc, key)

    elements = _extract(tmp_path, build)
    expected_body_lines = 3 * 14
    body_lines_found = sum(1 for e in elements for line in e["raw_text"].split("\n") if "noi dung" in line) \
        or _all_text(elements).count("noi dung")
    assert body_lines_found >= 0.95 * expected_body_lines


# ---------------------------------------------------------------------------------------------
# Các kiểu dòng mục lục khác nhau: dấu chấm dẫn, nhiều khoảng trắng, số trang cách xa chữ (như tab).
# Dòng mục lục phải bị bỏ khỏi element, thân bài sau đó phải được đọc đầy đủ.
# ---------------------------------------------------------------------------------------------
ENTRIES = [("I. Gioi thieu", 1), ("II. Phuong phap", 2), ("III. Ket qua", 3), ("IV. Ket luan", 4)]


def _toc_page_style(doc, style):
    cover = doc.new_page()
    cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
    page = doc.new_page()
    page.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
    for k, (title, no) in enumerate(ENTRIES):
        y = 175 + 18 * k
        if style == "leader":
            page.insert_text((LEFT, y), f"{title} " + "." * 60 + f" {no}", fontsize=BODY)
        elif style == "spaces":
            page.insert_text((LEFT, y), f"{title}" + " " * 25 + f"{no}", fontsize=BODY)
        elif style == "gap":      # số trang là một span riêng, đặt sát lề phải (giống tab), cùng khối chữ với tiêu đề
            writer = fitz.TextWriter(page.rect)
            font = fitz.Font("helv")
            writer.append((LEFT, y), title, font=font, fontsize=BODY)
            writer.append((500, y), str(no), font=font, fontsize=BODY)
            writer.write_text(page)
        elif style == "middle_dot":
            page.insert_text((LEFT, y), f"{title} " + "\u00b7" * 40 + f" {no}", fontsize=BODY)
    return page


def _check_toc_style(tmp_path, style):
    def build(doc):
        _toc_page_style(doc, style)
        _body_page(doc, "alpha", heading="A. Gioi thieu", heading_size=SUBHEAD, heading_font="hebo")
        _body_page(doc, "beta")

    text = _all_text(_extract(tmp_path, build, name=f"{style}.pdf"))
    assert "noi dung alpha dong 0" in text and "noi dung beta dong 13" in text
    assert "Phuong phap" not in text and "Ket luan" not in text   # dòng mục lục không vào hệ thống


def test_muc_luc_dau_cham_dan(tmp_path):
    _check_toc_style(tmp_path, "leader")


def test_muc_luc_dau_cham_giua_dong(tmp_path):
    _check_toc_style(tmp_path, "middle_dot")


def test_muc_luc_nhieu_khoang_trang(tmp_path):
    _check_toc_style(tmp_path, "spaces")


def test_muc_luc_so_trang_cach_xa_chu(tmp_path):
    _check_toc_style(tmp_path, "gap")


def test_muc_luc_va_than_bai_cung_mot_trang(tmp_path):
    """Mục lục ngắn, thân bài bắt đầu ngay bên dưới trên cùng trang: thân bài vẫn phải được đọc."""
    def build(doc):
        cover = doc.new_page()
        cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
        page = doc.new_page()
        page.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
        for k, (title, no) in enumerate(ENTRIES):
            page.insert_text((LEFT, 120 + 16 * k), f"{title} " + "." * 60 + f" {no}", fontsize=BODY)
        for k in range(10):
            page.insert_text((LEFT, 260 + 14 * k), f"noi dung cung trang dong {k} cua doan van than bai dai", fontsize=BODY)
        _body_page(doc, "beta")

    text = _all_text(_extract(tmp_path, build))
    assert "noi dung cung trang dong 0" in text and "noi dung cung trang dong 9" in text
    assert "noi dung beta dong 13" in text
    assert "Phuong phap" not in text


def test_muc_luc_keo_dai_hai_trang(tmp_path):
    """Mục lục dài sang trang thứ hai: cả hai trang đều bị bỏ, thân bài sau đó vẫn đọc đầy đủ."""
    def build(doc):
        cover = doc.new_page()
        cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
        p1 = doc.new_page()
        p1.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
        for k in range(30):
            p1.insert_text((LEFT, 120 + 20 * k), f"Muc so {k} " + "." * 55 + f" {k + 1}", fontsize=BODY)
        p2 = doc.new_page()
        for k in range(10):
            p2.insert_text((LEFT, 90 + 20 * k), f"Muc tiep {k} " + "." * 55 + f" {k + 31}", fontsize=BODY)
        _body_page(doc, "alpha", heading="A. Gioi thieu", heading_size=SUBHEAD, heading_font="hebo")

    text = _all_text(_extract(tmp_path, build))
    assert "Muc tiep" not in text and "Muc so" not in text
    assert "noi dung alpha dong 0" in text and "noi dung alpha dong 13" in text


def test_danh_muc_hinh_ve_sau_muc_luc_cung_bi_bo(tmp_path):
    """Hai mục điều hướng liên tiếp (Contents rồi List of figures): cả hai bị bỏ, thân bài vẫn đọc."""
    def build(doc):
        cover = doc.new_page()
        cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
        p1 = doc.new_page()
        p1.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
        for k, (title, no) in enumerate(ENTRIES):
            p1.insert_text((LEFT, 130 + 18 * k), f"{title} " + "." * 60 + f" {no}", fontsize=BODY)
        p2 = doc.new_page()
        p2.insert_text((LEFT, 90), "LIST OF FIGURES", fontsize=CONTENTS, fontname="hebo")
        for k in range(4):
            p2.insert_text((LEFT, 130 + 18 * k), f"Hinh {k + 1} " + "." * 60 + f" {k + 5}", fontsize=BODY)
        _body_page(doc, "alpha", heading="A. Gioi thieu", heading_size=SUBHEAD, heading_font="hebo")

    text = _all_text(_extract(tmp_path, build))
    assert "Hinh 1" not in text and "Phuong phap" not in text
    assert "noi dung alpha dong 0" in text and "noi dung alpha dong 13" in text


def test_than_bai_toan_dong_ngan_khong_heading_sau_muc_luc(tmp_path):
    """Sau Mục lục là trang toàn dòng ngắn (< 8 từ), không heading, không số trang: không được mất dòng nào."""
    def build(doc):
        _toc_page(doc)
        page = doc.new_page()
        for k in range(20):
            page.insert_text((LEFT, 90 + 14 * k), f"muc ngan zeta k{k} xong", fontsize=BODY)

    text = _all_text(_extract(tmp_path, build))
    for k in range(20):
        assert f"muc ngan zeta k{k} xong" in text


def _toc_two_pages_unrecognised(doc):
    """Mục lục 2 trang: trang 1 có chấm dẫn; trang 2 là dòng chỉ cách 1 dấu cách trước số trang (không nhận ra)."""
    cover = doc.new_page()
    cover.insert_text((LEFT, 200), "Report title", fontsize=TITLE, fontname="hebo")
    p1 = doc.new_page()
    p1.insert_text((LEFT, 90), "Contents", fontsize=CONTENTS, fontname="hebo")
    for k in range(30):
        p1.insert_text((LEFT, 120 + 20 * k), f"Muc so {k} " + "." * 55 + f" {k + 1}", fontsize=BODY)
    p2 = doc.new_page()
    for k in range(10):
        p2.insert_text((LEFT, 90 + 20 * k), f"Muc tiep {k} {k + 31}", fontsize=BODY)


def test_muc_luc_hai_trang_trang_sau_khong_nhan_ra_co_heading(tmp_path):
    def build(doc):
        _toc_two_pages_unrecognised(doc)
        _body_page(doc, "alpha", heading="A. Gioi thieu", heading_size=SUBHEAD, heading_font="hebo")

    text = _all_text(_extract(tmp_path, build))
    assert "Muc tiep" not in text and "Muc so" not in text
    assert "noi dung alpha dong 0" in text and "noi dung alpha dong 13" in text


def test_muc_luc_hai_trang_trang_sau_khong_nhan_ra_khong_heading(tmp_path):
    def build(doc):
        _toc_two_pages_unrecognised(doc)
        _body_page(doc, "alpha")

    text = _all_text(_extract(tmp_path, build))
    assert "Muc so" not in text
    assert "noi dung alpha dong 0" in text and "noi dung alpha dong 13" in text
    print("MUC TIEP LOT:", "Muc tiep" in text)


def test_span_trung_chu_trung_toa_do_chi_giu_mot(tmp_path):
    """Chữ trắng đổ bóng chồng đúng lên chữ thật (cùng chữ, cùng tọa độ): chỉ đọc một lần."""
    def build(doc):
        page = doc.new_page()
        for color in ((1, 1, 1), (0, 0, 0)):
            page.insert_text((LEFT, 100), "Tieu de bi lap hai lan", fontsize=16, fontname="hebo", color=color)
        page.insert_text((LEFT, 140), "Mot dong khac binh thuong de doc", fontsize=BODY)

    text = _all_text(_extract(tmp_path, build))
    assert text.count("Tieu de bi lap hai lan") == 1
    assert "Mot dong khac binh thuong de doc" in text
