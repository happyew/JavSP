#!/usr/bin/env python
"""从 avbase.net 抓取番号元数据（标题、演员、封面、日期、厂商等）。

用法示例:
    python tools/avbase_scraper.py FNS-280 THZA-06 KV-309
    python tools/avbase_scraper.py -f codes.txt -o avbase.json --csv avbase.csv

依赖: requests（JavSP 的虚拟环境里已包含）
注意: avbase.net 使用 Next.js，数据在页面的 __NEXT_DATA__ JSON 中，本脚本直接解析该 JSON。
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_URL = "https://www.avbase.net"
DEFAULT_PROXY = os.environ.get("AVBASE_PROXY", "socks5h://127.0.0.1:10808")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
MONTHS = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
}


def code_key(code: str) -> str:
    """归一化番号，使 THZA-06 与 THZA-006、300NTK-760 与 NTK-760 视为同一番号。"""
    code = re.sub(r"\s+", "", (code or "")).upper()
    prefix, sep, num = code.rpartition("-")
    if sep and prefix and num.isdigit():
        prefix = re.sub(r"^\d+", "", prefix) or prefix
        return f"{prefix}-{int(num)}"
    m = re.match(r"^([A-Z0-9]*?[A-Z])0*(\d+)$", code)
    if m:
        prefix = re.sub(r"^\d+", "", m.group(1)) or m.group(1)
        return f"{prefix}-{int(m.group(2))}"
    return code


def extract_next_data(html_text: str):
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html_text,
        re.S,
    )
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def parse_release_date(min_date: str):
    if not min_date:
        return None
    m = re.search(r"(\w{3}) (\d{2}) (\d{4})", min_date)
    if not m:
        return min_date[:10]
    return f"{m.group(3)}-{MONTHS.get(m.group(1), '01')}-{m.group(2)}"


def item_name(item):
    if isinstance(item, dict):
        return item.get("name")
    return str(item) if item else None


class AvbaseScraper:
    def __init__(
        self,
        proxy=DEFAULT_PROXY,
        use_proxy=True,
        timeout=30,
        retries=3,
        delay=1.0,
        cache_dir=None,
        use_cache=True,
    ):
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = max(0.0, delay)
        self.use_cache = use_cache
        self.cache_dir = Path(
            cache_dir
            or os.path.join(tempfile.gettempdir(), "avbase_scraper_cache")
        )
        if self.use_cache:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        if use_proxy and proxy:
            self.session.proxies = {"http": proxy, "https": proxy}
        self._last_request_at = 0.0

    def _cache_path(self, url: str, params=None) -> Path:
        full = url
        if params:
            full += "?" + urlencode(sorted(params.items()))
        return self.cache_dir / (hashlib.md5(full.encode("utf-8")).hexdigest() + ".html")

    def _sleep_before_request(self):
        if self.delay <= 0:
            return
        wait = self.delay - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)

    def fetch_html(self, url: str, params=None):
        """获取页面 HTML；404 返回 None，其他错误重试后抛出。"""
        cache_path = self._cache_path(url, params) if self.use_cache else None
        if cache_path and cache_path.exists() and cache_path.stat().st_size > 1000:
            return cache_path.read_text(encoding="utf-8", errors="replace")

        last_error = None
        for attempt in range(1, self.retries + 1):
            self._sleep_before_request()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                self._last_request_at = time.monotonic()
                if resp.status_code == 404:
                    return None
                resp.raise_for_status()
                resp.encoding = "utf-8"
                text = resp.text
                if cache_path and len(text) > 1000:
                    cache_path.write_text(text, encoding="utf-8")
                return text
            except Exception as e:  # noqa: BLE001 - 网络错误统一重试
                self._last_request_at = time.monotonic()
                last_error = e
                if attempt < self.retries:
                    time.sleep(min(2 * attempt, 6))
        raise RuntimeError(f"请求失败 {url}: {last_error}")

    def search_work(self, code: str):
        html_text = self.fetch_html(f"{BASE_URL}/works", params={"q": code})
        if not html_text:
            return None, "搜索页返回空"
        data = extract_next_data(html_text)
        works = (
            ((data or {}).get("props") or {}).get("pageProps", {}).get("works")
            or []
        )
        if not works and "-" in code:
            # 部分番号（如 300NTK-760）用无连字符形式才能搜到
            alt_html = self.fetch_html(
                f"{BASE_URL}/works", params={"q": code.replace("-", "")}
            )
            alt_data = extract_next_data(alt_html) if alt_html else None
            works = (
                ((alt_data or {}).get("props") or {}).get("pageProps", {}).get("works")
                or []
            )
        if not works:
            return None, "not_found"
        qk = code_key(code)
        exact = [
            w for w in works
            if (w.get("work_id") or "").upper() == code.upper()
            or code_key(w.get("work_id") or "") == qk
        ]
        if len(exact) == 1:
            return exact[0], None
        if exact:
            return exact[0], None
        if len(works) == 1:
            return works[0], None
        candidates = [f"{w.get('prefix')}:{w.get('work_id')}" for w in works[:8]]
        return None, f"ambiguous: {', '.join(candidates)}"

    def fetch_detail(self, work_summary: dict):
        prefix = work_summary.get("prefix")
        work_id = work_summary.get("work_id")
        if not work_id:
            return None
        # 部分作品（如素人/amateur 系列）没有 prefix，详情页路径是 /works/<work_id>
        slug = f"{prefix}:{work_id}" if prefix else work_id
        url = f"{BASE_URL}/works/{slug}"
        html_text = self.fetch_html(url)
        if not html_text:
            return None
        data = extract_next_data(html_text)
        work = (
            ((data or {}).get("props") or {}).get("pageProps", {}).get("work")
        )
        if not work:
            return None
        return work, url

    @staticmethod
    def build_metadata(query_code: str, work: dict, avbase_url: str) -> dict:
        products = work.get("products") or []
        product = next((p for p in products if p.get("image_url")), products[0] if products else {})
        item_info = product.get("iteminfo") or {}
        casts = []
        for c in work.get("casts") or []:
            actor = (c or {}).get("actor") or {}
            if actor.get("name"):
                casts.append({
                    "name": actor.get("name"),
                    "image_url": actor.get("image_url") or None,
                    "ruby": actor.get("ruby") or None,
                })
        sample_images = []
        for s in product.get("sample_image_urls") or []:
            if isinstance(s, dict) and (s.get("s") or s.get("l")):
                sample_images.append(s.get("l") or s.get("s"))
        volume = item_info.get("volume")
        duration = int(volume) if str(volume or "").isdigit() else None
        return {
            "query_code": query_code,
            "work_id": work.get("work_id"),
            "prefix": work.get("prefix"),
            "avbase_url": avbase_url,
            "title": work.get("title"),
            "release_date": parse_release_date(work.get("min_date") or ""),
            "actresses": [c["name"] for c in casts],
            "actress_details": casts,
            "cover": product.get("image_url"),
            "thumbnail": product.get("thumbnail_url"),
            "sample_images": sample_images,
            "genres": [g for g in (item_name(x) for x in work.get("genres") or []) if g],
            "tags": [g for g in (item_name(x) for x in work.get("tags") or []) if g],
            "maker": item_name(product.get("maker")),
            "label": item_name(product.get("label")),
            "series": item_name(product.get("series")),
            "director": item_info.get("director") or None,
            "duration_min": duration,
            "product_id": product.get("product_id"),
            "products": [
                {
                    "product_id": p.get("product_id"),
                    "source": p.get("source"),
                    "content_type": p.get("content_type"),
                    "image_url": p.get("image_url"),
                    "thumbnail_url": p.get("thumbnail_url"),
                }
                for p in products
            ],
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def scrape_code(self, code: str) -> dict:
        code = code.strip().upper()
        work_summary, err = self.search_work(code)
        if err:
            return {"code": code, "status": "not_found" if err == "not_found" else "error", "error": err}
        detail = self.fetch_detail(work_summary)
        if not detail:
            return {"code": code, "status": "error", "error": "详情页解析失败"}
        work, detail_url = detail
        meta = self.build_metadata(code, work, detail_url)
        meta["status"] = "ok"
        return meta


def load_codes(args) -> list:
    codes = list(args.codes)
    if args.codes_file:
        with open(args.codes_file, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line:
                    codes.extend(line.split())
    unique = []
    seen = set()
    for c in codes:
        c = c.strip().upper()
        if c and c not in seen:
            seen.add(c)
            unique.append(c)
    return unique


def write_csv(results: dict, csv_path: str):
    cols = [
        "query_code", "work_id", "prefix", "title", "actresses", "release_date",
        "duration_min", "maker", "label", "series", "director", "genres",
        "cover", "avbase_url",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        for code, item in results.items():
            if item.get("status") != "ok":
                continue
            row = {k: item.get(k) for k in cols}
            row["actresses"] = ", ".join(item.get("actresses") or [])
            row["genres"] = ", ".join(item.get("genres") or [])
            writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description="抓取 avbase.net 番号元数据")
    parser.add_argument("codes", nargs="*", help="番号，如 FNS-280 THZA-06")
    parser.add_argument("-f", "--codes-file", help="每行一个番号的文本文件（支持 # 注释）")
    parser.add_argument("-o", "--out", default="avbase_metadata.json", help="输出 JSON 路径")
    parser.add_argument("--csv", help="同时导出 CSV 的路径")
    parser.add_argument("--proxy", default=DEFAULT_PROXY, help=f"代理地址，默认 {DEFAULT_PROXY}")
    parser.add_argument("--no-proxy", action="store_true", help="不使用代理直连")
    parser.add_argument("--timeout", type=float, default=30, help="单次请求超时秒数")
    parser.add_argument("--retries", type=int, default=3, help="网络错误重试次数")
    parser.add_argument("--delay", type=float, default=1.0, help="每次网络请求间隔秒数")
    parser.add_argument("--cache-dir", help="缓存目录，默认系统临时目录下 avbase_scraper_cache")
    parser.add_argument("--no-cache", action="store_true", help="禁用页面缓存")
    parser.add_argument("-q", "--quiet", action="store_true", help="只输出最终汇总")
    args = parser.parse_args()

    codes = load_codes(args)
    if not codes:
        parser.error("未提供番号：请通过命令行参数或 -f codes.txt 指定")

    scraper = AvbaseScraper(
        proxy=args.proxy,
        use_proxy=not args.no_proxy,
        timeout=args.timeout,
        retries=args.retries,
        delay=args.delay,
        cache_dir=args.cache_dir,
        use_cache=not args.no_cache,
    )

    results = {}
    ok_count = 0
    for i, code in enumerate(codes, 1):
        try:
            item = scraper.scrape_code(code)
        except Exception as e:  # noqa: BLE001
            item = {"code": code, "status": "error", "error": str(e)}
        results[code] = item
        if item.get("status") == "ok":
            ok_count += 1
            if not args.quiet:
                print(f"[{i}/{len(codes)}] OK  {code} -> {item.get('work_id')} | {item.get('title')}")
        else:
            if not args.quiet:
                print(f"[{i}/{len(codes)}] --  {code}: {item.get('error')}")

    output = {
        "source": BASE_URL,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": len(codes),
        "found": ok_count,
        "results": results,
    }
    out_path = Path(args.out).expanduser()
    if out_path.parent and not out_path.parent.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.csv:
        write_csv(results, args.csv)
    print(f"完成：共 {len(codes)} 个番号，成功 {ok_count} 个，失败 {len(codes) - ok_count} 个")
    print(f"JSON: {out_path}" + (f"  CSV: {args.csv}" if args.csv else ""))


if __name__ == "__main__":
    main()
