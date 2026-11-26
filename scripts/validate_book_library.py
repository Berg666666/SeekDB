"""校验书籍素材库并输出可审计的检查报告。"""
from __future__ import annotations

import csv
import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "book_library"


def isbn13_valid(value: str) -> bool:
    if len(value) != 13 or not value.isdigit():
        return False
    check = (10 - sum(int(n) * (1 if i % 2 == 0 else 3) for i, n in enumerate(value[:12])) % 10) % 10
    return check == int(value[-1])


def main() -> None:
    data = json.loads((OUT / "books.json").read_text(encoding="utf-8"))
    books = data["books"]
    raw = json.loads((OUT / "collected_raw.json").read_text(encoding="utf-8"))
    raw_by_isbn = {r["input_isbn"]: r for r in raw}
    errors: list[str] = []
    expected_categories = {
        "科幻小说": 10,
        "中国文学": 12,
        "外国文学": 14,
        "历史": 10,
        "社会学": 8,
        "哲学": 8,
        "人工智能": 8,
        "计算机科学": 10,
    }
    category_counts = Counter(b["category"] for b in books)
    checks = {
        "declared_count_matches": data.get("book_count") == len(books) == 80,
        "declared_category_count_matches": data.get("category_count") == len(category_counts) == 8,
        "category_set_and_counts_match": dict(category_counts) == expected_categories,
        "raw_record_count_matches": len(raw) == len(raw_by_isbn) == 80,
        "book_ids_are_contiguous": [b["book_id"] for b in books] == [f"B{i:03d}" for i in range(1, 81)],
        "cover_file_count_matches": len(list((OUT / "covers").glob("*.jpg"))) == 80,
        "unique_book_ids": len({b["book_id"] for b in books}) == len(books),
        "unique_isbns": len({b["isbn"] for b in books}) == len(books),
        "all_isbn13_checksums_valid": all(isbn13_valid(b["isbn"]) for b in books),
        "all_source_isbns_match": all(raw_by_isbn[b["isbn"]].get("isbn_match") is True for b in books),
        "all_descriptions_present": all(len(b["description"]) >= 50 for b in books),
        "all_have_at_least_3_topics": all(len(b["topics"]) >= 3 for b in books),
        "all_have_source_text": all(b["title"] in b["source_text"] and b["description"] in b["source_text"] for b in books),
        "inventory_constraints_valid": all(0 <= b["sample_inventory"]["available_copies"] <= b["sample_inventory"]["total_copies"] for b in books),
        "cover_hashes_unique": len({b["cover"]["sha256"] for b in books}) == len(books),
    }
    for b in books:
        path = OUT / b["cover"]["local_path"]
        if not path.is_file():
            errors.append(f"缺少封面：{path}")
            continue
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != b["cover"]["sha256"]:
            errors.append(f"封面哈希不匹配：{b['book_id']}")
        try:
            with Image.open(path) as image:
                image.verify()
            with Image.open(path) as image:
                size = list(image.size)
                fmt = image.format
            if size != [b["cover"]["width"], b["cover"]["height"]] or fmt != "JPEG":
                errors.append(f"封面格式或尺寸记录不匹配：{b['book_id']}")
        except Exception as exc:
            errors.append(f"封面无法解码：{b['book_id']} {exc}")
    checks["all_covers_exist_decode_and_match_hash"] = not errors

    with (OUT / "books.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    checks["csv_row_count_and_isbns_match"] = len(rows) == 80 and [r["isbn"] for r in rows] == [b["isbn"] for b in books]

    report = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "book_count": len(books),
        "category_count": len(category_counts),
        "cover_count": len(list((OUT / "covers").glob("*.jpg"))),
        "category_counts": dict(sorted(category_counts.items())),
        "unique_author_count": len({a["name"] for b in books for a in b["authors"]}),
        "checks": checks,
        "errors": errors,
    }
    (OUT / "validation_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] != "PASS":
        raise SystemExit(1)

    archive = ROOT / "assets" / "book_library.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(OUT.rglob("*")):
            if path.is_file():
                zf.write(path, Path("book_library") / path.relative_to(OUT))
    with zipfile.ZipFile(archive) as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"ZIP 校验失败：{bad}")
    print(f"ZIP_OK {archive} {archive.stat().st_size} bytes")


if __name__ == "__main__":
    main()
