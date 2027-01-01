"""In ra màn hình kết quả parser PDF cho MỘT tài liệu, để soát nhanh có bị mất chữ không.

Chỉ đọc file PDF đầu vào. Mặc định chỉ in ra màn hình; thêm --out để ghi toàn bộ nội dung đã parse ra file .txt
(mỗi element một khối, có loại, trang, mục chứa nó). In:
  1. Số element theo loại.
  2. Số từ của parser so với số từ thô (PyMuPDF get_text) trên toàn tài liệu.
  3. Bảng theo từng trang: số từ thô, số từ parser ra, tỷ lệ; đánh dấu trang mất chữ (< 50%).
  4. Một số element đầu tiên (để xem heading/mục lục).

Ví dụ (Windows, tại thư mục gốc của repo, trong .venv-research):
    python scripts\\in_ket_qua_pdf.py --file "C:\\duong-dan\\2022666100.pdf"
Thêm --elements 30 để in 30 element đầu thay vì 12.
Thêm --out "C:\\duong-dan\\ketqua.txt" để ghi toàn bộ nội dung đã parse ra file (nên để ngoài repo).

Lưu ý: dùng cho PDF công khai (MMDocIR) hoặc file của chính mình; báo cáo sinh viên là dữ liệu riêng tư,
không dán kết quả ra ngoài.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "services" / "backend"))
sys.dont_write_bytecode = True

WORD_RE = re.compile(r"\w+")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--file", required=True, help="tài liệu .pdf")
    parser.add_argument("--elements", type=int, default=12, help="số element đầu cần in (mặc định 12)")
    parser.add_argument("--out", help="ghi toàn bộ nội dung đã parse ra file .txt này (nên để ngoài repo)")
    args = parser.parse_args()

    import pymupdf
    from src.kltn_ai.integrations.parsing.pdf_parser import extract_pdf_elements

    path = Path(args.file)
    doc = pymupdf.open(str(path))
    raw_by_page = [len(WORD_RE.findall(page.get_text())) for page in doc]
    n_pages = len(doc)
    doc.close()

    elements = extract_pdf_elements(str(path))
    counts = Counter(e["type"] for e in elements)
    parsed_by_page = defaultdict(int)
    for e in elements:
        try:
            page_no = int(e.get("page"))
        except (TypeError, ValueError):
            continue
        parsed_by_page[page_no] += len(WORD_RE.findall(e["raw_text"]))

    raw_total = sum(raw_by_page)
    parsed_total = sum(len(WORD_RE.findall(e["raw_text"])) for e in elements)
    print(f"Tài liệu: {path.name} | {n_pages} trang")
    print("Element: " + str(len(elements)) + " | " + " | ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    ratio = parsed_total / raw_total if raw_total else float("nan")
    print(f"Số từ: thô {raw_total} | parser {parsed_total} | tỷ lệ {ratio:.1%}")
    print()
    print("Trang | từ thô | từ parser | tỷ lệ")
    lost = 0
    for i, raw in enumerate(raw_by_page, start=1):
        got = parsed_by_page.get(i, 0)
        flag = ""
        if raw >= 30 and got < 0.5 * raw:
            flag = "  <-- MẤT CHỮ"
            lost += 1
        print(f"{i:5d} | {raw:6d} | {got:9d} | {got / raw:5.0%}{flag}" if raw else f"{i:5d} | {raw:6d} | {got:9d} |   -")
    print()
    print(f"Kết luận: {'có ' + str(lost) + ' trang mất chữ' if lost else 'không có trang nào mất chữ đáng kể'}")
    print()
    print(f"{min(args.elements, len(elements))} element đầu:")
    for k, e in enumerate(elements[: args.elements]):
        text = e["raw_text"].replace("\n", " / ").replace("\t", " ⇥ ")
        print(f"  [{k}] {e['type']:9s} trang {e.get('page')} | {text[:90]}")

    if args.out:
        out = Path(args.out)
        with out.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(f"Tài liệu: {path.name} | {n_pages} trang\n")
            handle.write(f"Số element: {len(elements)} | " + " | ".join(f"{k}: {v}" for k, v in sorted(counts.items())) + "\n")
            handle.write("=" * 80 + "\n\n")
            for k, e in enumerate(elements):
                section = " > ".join(e.get("section_path") or []) or "(không có mục)"
                handle.write(f"===== [{k}] type={e['type']} | trang {e.get('page')} | section_path={section}\n")
                handle.write(e["raw_text"].replace("\t", "⇥") + "\n\n")
        print()
        print(f"Đã ghi {len(elements)} element vào {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
