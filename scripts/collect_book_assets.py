"""从公开豆瓣读书 ISBN 页面收集版本元数据与封面链接。

仅访问公开页面，不绕过登录或反爬限制。输出供人工复核的原始清单；
最终书目、中文简介和主题词在 assets/book_library/books.json 中维护。
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "assets" / "book_library"
ISBN_LIST = [
    "9787536692930", "9787536693968", "9787229030933", "9787536493759",
    "9787506365437", "9787020090006", "9787530216781", "9787020002207",
    "9787544253994", "9787508647357", "9787508672069", "9787532772322",
    "9787108009821", "9787208161603", "9787506394864", "9787532761760",
    "9787532749003", "9787544258609", "9787544267618", "9787302423287",
    "9787115461476", "9787302517276", "9787115428028", "9787111407010",
]


def isbn13_valid(value: str) -> bool:
    if not re.fullmatch(r"\d{13}", value):
        return False
    check = (10 - sum(int(n) * (1 if i % 2 == 0 else 3) for i, n in enumerate(value[:12])) % 10) % 10
    return check == int(value[-1])


def info_fields(soup: BeautifulSoup) -> dict[str, str]:
    info = soup.select_one("#info")
    if not info:
        return {}
    fields: dict[str, str] = {}
    label = None
    for node in info.children:
        text = node.get_text(" ", strip=True) if hasattr(node, "get_text") else str(node).strip()
        if not text:
            continue
        if getattr(node, "name", None) == "span" and "pl" in node.get("class", []):
            label = text.rstrip("：:")
            fields[label] = ""
        elif label:
            fields[label] = (fields[label] + " " + text).strip()
    return fields


def collect() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    selected = sys.argv[1:] or ISBN_LIST
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (compatible; SeekDB-course-project/1.0; educational metadata collection)"
    records = []
    for index, isbn in enumerate(selected, 1):
        record = {"input_isbn": isbn, "isbn13_valid": isbn13_valid(isbn)}
        if not record["isbn13_valid"]:
            record["error"] = "ISBN-13 校验位无效"
            records.append(record)
            print(f"[{index}/{len(selected)}] {isbn} 无效 ISBN", flush=True)
            continue
        url = f"https://book.douban.com/isbn/{isbn}/"
        try:
            response = session.get(url, timeout=(8, 25))
            record["status_code"] = response.status_code
            record["source_page"] = response.url
            if response.status_code != 200:
                record["error"] = f"HTTP {response.status_code}，未继续抓取"
                print(f"[{index}/{len(selected)}] {isbn} {record['error']}", flush=True)
                records.append(record)
                if response.status_code in {401, 403, 418, 429}:
                    break
                continue
            soup = BeautifulSoup(response.text, "html.parser")
            title = soup.select_one("#wrapper h1 span")
            image = soup.select_one("#mainpic img")
            record["title"] = title.get_text(strip=True) if title else None
            cover_url = image.get("src") if image else None
            record["cover_url"] = cover_url.replace("/s/public/", "/l/public/") if cover_url else None
            record["fields"] = info_fields(soup)
            info_text = soup.select_one("#info").get_text(" ", strip=True)
            isbn_match = re.search(r"ISBN:\s*(\d{13})", info_text)
            record["page_isbn"] = isbn_match.group(1) if isbn_match else ""
            record["isbn_match"] = record["page_isbn"] == isbn
            print(f"[{index}/{len(selected)}] {isbn} {record['title']} 封面={'有' if record['cover_url'] else '无'}", flush=True)
        except requests.RequestException as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            print(f"[{index}/{len(selected)}] {isbn} 请求失败", flush=True)
        records.append(record)
        time.sleep(0.8)
    raw_path = OUT_DIR / "collected_raw.json"
    if selected != ISBN_LIST and raw_path.exists():
        old = json.loads(raw_path.read_text(encoding="utf-8"))
        replaced = {r["input_isbn"] for r in records}
        records = [r for r in old if r["input_isbn"] not in replaced] + records
        order = {isbn: i for i, isbn in enumerate(ISBN_LIST + selected)}
        records.sort(key=lambda r: order.get(r["input_isbn"], len(order)))
    raw_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    collect()
