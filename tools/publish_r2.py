"""发布 stable 或 beta 的 Windows 安装包、便携包与分层更新，最后从公开域名验证新清单。

--translation-only 只上传翻译包并原子替换清单的 translation 字段，供独立工作流在升级 PACKAGE_ID 时使用。
--guide-only 按公开稳定版本核验整包和本地指南，仅发布并回读 guide.html。
"""

import argparse
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import md5, sha256
import hmac
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_guide import BASE_URL, render_guide
from tools.build_release_manifest import build_release
from update import MAX_MANIFEST, describe, open_update_url, parse_manifest, parse_previous_manifest, version_key

GUIDE = "guide.html"
IMMUTABLE = "public, max-age=31536000, immutable"
PORTABLE_ALIAS_CACHE = "public, max-age=300"
REVALIDATE = "no-cache, max-age=60"
PORTABLE = "GridStruct-V2-portable.zip"
MANIFEST = "manifest.json"
# 单次 PUT 上传 1 GB 翻译包断一次就要整体重传。R2 要求除末片外分片等长且不小于 5 MiB。
MULTIPART_THRESHOLD = 64 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024
PART_ATTEMPTS = 3
PREFIX = "stable/"
CHANNELS = frozenset(("stable", "beta"))
ORPHAN_UPLOAD_HOURS = 24
PROTECTED_OBJECTS = frozenset((MANIFEST, PORTABLE, GUIDE))
# 只清理由本程序产出的内容寻址层包、版本化便携包与安装包。
VERSIONED_OBJECT = re.compile(
    r"(?:app|models|runtime|translation)-[0-9a-f]{64}\.zip|"
    r"GridStruct-V2-v[0-9]+(?:\.[0-9]+){0,2}(?:-[a-zA-Z]+(?:\.[0-9]+)*)?-(?:portable\.zip|Setup\.exe)"
)
TRANSLATION_OBJECT = re.compile(r"translation-[0-9a-f]{64}\.zip")
EMPTY_SHA256 = sha256(b"").hexdigest()
CLEANUP_ERRORS = (OSError, HTTPException, ValueError, ElementTree.ParseError)
S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
STRONG_ETAG = re.compile(r'"[!#-~]+"')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("R2 签名请求禁止重定向")


def authorization(method, path, headers, access_key, secret, query=""):
    timestamp = headers["x-amz-date"]
    parts = (timestamp[:8], "auto", "s3", "aws4_request")
    scope = "/".join(parts)
    names = sorted(headers)
    signed = ";".join(names)
    canonical = "".join(f"{name}:{headers[name]}\n" for name in names)
    request = "\n".join((method, path, query, canonical, signed, headers["x-amz-content-sha256"]))
    message = f"AWS4-HMAC-SHA256\n{timestamp}\n{scope}\n{sha256(request.encode()).hexdigest()}"
    key = ("AWS4" + secret).encode()
    for part in parts:
        key = hmac.digest(key, part.encode(), "sha256")
    signature = hmac.digest(key, message.encode(), "sha256").hex()
    return (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}")


def canonical_query(**fields):
    # SigV4 规范查询串按键排序并严格编码，请求地址直接复用同一串。
    return "&".join(f"{quote(k, safe='-_.~')}={quote(str(v), safe='-_.~')}" for k, v in sorted(fields.items()))


def _s3_root(raw):
    root = ElementTree.fromstring(raw)
    if root.tag.removeprefix(S3_NS) == "Error":
        raise ValueError(f"R2 返回错误 {root.findtext(S3_NS + 'Code') or root.findtext('Code')}")
    return root


def _s3_text(element, name):
    return element.findtext(S3_NS + name) or element.findtext(name)


def _s3_elements(element, name):
    return element.findall(S3_NS + name) or element.findall(name)


def s3_xml(raw, name):
    value = _s3_text(_s3_root(raw), name)
    if not value:
        raise ValueError(f"R2 响应缺少 {name}")
    return value


def portable_name(version):
    version_key(version)
    return f"GridStruct-V2-v{version}-portable.zip"


def installer_name(version):
    version_key(version)
    return f"GridStruct-V2-v{version}-Setup.exe"


def channel_base(base_url, channel):
    if channel not in CHANNELS:
        raise ValueError("channel 只能是 stable 或 beta")
    base = base_url.rstrip("/")
    path = urlsplit(base).path.rstrip("/")
    if path.rsplit("/", 1)[-1] in CHANNELS:
        return base[:-(len(path.rsplit("/", 1)[-1]))] + channel
    return base if channel == "stable" else f"{base}/{channel}"


def check_object(headers, size, where):
    if headers.get("Content-Length") != str(size):
        raise ValueError(f"{where} 大小不符")
    if not STRONG_ETAG.fullmatch(headers.get("ETag") or ""):
        raise ValueError(f"{where} 缺少强 ETag，客户端无法断点续传")


class R2:
    def __init__(self, channel="stable"):
        if channel not in CHANNELS:
            raise ValueError("channel 只能是 stable 或 beta")
        account = os.environ["R2_ACCOUNT_ID"]
        self.bucket = os.environ["R2_BUCKET"]
        if not re.fullmatch("[a-fA-F0-9]{32}", account) or not re.fullmatch("[a-z0-9-]+", self.bucket):
            raise ValueError("请检查 R2_ACCOUNT_ID 和 R2_BUCKET")
        self.host = f"{account}.r2.cloudflarestorage.com"
        self.channel = channel
        self.prefix = f"{channel}/"
        self.access_key = os.environ["R2_ACCESS_KEY_ID"]
        self.secret = os.environ["R2_SECRET_ACCESS_KEY"]
        self.opener = build_opener(NoRedirect())

    def _send(self, method, path, data=None, digest=EMPTY_SHA256, headers=None, query="", label=None):
        signed = {
            "host": self.host,
            "x-amz-date": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "x-amz-content-sha256": digest,
            **(headers or {}),
        }
        signed["authorization"] = authorization(method, path, signed, self.access_key, self.secret, query)
        url = f"https://{self.host}{path}" + (f"?{query}" if query else "")
        request = Request(url, data, signed, method=method)
        target = label or path
        try:
            response = self.opener.open(request, timeout=300)
        except HTTPError as error:
            error.close()
            if method in ("HEAD", "GET") and error.code == 404:
                return None
            raise ValueError(f"R2 {method} {target} 返回 {error.code}") from error
        if response.status != (204 if method == "DELETE" else 200):
            response.close()
            raise ValueError(f"R2 {method} {target} 返回 {response.status}")
        return response

    def request(self, method, name, data=None, digest=EMPTY_SHA256, headers=None, query=""):
        return self._send(method, f"/{self.bucket}/{self.prefix}{name}", data, digest, headers, query, label=name)

    def list_objects(self, prefix=None):
        prefix = self.prefix if prefix is None else prefix
        keys = []
        token = None
        seen = set()
        while True:
            fields = {"list-type": 2, "prefix": prefix}
            if token is not None:
                fields["continuation-token"] = token
            response = self._send("GET", f"/{self.bucket}", query=canonical_query(**fields),
                                  label=f"list({prefix})")
            if response is None:
                return keys
            with response:
                root = _s3_root(response.read())
            for item in _s3_elements(root, "Contents"):
                key = _s3_text(item, "Key")
                if key:
                    keys.append(key)
            if (_s3_text(root, "IsTruncated") or "").lower() != "true":
                return keys
            token = _s3_text(root, "NextContinuationToken")
            if not token or token in seen:
                raise ValueError("R2 ListObjectsV2 分页游标缺失或重复")
            seen.add(token)

    def delete_object(self, name):
        with self.request("DELETE", name):
            print(f"已清理旧对象 {self.prefix}{name}")

    def list_multipart_uploads(self, prefix=None):
        prefix = self.prefix if prefix is None else prefix
        uploads = []
        markers = None
        seen = set()
        while True:
            fields = {"uploads": "", "prefix": prefix}
            if markers is not None:
                key_marker, upload_id_marker = markers
                if key_marker:
                    fields["key-marker"] = key_marker
                if upload_id_marker:
                    fields["upload-id-marker"] = upload_id_marker
            response = self._send("GET", f"/{self.bucket}", query=canonical_query(**fields),
                                  label=f"uploads({prefix})")
            if response is None:
                return uploads
            with response:
                root = _s3_root(response.read())
            for item in _s3_elements(root, "Upload"):
                key = _s3_text(item, "Key")
                upload_id = _s3_text(item, "UploadId")
                initiated = _s3_text(item, "Initiated")
                if key and upload_id and initiated:
                    timestamp = datetime.fromisoformat(initiated.replace("Z", "+00:00"))
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    uploads.append((key, upload_id, timestamp.astimezone(timezone.utc)))
            if (_s3_text(root, "IsTruncated") or "").lower() != "true":
                return uploads
            markers = (_s3_text(root, "NextKeyMarker") or "", _s3_text(root, "NextUploadIdMarker") or "")
            if not any(markers) or markers in seen:
                raise ValueError("R2 ListMultipartUploads 分页游标缺失或重复")
            seen.add(markers)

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

    def upload_file(self, path, name, entry, force=False):
        headers = {
            "content-type": "application/octet-stream" if name.endswith(".exe") else "application/zip",
            "cache-control": PORTABLE_ALIAS_CACHE if name == PORTABLE else IMMUTABLE,
        }
        condition = {}
        if name != PORTABLE and not force:
            response = self.request("HEAD", name)
            if response is not None:
                with response:
                    if response.headers["Content-Length"] != str(entry["size"]):
                        raise ValueError(f"R2 已有同名对象大小不符，禁止覆盖 {name}")
                print(f"复用 {name}")
                return
            condition["if-none-match"] = "*"
        if entry["size"] >= MULTIPART_THRESHOLD:
            return self.upload_multipart(path, name, headers, condition)
        headers = {**headers, **condition, "content-length": str(entry["size"])}
        with path.open("rb") as source, self.request("PUT", name, source, entry["sha256"], headers):
            print(f"已上传 {name}")

    def upload_multipart(self, path, name, headers, condition):
        with self.request("POST", name, headers=headers, query=canonical_query(uploads="")) as response:
            upload = s3_xml(response.read(), "UploadId")
        try:
            parts = []
            with path.open("rb") as source:
                while block := source.read(PART_SIZE):
                    parts.append(self.upload_part(name, upload, len(parts) + 1, block))
            root = ElementTree.Element("CompleteMultipartUpload", xmlns=S3_NS[1:-1])
            for number, etag in enumerate(parts, 1):
                part = ElementTree.SubElement(root, "Part")
                ElementTree.SubElement(part, "PartNumber").text = str(number)
                ElementTree.SubElement(part, "ETag").text = etag
            body = ElementTree.tostring(root)
            # 条件头只在完成时生效，并发任务先写入同名对象时本次上传作废。
            with self.request("POST", name, body, sha256(body).hexdigest(),
                              {"content-type": "application/xml", **condition},
                              canonical_query(uploadId=upload)) as response:
                # 完成请求可能在 200 响应体里返回错误。
                s3_xml(response.read(), "ETag")
        except BaseException:
            self.abort(name, upload)
            raise
        print(f"已分 {len(parts)} 片上传 {name}")

    def upload_part(self, name, upload, number, block):
        headers = {"content-md5": b64encode(md5(block, usedforsecurity=False).digest()).decode()}
        digest = sha256(block).hexdigest()
        query = canonical_query(partNumber=number, uploadId=upload)
        for attempt in range(PART_ATTEMPTS):
            try:
                with self.request("PUT", name, block, digest, headers, query) as response:
                    etag = response.headers["ETag"]
                if not etag:
                    raise ValueError(f"R2 分片 {number} 缺少 ETag")
                return etag
            except (OSError, HTTPException, ValueError) as error:
                if attempt + 1 == PART_ATTEMPTS:
                    raise
                print(f"{name} 分片 {number} 上传失败，重试：{error}")
                sleep(2 ** attempt)

    def abort(self, name, upload):
        # 未完成的分片会一直占用桶配额。中止失败不掩盖原始错误，只提醒人工清理。
        try:
            with self.request("DELETE", name, query=canonical_query(uploadId=upload)):
                print(f"已中止 {name} 的分片上传")
                return True
        except (OSError, HTTPException, ValueError) as error:
            print(f"::warning::无法中止 {name} 的分片上传 {upload}，请在 R2 清理：{error}")
            return False

    def upload_page(self, name, raw, content_type, **condition):
        headers = {
            "content-type": content_type + "; charset=utf-8",
            "cache-control": REVALIDATE,
            **condition,
        }
        with self.request("PUT", name, raw, sha256(raw).hexdigest(), headers):
            print(f"已发布 {self.prefix}{name}")


def public_manifest(url=f"{BASE_URL}/{MANIFEST}"):
    with open_update_url(url, headers={"Cache-Control": "no-cache"}) as response:
        return parse_manifest(response.read(MAX_MANIFEST + 1), url)


def _upload_guide(r2, base, raw):
    r2.upload_page(GUIDE, raw, "text/html")
    with open_update_url(f"{base}/{GUIDE}", headers={"Cache-Control": "no-cache"}) as response:
        if (response.headers.get("Content-Type") != "text/html; charset=utf-8"
                or response.headers.get("Cache-Control") != REVALIDATE):
            raise ValueError("公开指南响应头不符，请检查 Content-Type 和 Cache-Control")
        # Windows 构建机和公开站点的换行可以不同，其余字节（含末尾空白）必须完全一致。
        body = response.read(len(raw) + raw.count(b"\n") + 1)
        if body.replace(b"\r\n", b"\n") != raw.replace(b"\r\n", b"\n"):
            raise ValueError("公开指南正文与本次发布不符，请检查缓存和发布域名")
    print("公开指南响应头和正文验证通过")


def publish_guide(guide, version=None, base_url=BASE_URL, channel="stable"):
    base = channel_base(base_url, channel)
    stable = public_manifest(f"{base}/{MANIFEST}")["version"]
    if version is not None and version != stable:
        raise ValueError(f"指定版本 {version} 与线上稳定版本 {stable} 不符")
    raw = guide.read_bytes()
    # 不仅检查命令行版本，也防止误选其他构建留下的 dist/guide.html。
    if raw.replace(b"\r\n", b"\n") != render_guide(stable, base).encode():
        raise ValueError(f"请按线上稳定版本 {stable} 和下载源 {base} 重新生成指南")
    # open_update_url 仅接受 HTTP 200，重定向也保留 HEAD，不下载整包。
    with open_update_url(f"{base}/{portable_name(stable)}", head=True):
        print(f"已确认 v{stable} 便携整包可下载")
    _upload_guide(R2(channel), base, raw)


def verify_public(url, expected):
    data = public_manifest(url)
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


def _manifest_objects(manifest, base_url=None):
    if not manifest:
        return set()
    base_path = urlsplit(base_url).path.rstrip("/") if base_url else ""
    entries = [*manifest.get("layers", {}).values()]
    if "translation" in manifest:
        entries.append(manifest["translation"])
    names = set()
    if "version" in manifest:
        # 不向 manifest.json 新增字段以保持老客户端兼容，直接由版本号推导需保留的整包名。
        names.add(portable_name(manifest["version"]))
        names.add(installer_name(manifest["version"]))
    for entry in entries:
        path = urlsplit(entry["url"]).path
        if base_path and path.startswith(base_path + "/"):
            names.add(path[len(base_path) + 1:])
        elif path.startswith("/"):
            names.add(path.rsplit("/", 1)[-1])
        else:
            names.add(path)
    return names


def _same_release(current, previous, translation_only):
    if not current or not previous:
        return False
    if translation_only:
        curr_trans = current.get("translation")
        prev_trans = previous.get("translation")
        if not curr_trans or not prev_trans:
            return False
        return any(curr_trans.get(key) and curr_trans.get(key) == prev_trans.get(key)
                   for key in ("url", "sha256"))
    curr_ver = current.get("version")
    prev_ver = previous.get("version")
    return bool(curr_ver and prev_ver and version_key(curr_ver) == version_key(prev_ver))


def cleanup_stale(r2, current, previous=None, *, prefix=None, base_url=None,
                  orphan_hours=ORPHAN_UPLOAD_HOURS, translation_only=False, now=None):
    """清单写入并验证后执行 best-effort 清理：保留当前版、上一版、固定名与全部未知对象。"""
    prefix = getattr(r2, "prefix", PREFIX) if prefix is None else prefix
    keep = PROTECTED_OBJECTS | _manifest_objects(current, base_url) | _manifest_objects(previous, base_url)
    allowed = TRANSLATION_OBJECT if translation_only else VERSIONED_OBJECT
    deleted = []
    aborted = []
    if _same_release(current, previous, translation_only):
        # 同版本或同翻译包重跑时 previous 已指向当前版，跳过对象删除以免误删上一版。
        print("同版本重跑，已跳过旧对象清理（仍检查超时分片上传）")
    else:
        try:
            for key in r2.list_objects(prefix):
                if not key.startswith(prefix):
                    continue
                name = key.removeprefix(prefix)
                if name in keep or not allowed.fullmatch(name):
                    continue
                try:
                    r2.delete_object(name)
                    deleted.append(name)
                except CLEANUP_ERRORS as error:
                    print(f"::warning::无法清理旧对象 {key}：{error}")
        except CLEANUP_ERRORS as error:
            print(f"::warning::列举 R2 旧对象失败，已跳过清理：{error}")

    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=orphan_hours)
    try:
        for key, upload_id, initiated in r2.list_multipart_uploads(prefix):
            if not key.startswith(prefix) or initiated >= cutoff:
                continue
            name = key.removeprefix(prefix)
            if not allowed.fullmatch(name):
                continue
            if r2.abort(name, upload_id):
                aborted.append((name, upload_id))
    except CLEANUP_ERRORS as error:
        print(f"::warning::列举或中止 R2 超时分片上传失败：{error}")

    print(f"R2 清理完成：删除 {len(deleted)} 个旧包，处理 {len(aborted)} 个超时分片上传（保留白名单 {len(keep)} 项）")
    return deleted, aborted


def publish(bundle, version, notes, base_url=BASE_URL, translation_zip=None, portable_zip=None, guide=None,
            orphan_hours=ORPHAN_UPLOAD_HOURS, force=False, channel="stable", *, installer=None):
    base = channel_base(base_url, channel)
    url = f"{base}/{MANIFEST}"
    r2 = R2(channel)
    portable_entry = None
    versioned_portable = portable_name(version) if portable_zip else None
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "layers"
        data = build_release(bundle, output, version, notes, base, translation_zip)
        previous, condition = r2.current(url)
        if previous and version_key(previous["version"]) > version_key(version):
            raise ValueError(f"禁止回退 {channel} 版本")
        if translation_zip:
            # 即使新旧翻译包本地同名，也不能让旧清单读到新内容。
            translation = data["translation"]
            name = f"translation-{translation['sha256']}.zip"
            translation["url"] = f"{base}/{name}"
        else:
            inherited = previous
            if channel == "beta" and (not inherited or "translation" not in inherited):
                stable_base = channel_base(base, "stable")
                inherited, _ = R2("stable").current(f"{stable_base}/{MANIFEST}")
            if inherited and "translation" in inherited:
                data["translation"] = inherited["translation"]
        raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
        parse_manifest(raw, url)

        for layer in data["layers"].values():
            filename = layer["url"].rsplit("/", 1)[1]
            r2.upload_file(output / filename, filename, layer)
        if translation_zip:
            r2.upload_file(translation_zip, name, translation)
        if installer:
            name = installer_name(version)
            with installer.open("rb") as source:
                entry = describe(source)
            r2.upload_file(installer, name, entry, force)
            # 项目主页按清单版本探测安装包，先验证公网可下载再切换清单。
            with open_update_url(f"{base}/{name}", head=True) as response:
                check_object(response.headers, entry["size"], f"公开地址 {base}/{name}")
        if portable_zip:
            with portable_zip.open("rb") as source:
                portable_entry = describe(source)
            r2.upload_file(portable_zip, versioned_portable, portable_entry, force)
            if channel == "stable":
                r2.upload_file(portable_zip, PORTABLE, portable_entry)
        if guide:
            _upload_guide(r2, base, guide.read_bytes())
        r2.upload_page(MANIFEST, raw, "application/json", **condition)
    verify_public(url, data)
    if portable_entry:
        portable_url = f"{base}/{versioned_portable}"
        with open_update_url(portable_url, head=True) as response:
            check_object(response.headers, portable_entry["size"], f"公开地址 {portable_url}")
    cleanup_stale(r2, data, previous, prefix=r2.prefix, base_url=base, orphan_hours=orphan_hours)


def publish_translation(translation_zip, base_url=BASE_URL, force=False, orphan_hours=ORPHAN_UPLOAD_HOURS,
                        channel="stable"):
    """只上传翻译包并替换清单的 translation 字段，App 三层及其他字段原样保留。"""
    base = channel_base(base_url, channel)
    url = f"{base}/{MANIFEST}"
    r2 = R2(channel)
    previous, condition = r2.current(url)
    if previous is None:
        raise ValueError("R2 尚无 stable 清单，请先完成一次 App 发版再单独发布翻译包")
    with translation_zip.open("rb") as stream:
        translation = describe(stream)
    # 内容寻址命名，旧清单仍指向旧对象，CDN 不会把新旧内容混在同一地址下。
    name = f"translation-{translation['sha256']}.zip"
    translation["url"] = f"{base}/{name}"
    data = {**previous, "translation": translation}
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
    parse_previous_manifest(raw, url)

    r2.upload_file(translation_zip, name, translation, force)
    response = r2.request("HEAD", name)
    if response is None:
        raise ValueError(f"R2 未找到刚上传的 {name}")
    with response:
        check_object(response.headers, translation["size"], f"R2 对象 {name}")
    r2.upload_page(MANIFEST, raw, "application/json", **condition)
    verify_public(url, data)
    with open_update_url(translation["url"], head=True) as response:
        check_object(response.headers, translation["size"], f"公开地址 {translation['url']}")
    cleanup_stale(r2, data, previous, prefix=r2.prefix, base_url=base, orphan_hours=orphan_hours,
                  translation_only=True)
    print(f"翻译包已发布：{translation['url']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?")
    parser.add_argument("--version")
    notes = parser.add_mutually_exclusive_group()
    notes.add_argument("--notes")
    notes.add_argument("--notes-file", type=Path)
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--channel", choices=sorted(CHANNELS), default="stable")
    parser.add_argument("--translation-zip", type=Path)
    parser.add_argument("--portable-zip", type=Path)
    parser.add_argument("--installer", type=Path, help="同版本的 Windows 单用户安装包")
    parser.add_argument("--guide", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--translation-only", action="store_true",
                      help="只发布 --translation-zip 并更新线上清单的 translation 字段")
    mode.add_argument("--guide-only", action="store_true", help="核对线上稳定版本并只发布 --guide")
    parser.add_argument("--force-upload", action="store_true", help="覆盖 R2 上已有的同名翻译包或版本化安装包、便携包")
    parser.add_argument("--orphan-upload-hours", type=float,
                        help="中止超过该小时数的未完成分片上传（默认 24 小时）")
    args = parser.parse_args(argv)
    if args.orphan_upload_hours is not None and args.orphan_upload_hours <= 0:
        parser.error("--orphan-upload-hours 必须大于 0")
    release = (args.bundle, args.version, args.notes or args.notes_file, args.portable_zip, args.installer, args.guide)
    if args.guide_only:
        if (not args.guide or args.bundle or args.notes is not None or args.notes_file or args.portable_zip or args.installer
                or args.translation_zip or args.force_upload or args.orphan_upload_hours is not None):
            parser.error("--guide-only 需要 --guide，仅可另传 --version 和 --base-url")
    elif args.translation_only:
        if not args.translation_zip or any(release):
            parser.error("--translation-only 只接受 --translation-zip、--base-url、--force-upload 和 --orphan-upload-hours")
    elif not all(release[:3]):
        parser.error("完整发布需要 bundle、--version 和 --notes/--notes-file")
    elif args.installer and not args.portable_zip:
        parser.error("--installer 需同时提供 --portable-zip")
    elif args.force_upload and not args.portable_zip:
        parser.error("--force-upload 只能与 --translation-only 或 --portable-zip 一起使用")
    orphan_hours = args.orphan_upload_hours or ORPHAN_UPLOAD_HOURS
    try:
        if args.guide_only:
            publish_guide(args.guide, args.version, args.base_url, args.channel)
            return
        if args.translation_only:
            publish_translation(args.translation_zip, args.base_url, args.force_upload, orphan_hours, args.channel)
            return
        text = args.notes_file.read_text(encoding="utf-8-sig") if args.notes_file else args.notes
        publish(args.bundle, args.version, text, args.base_url, args.translation_zip, args.portable_zip, args.guide,
                orphan_hours, args.force_upload, args.channel, installer=args.installer)
    except (KeyError, OSError, HTTPException, ValueError, ElementTree.ParseError) as error:
        parser.exit(1, f"R2 发布或验证失败：{error}\n")


if __name__ == "__main__":
    main()
