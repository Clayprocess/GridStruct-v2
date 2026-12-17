"""从 Windows 便携目录发布 stable 更新，最后从公开域名验证新清单。"""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import hmac
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_release_manifest import build_release
from update import MAX_MANIFEST, describe, open_update_url, parse_manifest, parse_previous_manifest, version_key

BASE_URL = "https://downloads.clayclay.cc/stable"
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache, max-age=60"
PORTABLE = "GridStruct-V2-portable.zip"
MANIFEST = "manifest.json"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("R2 签名请求禁止重定向")


def authorization(method, path, headers, access_key, secret):
    timestamp = headers["x-amz-date"]
    parts = (timestamp[:8], "auto", "s3", "aws4_request")
    scope = "/".join(parts)
    names = sorted(headers)
    signed = ";".join(names)
    canonical = "".join(f"{name}:{headers[name]}\n" for name in names)
    request = "\n".join((method, path, "", canonical, signed, headers["x-amz-content-sha256"]))
    message = f"AWS4-HMAC-SHA256\n{timestamp}\n{scope}\n{sha256(request.encode()).hexdigest()}"
    key = ("AWS4" + secret).encode()
    for part in parts:
        key = hmac.digest(key, part.encode(), "sha256")
    signature = hmac.digest(key, message.encode(), "sha256").hex()
    return (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}")


class R2:
    def __init__(self):
        account = os.environ["R2_ACCOUNT_ID"]
        self.bucket = os.environ["R2_BUCKET"]
        if not re.fullmatch("[a-fA-F0-9]{32}", account) or not re.fullmatch("[a-z0-9-]+", self.bucket):
            raise ValueError("请检查 R2_ACCOUNT_ID 和 R2_BUCKET")
        self.host = f"{account}.r2.cloudflarestorage.com"
        self.access_key = os.environ["R2_ACCESS_KEY_ID"]
        self.secret = os.environ["R2_SECRET_ACCESS_KEY"]
        self.opener = build_opener(NoRedirect())

    def request(self, method, name, data=None, digest=sha256(b"").hexdigest(), headers=None):
        path = f"/{self.bucket}/stable/{name}"
        signed = {
            "host": self.host,
            "x-amz-date": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "x-amz-content-sha256": digest,
            **(headers or {}),
        }
        signed["authorization"] = authorization(method, path, signed, self.access_key, self.secret)
        request = Request(f"https://{self.host}{path}", data, signed, method=method)
        try:
            response = self.opener.open(request, timeout=300)
        except HTTPError as error:
            error.close()
            if method in ("HEAD", "GET") and error.code == 404:
                return None
            raise ValueError(f"R2 {method} {name} 返回 {error.code}") from error
        if response.status != 200:
            response.close()
            raise ValueError(f"R2 {method} {name} 返回 {response.status}")
        return response

    def current(self, url):
        # 从桶读取以避开 CDN 旧缓存。写清单时检查同一个 ETag，防止并发丢掉翻译包。
        response = self.request("GET", MANIFEST)
        if response is None:
            return None, {"if-none-match": "*"}
        with response:
            data = parse_previous_manifest(response.read(MAX_MANIFEST + 1), url)
            etag = response.headers.get("ETag")
            if not etag:
                raise ValueError("R2 清单缺少 ETag，无法确认是否被其他任务更新")
            return data, {"if-match": etag}

    def upload_zip(self, path, name, entry):
        headers = {
            "content-length": str(entry["size"]),
            "content-type": "application/zip",
            "cache-control": REVALIDATE if name == PORTABLE else IMMUTABLE,
        }
        if name != PORTABLE:
            response = self.request("HEAD", name)
            if response is not None:
                with response:
                    if response.headers["Content-Length"] != headers["content-length"]:
                        raise ValueError(f"R2 已有同名对象大小不符，禁止覆盖 {name}")
                print(f"复用 {name}")
                return
            headers["if-none-match"] = "*"
        with path.open("rb") as source, self.request("PUT", name, source, entry["sha256"], headers):
            print(f"已上传 {name}")

    def upload_page(self, name, raw, content_type, **condition):
        headers = {
            "content-type": content_type + "; charset=utf-8",
            "cache-control": REVALIDATE,
            **condition,
        }
        with self.request("PUT", name, raw, sha256(raw).hexdigest(), headers):
            print(f"已发布 stable/{name}")


def verify_public(url, expected):
    with open_update_url(url) as response:
        data = parse_manifest(response.read(MAX_MANIFEST + 1), url)
    if data != expected:
        raise ValueError("公开清单与本次发布不符，请检查缓存和发布域名")
    entries = list(data["layers"].values())
    if "translation" in data:
        entries.append(data["translation"])
    for entry in entries:
        with open_update_url(entry["url"], head=True) as response:
            if response.headers["Content-Length"] != str(entry["size"]):
                raise ValueError(f"公开文件大小不符 {entry['url']}")
    print(f"公开清单及 {len(entries)} 个下载地址验证通过")


def publish(bundle, version, notes, base_url=BASE_URL, translation_zip=None, portable_zip=None, guide=None):
    base = base_url.rstrip("/")
    url = f"{base}/{MANIFEST}"
    r2 = R2()
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "layers"
        data = build_release(bundle, output, version, notes, base, translation_zip)
        previous, condition = r2.current(url)
        if previous and version_key(previous["version"]) > version_key(version):
            raise ValueError("禁止回退 stable 版本")
        if translation_zip:
            # 即使新旧翻译包本地同名，也不能让旧清单读到新内容。
            translation = data["translation"]
            name = f"translation-{translation['sha256']}.zip"
            translation["url"] = f"{base}/{name}"
        elif previous and "translation" in previous:
            data["translation"] = previous["translation"]
        raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
        parse_manifest(raw, url)

        for layer in data["layers"].values():
            filename = layer["url"].rsplit("/", 1)[1]
            r2.upload_zip(output / filename, filename, layer)
        if translation_zip:
            r2.upload_zip(translation_zip, name, translation)
        if portable_zip:
            with portable_zip.open("rb") as source:
                entry = describe(source)
            r2.upload_zip(portable_zip, PORTABLE, entry)
        if guide:
            r2.upload_page("guide.html", guide.read_bytes(), "text/html")
        r2.upload_page(MANIFEST, raw, "application/json", **condition)
    verify_public(url, data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--version", required=True)
    notes = parser.add_mutually_exclusive_group(required=True)
    notes.add_argument("--notes")
    notes.add_argument("--notes-file", type=Path)
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--translation-zip", type=Path)
    parser.add_argument("--portable-zip", type=Path)
    parser.add_argument("--guide", type=Path)
    args = parser.parse_args(argv)
    try:
        text = args.notes_file.read_text(encoding="utf-8-sig") if args.notes_file else args.notes
        publish(args.bundle, args.version, text, args.base_url, args.translation_zip, args.portable_zip, args.guide)
    except (KeyError, OSError, HTTPException, ValueError) as error:
        parser.exit(1, f"R2 发布或验证失败：{error}\n")


if __name__ == "__main__":
    main()
