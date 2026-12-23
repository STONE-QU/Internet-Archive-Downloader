#!/usr/bin/env python3
"""Search Internet Archive and download one public file for a GitHub Actions artifact."""

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlparse
from urllib.request import Request, urlopen

BASE = "https://archive.org"
CHUNK_SIZE = 256 * 1024
MAX_BYTES = 9 * 1024**3


def request(url):
    return Request(url, headers={"User-Agent": "IA-GitHub-Actions-Downloader/1.0"})


def fetch_json(url):
    with urlopen(request(url), timeout=45) as response:
        return json.load(response)


def archive_host(host):
    return bool(host) and (host == "archive.org" or host.endswith(".archive.org"))


def parse_identifier(value):
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme != "https" or not archive_host(parsed.hostname):
            raise ValueError("条目链接必须是 https://archive.org/details/...。")
        parts = [unquote(part) for part in parsed.path.split("/") if part]
        if len(parts) < 2 or parts[0] != "details":
            raise ValueError("请提供 archive.org/details/... 条目链接或条目标识符。")
        return parts[1]
    return value.strip()


def item_files(identifier):
    metadata = fetch_json(f"{BASE}/metadata/{quote(identifier, safe='')}")
    files = []
    for entry in metadata.get("files", []):
        name = entry.get("name")
        if not name or entry.get("private") in (True, "true"):
            continue
        try:
            size = int(entry["size"]) if entry.get("size") is not None else None
        except (TypeError, ValueError):
            size = None
        files.append((name, size))
    return metadata.get("metadata", {}).get("title", identifier), files


def matching_item(query, filename):
    params = urlencode([
        ("q", query),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("rows", "20"),
        ("page", "1"),
        ("output", "json"),
    ])
    results = fetch_json(f"{BASE}/advancedsearch.php?{params}")
    candidates = []
    for item in results.get("response", {}).get("docs", []):
        identifier = item.get("identifier")
        if not identifier:
            continue
        _, files = item_files(identifier)
        if any(name == filename for name, _ in files):
            candidates.append((identifier, item.get("title", identifier)))
    if len(candidates) != 1:
        found = ", ".join(f"{identifier} ({title})" for identifier, title in candidates)
        if found:
            raise ValueError(f"有多个条目包含该文件，请改用 item 模式并填写标识符：{found}")
        raise ValueError("搜索结果中没有找到该文件名；请检查搜索词和文件名。")
    return candidates[0][0]


def list_search_results(query):
    params = urlencode([
        ("q", query),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("rows", "10"),
        ("page", "1"),
        ("output", "json"),
    ])
    results = fetch_json(f"{BASE}/advancedsearch.php?{params}")
    docs = results.get("response", {}).get("docs", [])
    if not docs:
        print("没有找到匹配条目。")
        return
    for item in docs:
        identifier = item.get("identifier")
        if not identifier:
            continue
        title, files = item_files(identifier)
        print(f"\n条目：{title}\n标识符：{identifier}")
        for name, _ in files[:40]:
            print(f"  文件：{name}")
        if len(files) > 40:
            print(f"  ……另有 {len(files) - 40} 个文件")


def list_item_files(source):
    identifier = parse_identifier(source)
    title, files = item_files(identifier)
    print(f"条目：{title}\n标识符：{identifier}")
    if not files:
        print("该条目没有可见文件。")
        return
    for name, size in files[:100]:
        size_text = f"{size:,} bytes" if size is not None else "大小未知"
        print(f"  文件：{name}  ({size_text})")
    if len(files) > 100:
        print(f"  ……另有 {len(files) - 100} 个文件")


def safe_filename(value):
    name = unquote(value).replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    if not name or name in (".", ".."):
        raise ValueError("无法从输入中得到有效文件名。")
    return name


def download(url, filename, expected_size=None):
    target_dir = Path("download")
    target_dir.mkdir(exist_ok=True)
    target = target_dir / safe_filename(filename)
    if expected_size is not None and expected_size > MAX_BYTES:
        raise ValueError("文件超过本工作流的 9 GiB 安全限制；请拆分或使用其他下载方式。")

    total = expected_size
    received = 0
    started = time.monotonic()
    with urlopen(request(url), timeout=60) as response, target.open("wb") as output:
        length = response.headers.get("Content-Length")
        if total is None and length and length.isdigit():
            total = int(length)
        if total is not None and total > MAX_BYTES:
            raise ValueError("文件超过本工作流的 9 GiB 安全限制。")
        while True:
            chunk = response.read(CHUNK_SIZE)
            if not chunk:
                break
            received += len(chunk)
            if received > MAX_BYTES:
                raise ValueError("下载超过 9 GiB 安全限制。")
            output.write(chunk)
            elapsed = max(time.monotonic() - started, 0.001)
            speed = received / elapsed / 1000
            if total:
                percent = min(received * 100 / total, 100)
                print(f"\r{percent:5.1f}%  {received:,}/{total:,} bytes  {speed:.0f} KB/s",
                      end="", flush=True)
            else:
                print(f"\r{received:,} bytes  {speed:.0f} KB/s", end="", flush=True)
    print(f"\n下载完成：{target}")


def main():
    mode = os.environ.get("IA_MODE", "").strip()
    source = os.environ.get("IA_SOURCE", "").strip()
    filename = os.environ.get("IA_FILE_NAME", "").strip()
    if mode not in ("search", "item", "direct_url") or not source:
        raise ValueError("工作流输入无效。")

    if mode == "direct_url":
        parsed = urlparse(source)
        if parsed.scheme != "https" or not archive_host(parsed.hostname):
            raise ValueError("下载链接必须来自 archive.org 或其子域名。")
        if "/download/" not in parsed.path:
            raise ValueError("请粘贴 archive.org/download/... 文件直链。")
        name = filename or parsed.path.rsplit("/", 1)[-1]
        download(source, name)
        return

    if mode == "search":
        if not filename:
            list_search_results(source)
            return
        identifier = matching_item(source, filename)
    else:
        identifier = parse_identifier(source)

    if not filename:
        list_item_files(identifier)
        return

    title, files = item_files(identifier)
    match = next(((name, size) for name, size in files if name == filename), None)
    if match is None:
        raise ValueError(f"条目“{title}”中没有找到文件：{filename}")
    name, size = match
    url = f"{BASE}/download/{quote(identifier, safe='')}/{quote(name, safe='/')}"
    download(url, name, size)


if __name__ == "__main__":
    try:
        main()
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as error:
        print(f"下载失败：{error}", file=sys.stderr)
        raise SystemExit(1)
