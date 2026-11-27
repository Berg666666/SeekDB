"""校验书籍素材库并输出可审计的检查报告。

检查项分两类：
  1. **一致性**（硬性）：声明的数量与实际数量、类别集合、编号连续性、
     原始记录/封面文件数量是否对得上，ISBN 校验位与来源匹配是否成立；
  2. **质量下限**（硬性）：简介长度、主题词数量、source_text 覆盖、库存约束。

刻意不写死「共 80 本、每类各几本」：素材库从 80 本扩到 100 本时，
写死的常量会让这份自检脚本自己先 FAIL，校验就失去意义。
每类的具体册数属编辑选择，只进报告、不做断言。

可选依赖：Pillow。装了才做封面解码与尺寸/哈希核对，
没装则跳过并在报告里标 skipped，不影响其余检查。
"""
from __future__ import annotations

import csv
import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path

try:
    from PIL import Image
except ImportError:      # 仅素材构建期需要，运行应用不需要 Pillow
    Image = None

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
    category_counts = Counter(b["category"] for b in books)
    declared_categories = set(data.get("categories") or [])
    checks = {
        "declared_count_matches": data.get("book_count") == len(books),
        "declared_category_count_matches": (
            data.get("category_count") == len(category_counts) == len(declared_categories)
        ),
        "category_set_matches_declared": set(category_counts) == declared_categories,
        "raw_record_count_matches": len(raw) == len(raw_by_isbn) == len(books),
        "book_ids_are_contiguous": (
            [b["book_id"] for b in books]
            == [f"B{i:03d}" for i in range(1, len(books) + 1)]
        ),
        "cover_file_count_matches": (
            len(list((OUT / "covers").glob("*.jpg"))) == len(books)
        ),
        "unique_book_ids": len({b["book_id"] for b in books}) == len(books),
        "unique_isbns": len({b["isbn"] for b in books}) == len(books),
        "all_isbn13_checksums_valid": all(isbn13_valid(b["isbn"]) for b in books),
        "all_source_isbns_match": all(
            raw_by_isbn[b["isbn"]].get("isbn_match") is True for b in books
        ),
        "all_descriptions_present": all(len(b["description"]) >= 50 for b in books),
        "all_have_at_least_3_topics": all(len(b["topics"]) >= 3 for b in books),
        "all_have_source_text": all(
            b["title"] in b["source_text"] and b["description"] in b["source_text"]
            for b in books
        ),
        "inventory_constraints_valid": all(
            0 <= b["sample_inventory"]["available_copies"]
            <= b["sample_inventory"]["total_copies"]
            for b in books
        ),
        "cover_hashes_unique": len({b["cover"]["sha256"] for b in books}) == len(books),
    }

    images_checked = Image is not None
    for b in books:
        path = OUT / b["cover"]["local_path"]
        if not path.is_file():
            errors.append(f"缺少封面：{path}")
            continue
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != b["cover"]["sha256"]:
            errors.append(f"封面哈希不匹配：{b['book_id']}")
        if not images_checked:
            continue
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
    checks["all_covers_exist_and_match_hash"] = not errors
    if images_checked:
        checks["all_covers_decode_with_recorded_size"] = not errors

    with (OUT / "books.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    checks["csv_row_count_and_isbns_match"] = (
        len(rows) == len(books) and [r["isbn"] for r in rows] == [b["isbn"] for b in books]
    )

    report = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "book_count": len(books),
        "category_count": len(category_counts),
        "cover_count": len(list((OUT / "covers").glob("*.jpg"))),
        "category_counts": dict(sorted(category_counts.items())),
        "unique_author_count": len({a["name"] for b in books for a in b["authors"]}),
        "cover_image_checks": "performed" if images_checked else "skipped (Pillow 未安装)",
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
