"""在 urllib 的传输边界拦截请求，保留实际签名、重定向和 HTTP 状态处理。"""

from base64 import b64decode
from datetime import datetime, timedelta, timezone
from email.message import Message
from hashlib import md5, sha256
import hmac
from io import BytesIO
import json
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit
from urllib.request import HTTPSHandler
from xml.etree import ElementTree

import pytest

from tests.test_update_manifest import APP, DLL, DOCUMENT, MODELS, UPDATER, write
from tools.build_guide import build_guide
from tools.publish_r2 import cleanup_stale, main, publish, verify_public
from update import content_hash, parse_manifest

BASE = "https://updates.example.org/stable"
ACCOUNT = "a" * 32
HOST = f"{ACCOUNT}.r2.cloudflarestorage.com"
MANIFEST = "manifest.json"
PORTABLE = "GridStruct-V2-portable.zip"
S3 = "http://s3.amazonaws.com/doc/2006-03-01/"


def check_signature(req, payload):
    headers = {k.lower(): v for k, v in req.header_items()}
    digest = sha256(payload).hexdigest()
    assert headers["x-amz-content-sha256"] == digest
    date = headers["x-amz-date"]
    auth = headers["authorization"]
    scope = date[:8] + "/auto/s3/aws4_request"
    prefix = f"AWS4-HMAC-SHA256 Credential=test-key/{scope}, SignedHeaders="
    assert auth.startswith(prefix)
    signed, signature = auth[len(prefix):].split(", Signature=")
    names = signed.split(";")
    assert names == sorted(names)
    assert {"host", "x-amz-content-sha256", "x-amz-date"} <= set(names)
    path, _, query = req.selector.partition("?")
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
                     for k, v in sorted(parse_qsl(query, keep_blank_values=True)))
    canonical = f"{req.get_method()}\n{path}\n{query}\n"
    canonical += "".join(f"{name}:{headers[name]}\n" for name in names)
    canonical += f"\n{signed}\n{digest}"
    key = b"AWS4test-secret"
    for component in scope.split("/"):
        key = hmac.new(key, component.encode(), sha256).digest()
    message = f"AWS4-HMAC-SHA256\n{date}\n{scope}\n{sha256(canonical.encode()).hexdigest()}"
    assert hmac.new(key, message.encode(), sha256).hexdigest() == signature


def response(status, body=b"", **headers):
    reply = BytesIO(body)
    reply.status = reply.code = status
    reply.msg = "reply"
    reply.headers = Message()
    for key, value in headers.items():
        reply.headers[key] = value
    reply.info = lambda: reply.headers
    return reply


@pytest.fixture
def channel():
    return "stable"


@pytest.fixture
def site(tmp_path, monkeypatch, channel):
    bundle = tmp_path / "便携版"
    for path in (APP, DOCUMENT, UPDATER, DLL, *MODELS):
        write(bundle, path, path.encode())
    monkeypatch.setenv("R2_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("R2_BUCKET", "test-bucket")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    objects = {}
    metadata = {}
    requests = []
    faults = {}
    uploads = {}
    upload_times = {}
    bucket_page_size = [1000]

    def bucket_list(query):
        prefix = query.get("prefix", "")
        if "uploads" in query:
            items = sorted((f"{channel}/{key}", uid) for (key, uid) in uploads)
            items = [(key, uid) for key, uid in items if key.startswith(prefix)]
            key_marker = query.get("key-marker", "")
            uid_marker = query.get("upload-id-marker", "")
            if key_marker or uid_marker:
                items = [pair for pair in items if pair > (key_marker, uid_marker)]
            size = bucket_page_size[0]
            page = items[:size]
            truncated = len(items) > size
            root = ElementTree.Element("ListMultipartUploadsResult", xmlns=S3)
            ElementTree.SubElement(root, "IsTruncated").text = "true" if truncated else "false"
            if truncated and page:
                ElementTree.SubElement(root, "NextKeyMarker").text = page[-1][0]
                ElementTree.SubElement(root, "NextUploadIdMarker").text = page[-1][1]
            for full_key, uid in page:
                raw_name = full_key.removeprefix(f"{channel}/")
                node = ElementTree.SubElement(root, "Upload")
                ElementTree.SubElement(node, "Key").text = full_key
                ElementTree.SubElement(node, "UploadId").text = uid
                initiated = upload_times.get((raw_name, uid), datetime.now(timezone.utc))
                ElementTree.SubElement(node, "Initiated").text = initiated.isoformat().replace("+00:00", "Z")
            return "uploads-list", lambda: response(200, ElementTree.tostring(root))

        keys = sorted(f"{channel}/{name}" for name in objects if f"{channel}/{name}".startswith(prefix))
        size = bucket_page_size[0]
        start = int(query["continuation-token"]) if "continuation-token" in query else 0
        page = keys[start:start + size]
        truncated = start + size < len(keys)
        root = ElementTree.Element("ListBucketResult", xmlns=S3)
        ElementTree.SubElement(root, "IsTruncated").text = "true" if truncated else "false"
        if truncated:
            ElementTree.SubElement(root, "NextContinuationToken").text = str(start + size)
        for key in page:
            node = ElementTree.SubElement(root, "Contents")
            ElementTree.SubElement(node, "Key").text = key
        return "list", lambda: response(200, ElementTree.tostring(root))

    def multipart(req, method, name, query, body):
        # 分片请求按操作记录为 name?uploads / name?part1 / name?complete / name?abort。
        if method == "POST" and "uploads" in query:
            upload = f"upload {len(uploads)}/+"
            uploads[(name, upload)] = {}
            upload_times[(name, upload)] = datetime.now(timezone.utc)
            xml = f'<InitiateMultipartUploadResult xmlns="{S3}"><UploadId>{upload}</UploadId></InitiateMultipartUploadResult>'
            return "uploads", lambda: response(200, xml.encode())
        parts = uploads[(name, query["uploadId"])]
        if method == "PUT":
            number = int(query["partNumber"])

            def store():
                assert b64decode(req.get_header("Content-md5")) == md5(body).digest()
                parts[number] = body
                return response(200, ETag=f'"{md5(body).hexdigest()}"')
            return f"part{number}", store
        if method == "DELETE":
            def abort():
                del uploads[(name, query["uploadId"])]
                upload_times.pop((name, query["uploadId"]), None)
                return response(204)
            return "abort", abort

        def complete():
            listed = [(int(p.findtext(f"{{{S3}}}PartNumber")), p.findtext(f"{{{S3}}}ETag"))
                      for p in ElementTree.fromstring(body)]
            assert listed == [(n, f'"{md5(parts[n]).hexdigest()}"') for n in sorted(parts)]
            if req.get_header("If-none-match") == "*" and name in objects:
                return response(412)
            objects[name] = b"".join(parts[n] for n in sorted(parts))
            del uploads[(name, query["uploadId"])]
            upload_times.pop((name, query["uploadId"]), None)
            xml = f'<CompleteMultipartUploadResult xmlns="{S3}"><ETag>"m-{len(parts)}"</ETag></CompleteMultipartUploadResult>'
            return response(200, xml.encode())
        return "complete", complete

    def serve(self, req):
        target = urlsplit(req.full_url)
        api = target.hostname == HOST
        method = req.get_method()
        body = req.data or b""
        if not isinstance(body, bytes):
            body = body.read()
        handler = None
        query = dict(parse_qsl(target.query, keep_blank_values=True)) if target.query else {}
        if api and target.path == "/test-bucket":
            name, handler = bucket_list(query)
        else:
            name = target.path.removeprefix(f"/test-bucket/{channel}/") if api else target.path.rsplit("/", 1)[1]
            if query:
                operation, handler = multipart(req, method, name, query, body)
                name = f"{name}?{operation}"
        route = ("r2" if api else "public", method, name)
        requests.append((*route, req))
        if api:
            if target.path != "/test-bucket":
                assert target.path == f"/test-bucket/{channel}/{name.split('?')[0]}"
            check_signature(req, body)
        else:
            assert req.full_url == f"https://updates.example.org/{channel}/{name}"
            assert not req.has_header("Authorization")
        fault = faults.get(route) or faults.get((*route[:2], "*"))
        if isinstance(fault, list):
            fault = fault.pop(0) if fault else None
        if fault:
            return fault
        if handler:
            return handler()
        if method == "PUT":
            assert api and int(req.get_header("Content-length")) == len(body)
            objects[name] = body
            metadata[name] = {key: req.get_header(key) for key in ("Content-type", "Cache-control")}
            return response(200)
        if method == "DELETE":
            if name not in objects:
                return response(404)
            del objects[name]
            return response(204)
        if name not in objects:
            return response(404)
        content = objects[name]
        return response(200, content if method == "GET" else b"",
                        **{"Content-Length": str(len(content)), "ETag": '"previous"', **metadata.get(name, {})})

    monkeypatch.setattr(HTTPSHandler, "https_open", serve)
    args = [str(bundle), "--version", "2.1", "--notes", "说明", "--base-url", BASE]
    state = (uploads, upload_times, bucket_page_size)
    return args, objects, requests, faults, state


def _ops(requests):
    return [r[:3] for r in requests if r[2] not in ("list", "uploads-list")]


def test_upload_order_headers_and_repeat(site, tmp_path):
    args, objects, requests, _, _ = site
    portable = tmp_path / "full.zip"
    portable.write_bytes(b"first install")
    versioned = "GridStruct-V2-v2.1-portable.zip"
    main([*args, "--portable-zip", str(portable)])
    data = parse_manifest(objects[MANIFEST], f"{BASE}/{MANIFEST}")
    assert (data["version"], data["notes"]) == ("2.1", "说明")
    assert set(data) == {"schema", "version", "notes", "layers"}
    names = [f"{key}-{data['layers'][key]['sha256']}.zip" for key in ("app", "models", "runtime")]
    assert _ops(requests) == [
        ("r2", "GET", MANIFEST),
        *(("r2", method, name) for name in names for method in ("HEAD", "PUT")),
        ("r2", "HEAD", versioned), ("r2", "PUT", versioned),
        ("r2", "PUT", PORTABLE), ("r2", "PUT", MANIFEST),
        ("public", "GET", MANIFEST), *(("public", "HEAD", name) for name in names),
        ("public", "HEAD", versioned),
    ]
    # 清理列举必须严格发生在 manifest 写入与公开校验之后。
    put_idx = next(i for i, r in enumerate(requests) if r[:3] == ("r2", "PUT", MANIFEST))
    list_idx = next(i for i, r in enumerate(requests) if r[:3] == ("r2", "GET", "list"))
    uploads_idx = next(i for i, r in enumerate(requests) if r[:3] == ("r2", "GET", "uploads-list"))
    assert put_idx < list_idx < uploads_idx
    puts = {name: req for _, method, name, req in requests if method == "PUT"}
    for name in (*names, versioned):
        assert puts[name].get_header("Cache-control") == "public, max-age=31536000, immutable"
        assert puts[name].get_header("If-none-match") == "*"
    assert objects[versioned] == objects[PORTABLE] == portable.read_bytes()
    assert PORTABLE not in str(data) and versioned not in str(data)
    assert puts[PORTABLE].get_header("Cache-control") == "public, max-age=300"
    assert puts[PORTABLE].get_header("If-none-match") is None
    assert puts[MANIFEST].get_header("Cache-control") == "no-cache, max-age=60"
    assert puts[MANIFEST].get_header("Content-type") == "application/json; charset=utf-8"
    assert puts[MANIFEST].get_header("If-none-match") == "*"

    requests.clear()
    main(args)
    assert [name for _, method, name, _ in requests if method == "PUT"] == [MANIFEST]
    assert [name for host, method, name, _ in requests if (host, method) == ("r2", "HEAD")] == names
    assert next(req for _, m, _, req in requests if m == "PUT").get_header("If-match") == '"previous"'

    # 同大小版本化整包幂等跳过；只更新固定别名与清单。
    requests.clear()
    main([*args, "--portable-zip", str(portable)])
    assert [name for _, method, name, _ in requests if method == "PUT"] == [PORTABLE, MANIFEST]
    assert [name for host, method, name, _ in requests if (host, method) == ("r2", "HEAD")] == [*names, versioned]

    # 已有同名版本化整包且大小不同时，非强制模式拒绝覆盖并保留原清单。
    changed = tmp_path / "changed.zip"
    changed.write_bytes(b"different length payload")
    requests.clear()
    with pytest.raises(SystemExit) as error:
        main([*args, "--portable-zip", str(changed)])
    assert error.value.code == 1
    assert objects[versioned] == portable.read_bytes()
    assert not any(m == "PUT" and n == MANIFEST for _, m, n, _ in requests)


@pytest.mark.parametrize("channel, version", [("stable", "2.1.0"), ("beta", "2.1.0-rc.1")])
def test_installer_public_before_switch_and_keeps_manifest_schema(site, channel, version, tmp_path):
    args, objects, requests, _, _ = site
    args[2] = version
    name = f"GridStruct-V2-v{version}-Setup.exe"
    installer, portable, translation = tmp_path / name, tmp_path / "app.zip", tmp_path / "pack.zip"
    installer.write_bytes(b"MZ-installer")
    portable.write_bytes(b"portable")
    translation.write_bytes(b"translation")
    command = [*args, "--channel", channel, "--installer", str(installer),
               "--portable-zip", str(portable), "--translation-zip", str(translation)]
    main(command)
    manifest = parse_manifest(objects[MANIFEST], f"https://updates.example.org/{channel}/{MANIFEST}")
    assert set(manifest) == {"schema", "version", "notes", "layers", "translation"}
    assert manifest["version"] == version and set(manifest["layers"]) == {"app", "models", "runtime"}
    assert objects[manifest["translation"]["url"].rsplit("/", 1)[1]] == translation.read_bytes()
    assert objects[name] == installer.read_bytes()
    assert objects[f"GridStruct-V2-v{version}-portable.zip"] == portable.read_bytes()
    assert (PORTABLE in objects) == (channel == "stable")
    ops = _ops(requests)
    assert ops.index(("r2", "PUT", name)) < ops.index(("public", "HEAD", name)) < ops.index(("r2", "PUT", MANIFEST))
    put = next(req for _, method, key, req in requests if method == "PUT" and key == name)
    assert put.get_header("Content-type") == "application/octet-stream"
    assert put.get_header("Cache-control") == "public, max-age=31536000, immutable"
    assert put.get_header("If-none-match") == "*"
    requests.clear()
    main(command)
    assert ("r2", "PUT", name) not in _ops(requests) and ("public", "HEAD", name) in _ops(requests)


def test_installer_requires_portable_fallback_before_upload(site):
    args, _, requests, _, _ = site
    with pytest.raises(SystemExit) as error:
        main([*args, "--installer", "setup.exe"])
    assert error.value.code == 2 and not requests


@pytest.mark.parametrize("failure", ["missing", "size", "etag"])
def test_unavailable_installer_keeps_previous_release(site, tmp_path, failure):
    args, objects, requests, faults, _ = site
    main(args)
    previous = objects[MANIFEST]
    requests.clear()
    args[2] = "2.2.0"
    setup = tmp_path / "GridStruct-V2-v2.2.0-Setup.exe"
    setup.write_bytes(b"MZ")
    portable = tmp_path / "portable.zip"
    portable.write_bytes(b"zip")
    headers = {"Content-Length": "1" if failure == "size" else "2", "ETag": 'W/"weak"' if failure == "etag" else '"ok"'}
    faults["public", "HEAD", setup.name] = response(404 if failure == "missing" else 200, **headers)
    with pytest.raises(SystemExit) as error:
        main([*args, "--installer", str(setup), "--portable-zip", str(portable)])
    assert error.value.code == 1 and objects[MANIFEST] == previous
    assert not any(method == "DELETE" or (method == "PUT" and key in {MANIFEST, PORTABLE})
                   for _, method, key, _ in requests)


def test_publish_033_over_032_with_legacy_document(site, tmp_path, monkeypatch):
    args, objects, requests, _, _ = site
    bundle = Path(args[0])
    source = tmp_path / "离线包.zip"
    source.write_bytes(b"translation")
    publish(bundle, "0.3.2", "旧版", BASE, translation_zip=source)
    previous = json.loads(objects[MANIFEST])
    app = previous["layers"]["app"]
    legacy = "GridStruct-V2 识别文档.exe"
    app["files"][legacy] = app["files"].pop("GridStruct-Doc.exe")
    app["content_sha256"] = content_hash(app["files"])
    objects[MANIFEST] = json.dumps(previous).encode()

    write(bundle, DOCUMENT, b"new document executable")
    requests.clear()
    publish(bundle, "0.3.3", "新版", BASE)
    current = parse_manifest(objects[MANIFEST], f"{BASE}/{MANIFEST}")
    assert current["version"] == "0.3.3"
    assert set(current["layers"]["app"]["files"]) == {APP, "GridStruct-Doc.exe", UPDATER}
    assert current["translation"] == previous["translation"]
    put = next(req for _, method, name, req in requests if method == "PUT" and name == MANIFEST)
    assert put.get_header("If-match") == '"previous"'

    # 旧名只允许出现在待替换的清单中，构建结果混入旧名必须在上传前拒绝。
    requests.clear()
    app = current["layers"]["app"]
    app["files"][legacy] = app["files"]["GridStruct-Doc.exe"]
    app["content_sha256"] = content_hash(app["files"])
    monkeypatch.setattr("tools.publish_r2.build_release", lambda *args: current)
    with pytest.raises(ValueError, match="不属于便携版的文件"):
        publish(bundle, "0.3.3", "新版", BASE)
    assert [r[:3] for r in requests] == [("r2", "GET", MANIFEST)]


def test_upgrade_from_manifest_without_updater(site, tmp_path, monkeypatch):
    args, objects, requests, _, _ = site
    source = tmp_path / "离线包.zip"
    source.write_bytes(b"old")
    args[2] = "0.3.1"
    main([*args, "--translation-zip", str(source)])
    previous = json.loads(objects[MANIFEST])
    app = previous["layers"]["app"]
    del app["files"][UPDATER]
    app["content_sha256"] = content_hash(app["files"])
    objects[MANIFEST] = json.dumps(previous).encode()
    with pytest.raises(ValueError, match="缺少便携版入口"):
        verify_public(f"{BASE}/{MANIFEST}", previous)

    requests.clear()
    args[2] = "0.3.2"
    main(args)
    current = parse_manifest(objects[MANIFEST], f"{BASE}/{MANIFEST}")
    assert current["version"] == "0.3.2"
    assert UPDATER in current["layers"]["app"]["files"]
    assert current["translation"] == previous["translation"]
    put = next(req for _, m, n, req in requests if m == "PUT" and n == MANIFEST)
    assert put.get_header("If-match") == '"previous"'

    # 模拟构建产物也缺少更新器，必须在首次写入前拒绝。
    requests.clear()
    previous["version"] = "0.3.2"
    monkeypatch.setattr("tools.publish_r2.build_release", lambda *args: previous)
    with pytest.raises(SystemExit):
        main(args)
    assert [r[:3] for r in requests] == [("r2", "GET", MANIFEST)]


def test_translation_preserved_and_replaced(site, tmp_path):
    args, objects, requests, _, _ = site
    source = tmp_path / "离线包.zip"
    source.write_bytes(b"old")
    main([*args, "--translation-zip", str(source)])
    data = json.loads(objects[MANIFEST])
    entry = data["translation"]
    name = entry["url"].rsplit("/", 1)[1]
    assert objects[name] == b"old"
    assert [n for _, m, n, _ in requests if m == "PUT"][-2:] == [name, MANIFEST]
    entry["description"] = "保留扩展字段"
    objects[MANIFEST] = json.dumps(data).encode()
    requests.clear()
    main(args)
    assert json.loads(objects[MANIFEST])["translation"] == entry
    assert _ops(requests)[-1][:3] == ("public", "HEAD", name)
    source.write_bytes(b"new")
    main([*args, "--translation-zip", str(source)])
    new = json.loads(objects[MANIFEST])["translation"]
    assert new["sha256"] == sha256(b"new").hexdigest()
    assert objects[new["url"].rsplit("/", 1)[1]] == b"new"
    assert objects[name] == b"old"


@pytest.mark.parametrize("method,status", [("GET", 403), ("HEAD", 500), ("HEAD", 200),
                                            ("PUT", 503), ("GET", 302)])
def test_abort_before_manifest(site, method, status):
    args, objects, requests, faults, _ = site
    faults["r2", method, "*"] = response(status, Location="https://other.example.org/leak")
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 1
    assert MANIFEST not in objects
    assert all(req.host == HOST for *_, req in requests)


def test_retry_after_interrupted_release(site, tmp_path):
    args, objects, requests, faults, _ = site
    archive = tmp_path / "portable.zip"
    archive.write_bytes(b"complete")
    args.extend(["--portable-zip", str(archive)])
    faults["r2", "PUT", PORTABLE] = response(503)
    with pytest.raises(SystemExit):
        main(args)
    assert len(objects) == 4 and "GridStruct-V2-v2.1-portable.zip" in objects and MANIFEST not in objects
    requests.clear()
    faults.clear()
    main(args)
    assert [n for _, m, n, _ in requests if m == "PUT"] == [PORTABLE, MANIFEST]


def test_reject_older_release_and_concurrent_overwrite(site):
    args, objects, requests, faults, _ = site
    main(args)
    previous = objects[MANIFEST]
    requests.clear()
    args[2] = "2.0"
    with pytest.raises(SystemExit):
        main(args)
    assert [r[:3] for r in requests] == [("r2", "GET", MANIFEST)]
    args[2] = "2.2"
    faults["r2", "PUT", MANIFEST] = response(412)
    with pytest.raises(SystemExit):
        main(args)
    assert objects[MANIFEST] == previous


def test_same_origin_redirect_keeps_head(site):
    args, objects, requests, faults, _ = site
    main(args)
    layer = json.loads(objects[MANIFEST])["layers"]["app"]
    name = layer["url"].rsplit("/", 1)[1]
    objects["alias.zip"] = objects[name]
    faults["public", "HEAD", name] = response(302, Location=f"{BASE}/alias.zip")
    main(args)
    assert ("public", "HEAD", "alias.zip") in [r[:3] for r in requests]


@pytest.mark.parametrize("fault", ["missing", "wrong_size", "cross_origin", "stale", "partial"])
def test_public_failure_exits(site, fault):
    args, objects, requests, faults, _ = site
    if fault == "stale":
        main(args)
        faults["public", "GET", MANIFEST] = response(200, objects[MANIFEST])
        args[2] = "2.2"
    else:
        faults["public", "HEAD", "*"] = {
            "missing": response(404),
            "wrong_size": response(200, **{"Content-Length": "1"}),
            "cross_origin": response(302, Location="https://other.example.org/zip"),
            "partial": response(206),
        }[fault]
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 1 and MANIFEST in objects
    assert all(req.host in {HOST, "updates.example.org"} for *_, req in requests)


def test_guide(site, tmp_path):
    args, objects, requests, _, _ = site
    guide = tmp_path / "guide.html"
    build_guide(guide, version="2.1")
    main([*args, "--guide", str(guide)])
    html = objects["guide.html"].decode()
    assert 'href="https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md"' in html
    assert html.count('href="https://gridstruct.clayclay.cc/download"') == 2
    assert html.count('href="https://gridstruct.clayclay.cc/download/installer"') == 1
    assert "curl.exe -L -o GridStruct-V2-portable.zip https://gridstruct.clayclay.cc/download/portable</code>" in html
    assert "GridStruct-V2-v" not in html and "-C -" not in html
    assert "<details " in html and "<details open" not in html
    assert all(word in html for word in ("截图与贴图", "二维码", "离线解码", "主动点击", "HTTP(S)", "系统默认浏览器"))
    assert all(word in html for word in ("卸载", "关闭开机自启", "系统托盘", "删除便携程序目录", "user-data", "不上传"))
    assert '<meta name="color-scheme" content="light">' in html
    assert all(word in html for word in ("Alt+1", "Alt+2", "Alt+4", "Alt+T", "离线翻译", "增量更新", "识别文档"))
    puts = {name: req for _, method, name, req in requests if method == "PUT"}
    assert puts["guide.html"].get_header("Content-type") == "text/html; charset=utf-8"
    assert puts["guide.html"].get_header("Cache-control") == puts[MANIFEST].get_header("Cache-control")
    assert puts["guide.html"].get_header("Cache-control") == "no-cache, max-age=60"
    ops = _ops(requests)
    index = ops.index(("r2", "PUT", "guide.html"))
    assert ops[index + 1:index + 3] == [("public", "GET", "guide.html"), ("r2", "PUT", MANIFEST)]


@pytest.fixture
def guide_only(site, tmp_path):
    args, objects, requests, _, _ = site
    main(args)
    objects["GridStruct-V2-v2.1-portable.zip"] = b"stable"
    objects["GridStruct-V2-v1.0-portable.zip"] = b"old"
    requests.clear()
    guide = tmp_path / "guide.html"
    build_guide(guide, "2.1", BASE)
    return ["--guide-only", "--base-url", BASE, "--guide", str(guide)]


@pytest.mark.parametrize("version", [[], ["--version", "2.1"]])
def test_guide_only_publishes_exactly_one_page(site, guide_only, version):
    _, objects, requests, _, _ = site
    before = objects.copy()
    main([*guide_only, *version])
    assert objects == {**before, "guide.html": Path(guide_only[-1]).read_bytes()}
    assert [r[:3] for r in requests] == [
        ("public", "GET", MANIFEST), ("public", "HEAD", "GridStruct-V2-v2.1-portable.zip"),
        ("r2", "PUT", "guide.html"), ("public", "GET", "guide.html"),
    ]
    put = requests[2][3]
    assert put.get_header("Content-type") == "text/html; charset=utf-8"
    assert put.get_header("Cache-control") == "no-cache, max-age=60"


@pytest.mark.parametrize("fault", ["version", "stale_page", "manifest", "zip_missing", "zip_partial"])
def test_guide_only_preflight_never_writes(site, guide_only, fault):
    _, objects, requests, faults, _ = site
    before = objects.copy()
    if fault == "version":
        guide_only.extend(["--version", "2.1.0"])
    elif fault == "stale_page":
        page = Path(guide_only[-1])
        page.write_bytes(page.read_bytes().replace(b"https://gridstruct.clayclay.cc/download",
                                                   f"{BASE}/GridStruct-V2-v1.0-portable.zip".encode()))
    elif fault == "manifest":
        faults["public", "GET", MANIFEST] = response(200, b'{"version": "2.1"}')
    else:
        faults["public", "HEAD", "GridStruct-V2-v2.1-portable.zip"] = response(404 if fault == "zip_missing" else 206)
    with pytest.raises(SystemExit) as error:
        main(guide_only)
    assert error.value.code == 1
    assert objects == before
    assert all(r[0] == "public" for r in requests)


@pytest.mark.parametrize("fault", ["content", "type", "cache", "status", "newline"])
def test_guide_readback(site, guide_only, fault):
    _, objects, requests, faults, _ = site
    raw = Path(guide_only[-1]).read_bytes()
    headers = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache, max-age=60"}
    if fault == "type":
        headers["Content-Type"] = "text/html"
    elif fault == "cache":
        headers["Cache-Control"] = "public, max-age=300"
    body = raw[:-1] if fault == "content" else raw.replace(b"\n", b"\r\n")
    faults["public", "GET", "guide.html"] = response(206 if fault == "status" else 200, body, **headers)
    before = objects.copy()
    if fault == "newline":
        main(guide_only)
    else:
        with pytest.raises(SystemExit) as error:
            main(guide_only)
        assert error.value.code == 1
    assert objects == {**before, "guide.html": raw}
    assert [r[:3] for r in requests if r[0] == "r2"] == [("r2", "PUT", "guide.html")]


def test_full_publish_stops_before_manifest_on_stale_guide(site, guide_only):
    args, objects, requests, faults, _ = site
    faults["public", "GET", "guide.html"] = response(200, b"old", **{
        "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache, max-age=60",
    })
    with pytest.raises(SystemExit) as error:
        main([*args, "--guide", guide_only[-1]])
    assert error.value.code == 1
    assert [r[:3] for r in requests if r[1] in ("PUT", "DELETE")] == [("r2", "PUT", "guide.html")]


@pytest.mark.parametrize("extra", [
    [], ["bundle"], ["--translation-only"], ["--translation-zip", "pack.zip"], ["--portable-zip", "full.zip"],
    ["--installer", "setup.exe"],
    ["--notes", ""], ["--notes-file", "notes.md"], ["--force-upload"], ["--orphan-upload-hours", "24"],
])
def test_guide_only_rejects_conflicting_options(site, extra):
    _, _, requests, _, _ = site
    options = ["--guide", "guide.html", *extra] if extra else []
    with pytest.raises(SystemExit) as error:
        main(["--guide-only", *options])
    assert error.value.code == 2
    assert not requests


@pytest.fixture
def multipart(site, tmp_path, monkeypatch):
    # 阈值和分片调小到字节级，真实分片逻辑不变：12 字节切为 5、5、2 三片。
    monkeypatch.setattr("tools.publish_r2.MULTIPART_THRESHOLD", 8)
    monkeypatch.setattr("tools.publish_r2.PART_SIZE", 5)
    sleeps = []
    monkeypatch.setattr("tools.publish_r2.sleep", sleeps.append)
    args, objects, requests, faults, _ = site
    main(args)
    requests.clear()
    pack = tmp_path / "translation.zip"
    pack.write_bytes(b"translation!")
    name = f"translation-{sha256(pack.read_bytes()).hexdigest()}.zip"
    command = ["--translation-only", "--translation-zip", str(pack), "--base-url", BASE]
    return command, name, sleeps


def test_translation_only_multipart_keeps_release(site, multipart):
    args, objects, requests, faults, _ = site
    command, name, _ = multipart
    before = json.loads(objects[MANIFEST])
    main(command)
    after = json.loads(objects[MANIFEST])
    assert objects[name] == b"translation!"
    assert after == {**before, "translation": {"size": 12, "sha256": sha256(b"translation!").hexdigest(),
                                               "url": f"{BASE}/{name}"}}
    assert list(after) == [*before, "translation"]
    layers = [layer["url"].rsplit("/", 1)[1] for layer in before["layers"].values()]
    assert _ops(requests) == [
        ("r2", "GET", MANIFEST), ("r2", "HEAD", name), ("r2", "POST", f"{name}?uploads"),
        *((("r2", "PUT", f"{name}?part{n}")) for n in (1, 2, 3)),
        ("r2", "POST", f"{name}?complete"), ("r2", "HEAD", name), ("r2", "PUT", MANIFEST),
        ("public", "GET", MANIFEST), *(("public", "HEAD", layer) for layer in layers),
        ("public", "HEAD", name), ("public", "HEAD", name),
    ]
    sent = {r[2]: r[3] for r in requests if r[0] == "r2"}
    assert sent[f"{name}?uploads"].get_header("Content-type") == "application/zip"
    assert sent[f"{name}?uploads"].get_header("Cache-control") == "public, max-age=31536000, immutable"
    assert sent[f"{name}?complete"].get_header("If-none-match") == "*"
    assert sent[MANIFEST].get_header("If-match") == '"previous"'
    assert [len(sent[f"{name}?part{n}"].data) for n in (1, 2, 3)] == [5, 5, 2]
    assert not any(r[1] == "PUT" and r[2].startswith(("app-", "models-", "runtime-")) for r in requests)

    # 同大小对象已存在时只回写清单；--force-upload 才重新分片覆盖且不带 If-None-Match。
    requests.clear()
    main(command)
    assert [r[2] for r in requests if r[0] == "r2" and r[1] in ("PUT", "POST")] == [MANIFEST]
    requests.clear()
    main([*command, "--force-upload"])
    sent = {r[2]: r[3] for r in requests if r[0] == "r2"}
    assert [r[:3] for r in requests][:2] == [("r2", "GET", MANIFEST), ("r2", "POST", f"{name}?uploads")]
    assert f"{name}?complete" in sent and sent[f"{name}?complete"].get_header("If-none-match") is None
    assert json.loads(objects[MANIFEST]) == after


def test_part_retry_then_abort(site, multipart):
    args, objects, requests, faults, _ = site
    command, name, sleeps = multipart
    faults["r2", "PUT", f"{name}?part2"] = [response(503)]
    main(command)
    assert [r[2] for r in requests].count(f"{name}?part2") == 2 and sleeps == [1]
    assert objects[name] == b"translation!"

    del objects[name]
    before = objects[MANIFEST]
    for fault in (response(503), response(200, f'<Error xmlns="{S3}"><Code>InternalError</Code></Error>'.encode())):
        requests.clear()
        key = ("r2", "PUT", f"{name}?part2") if fault.status == 503 else ("r2", "POST", f"{name}?complete")
        faults.clear()
        faults[key] = fault
        with pytest.raises(SystemExit) as error:
            main(command)
        assert error.value.code == 1
        assert [r[2] for r in requests][-1] == f"{name}?abort"
        assert name not in objects and objects[MANIFEST] == before
        assert not any(r[2] == MANIFEST and r[1] == "PUT" for r in requests)


def test_translation_only_conflicts_and_guards(site, multipart, tmp_path):
    args, objects, requests, faults, _ = site
    command, name, _ = multipart
    before = objects[MANIFEST]
    faults["r2", "PUT", MANIFEST] = response(412)
    with pytest.raises(SystemExit) as error:
        main(command)
    assert error.value.code == 1 and objects[MANIFEST] == before

    faults.clear()
    # 公开清单校验的第一次 HEAD 正常，强 ETag 复核拿到弱 ETag 必须失败。
    faults["public", "HEAD", name] = [None, response(200, **{"Content-Length": "12", "ETag": 'W/"weak"'})]
    with pytest.raises(SystemExit):
        main(command)

    del objects[MANIFEST]
    requests.clear()
    with pytest.raises(SystemExit):
        main(command)
    assert [r[:3] for r in requests] == [("r2", "GET", MANIFEST)]

    for extra in (["--version", "2.1"], ["--portable-zip", "x.zip"], ["--installer", "setup.exe"], [args[0]]):
        with pytest.raises(SystemExit) as error:
            main([*command, *extra])
        assert error.value.code == 2
    for argv in (["--translation-only", "--base-url", BASE], [*args, "--force-upload"], ["--version", "2.1"]):
        with pytest.raises(SystemExit) as error:
            main(argv)
        assert error.value.code == 2


def test_release_large_layers_use_multipart(site, monkeypatch):
    args, objects, requests, faults, _ = site
    monkeypatch.setattr("tools.publish_r2.MULTIPART_THRESHOLD", 1)
    monkeypatch.setattr("tools.publish_r2.PART_SIZE", 8)
    main(args)
    data = json.loads(objects[MANIFEST])
    for layer in data["layers"].values():
        name = layer["url"].rsplit("/", 1)[1]
        assert sha256(objects[name]).hexdigest() == layer["sha256"]
        complete = next(req for _, m, n, req in requests if n == f"{name}?complete")
        assert complete.get_header("If-none-match") == "*"
    requests.clear()
    main(args)
    assert [n for _, m, n, _ in requests if m in ("PUT", "POST")] == [MANIFEST]


def test_versioned_portable_multipart_and_force_upload(site, tmp_path, monkeypatch):
    args, objects, requests, _, _ = site
    monkeypatch.setattr("tools.publish_r2.MULTIPART_THRESHOLD", 8)
    monkeypatch.setattr("tools.publish_r2.PART_SIZE", 5)
    portable = tmp_path / "portable-full.zip"
    portable.write_bytes(b"portable-zip")
    setup = tmp_path / "GridStruct-V2-v2.1-Setup.exe"
    setup.write_bytes(b"MZ-installer")
    versioned = "GridStruct-V2-v2.1-portable.zip"
    command = [*args, "--portable-zip", str(portable), "--installer", str(setup)]
    main(command)
    sent = {r[2]: r[3] for r in requests if r[0] == "r2"}
    assert objects[versioned] == objects[PORTABLE] == b"portable-zip"
    assert objects[setup.name] == setup.read_bytes()
    assert sent[f"{setup.name}?uploads"].get_header("Content-type") == "application/octet-stream"
    assert sent[f"{setup.name}?uploads"].get_header("Cache-control") == "public, max-age=31536000, immutable"
    assert sent[f"{setup.name}?complete"].get_header("If-none-match") == "*"
    assert sent[f"{versioned}?uploads"].get_header("Cache-control") == "public, max-age=31536000, immutable"
    assert sent[f"{versioned}?complete"].get_header("If-none-match") == "*"
    assert sent[f"{PORTABLE}?uploads"].get_header("Cache-control") == "public, max-age=300"
    assert sent[f"{PORTABLE}?complete"].get_header("If-none-match") is None

    # --force-upload 跳过 HEAD 且不带 If-None-Match，允许重新分片覆盖版本化整包。
    portable.write_bytes(b"portable-v2!")
    requests.clear()
    main([*command, "--force-upload"])
    sent = {r[2]: r[3] for r in requests if r[0] == "r2"}
    assert ("r2", "HEAD", versioned) not in [r[:3] for r in requests]
    assert f"{versioned}?uploads" in sent
    assert sent[f"{versioned}?complete"].get_header("If-none-match") is None
    assert objects[versioned] == objects[PORTABLE] == b"portable-v2!"


def test_cleanup_preserves_current_previous_and_custom_objects(site, tmp_path):
    args, objects, requests, _, state = site
    _, _, bucket_page_size = state
    bucket_page_size[0] = 2
    bundle = Path(args[0])
    old_trans = tmp_path / "t1.zip"
    old_trans.write_bytes(b"t1")
    mid_trans = tmp_path / "t2.zip"
    mid_trans.write_bytes(b"t2")
    new_trans = tmp_path / "t3.zip"
    new_trans.write_bytes(b"t3")
    guide = tmp_path / "guide.html"
    guide.write_text("<html></html>", encoding="utf-8")
    portable_1 = tmp_path / "portable-1.zip"
    portable_1.write_bytes(b"full-v1")
    portable_2 = tmp_path / "portable-2.zip"
    portable_2.write_bytes(b"full-v2")
    portable_3 = tmp_path / "portable-3.zip"
    portable_3.write_bytes(b"full-v3")

    # v1 -> v2 -> v3，确保只有 v1（N-2）的层包、翻译包与版本化整包被清理，v2（N-1）与 v3（N）全部保留。
    publish(bundle, "1.0", "v1", BASE, translation_zip=old_trans, portable_zip=portable_1, guide=guide)
    v1 = json.loads(objects[MANIFEST])
    v1_app = v1["layers"]["app"]["url"].rsplit("/", 1)[1]
    v1_trans = v1["translation"]["url"].rsplit("/", 1)[1]
    v1_portable = "GridStruct-V2-v1.0-portable.zip"

    write(bundle, APP, b"app-v2")
    publish(bundle, "2.0", "v2", BASE, translation_zip=mid_trans, portable_zip=portable_2)
    v2 = json.loads(objects[MANIFEST])
    v2_app = v2["layers"]["app"]["url"].rsplit("/", 1)[1]
    v2_trans = v2["translation"]["url"].rsplit("/", 1)[1]
    v2_portable = "GridStruct-V2-v2.0-portable.zip"

    for version in ("1.0", "2.0", "3.0"):
        objects[f"GridStruct-V2-v{version}-Setup.exe"] = b"MZ"

    # 放入绝不能删除的自定义/异常命名对象。
    protected_custom = (
        "custom.zip",
        "notes.txt",
        "app-not-a-hash.zip",
        f"app-{'a' * 63}.zip",
        f"app-{'A' * 64}.zip",
        f"backup/app-{'b' * 64}.zip",
        "GridStruct-V2-v0.4.0-rc1-portable.zip",
        "GridStruct-V2-v1.2.3.4-portable.zip",
        "backup/GridStruct-V2-v1.0-portable.zip",
        "backup/GridStruct-V2-v1.0-Setup.exe",
        "GridStruct-V2-v1.0-Setup.exe.sha256",
        "GridStruct-V2-v1.0-Other.exe",
    )
    for name in protected_custom:
        objects[name] = b"keep"

    write(bundle, APP, b"app-v3")
    requests.clear()
    publish(bundle, "3.0", "v3", BASE, translation_zip=new_trans, portable_zip=portable_3)
    v3 = json.loads(objects[MANIFEST])
    v3_app = v3["layers"]["app"]["url"].rsplit("/", 1)[1]
    v3_trans = v3["translation"]["url"].rsplit("/", 1)[1]
    v3_portable = "GridStruct-V2-v3.0-portable.zip"

    # 验证分页确实触发了多次 ListObjectsV2。
    assert [r[:3] for r in requests].count(("r2", "GET", "list")) > 1
    assert v1_app not in objects and v1_trans not in objects and v1_portable not in objects
    assert "GridStruct-V2-v1.0-Setup.exe" not in objects
    assert {"GridStruct-V2-v2.0-Setup.exe", "GridStruct-V2-v3.0-Setup.exe"} <= objects.keys()
    for name in (MANIFEST, PORTABLE, "guide.html", v2_app, v2_trans, v2_portable,
                 v3_app, v3_trans, v3_portable, *protected_custom):
        assert name in objects, name
    for key in ("models", "runtime"):
        assert v3["layers"][key]["url"].rsplit("/", 1)[1] in objects


def test_cleanup_translation_only_keeps_layers_and_prev_translation(site, tmp_path):
    args, objects, requests, _, _ = site
    bundle = Path(args[0])
    t1 = tmp_path / "t1.zip"
    t1.write_bytes(b"t1")
    t2 = tmp_path / "t2.zip"
    t2.write_bytes(b"t2")
    t3 = tmp_path / "t3.zip"
    t3.write_bytes(b"t3")

    publish(bundle, "1.0", "v1", BASE, translation_zip=t1)
    m1 = json.loads(objects[MANIFEST])
    t1_name = m1["translation"]["url"].rsplit("/", 1)[1]
    layer_names = [layer["url"].rsplit("/", 1)[1] for layer in m1["layers"].values()]

    main(["--translation-only", "--translation-zip", str(t2), "--base-url", BASE])
    t2_name = json.loads(objects[MANIFEST])["translation"]["url"].rsplit("/", 1)[1]
    # 首次替换：保留上一版 t1 和新版 t2 及全部层包。
    assert t1_name in objects and t2_name in objects
    assert all(name in objects for name in layer_names)

    main(["--translation-only", "--translation-zip", str(t3), "--base-url", BASE])
    t3_name = json.loads(objects[MANIFEST])["translation"]["url"].rsplit("/", 1)[1]
    # 第二次替换：清理 t1，严格保留 t2（上一版）、t3（当前版）与全部层包。
    assert t1_name not in objects
    assert t2_name in objects and t3_name in objects
    assert all(name in objects for name in layer_names)


def test_cleanup_aborts_only_expired_multipart_uploads(site):
    args, objects, requests, _, state = site
    uploads, upload_times, bucket_page_size = state
    bucket_page_size[0] = 1
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    stale_1 = (f"translation-{'1' * 64}.zip", "old-1")
    stale_2 = (f"app-{'2' * 64}.zip", "old-2")
    stale_3 = ("GridStruct-V2-v0.3.4-portable.zip", "old-3")
    stale_4 = ("GridStruct-V2-v0.3.4-beta.1-Setup.exe", "old-4")
    fresh = (f"translation-{'3' * 64}.zip", "new-1")
    boundary = (f"runtime-{'4' * 64}.zip", "edge-1")
    for pair, age in ((stale_1, 25), (stale_2, 48), (stale_3, 30), (stale_4, 25), (fresh, 2), (boundary, 24)):
        uploads[pair] = {}
        upload_times[pair] = now - timedelta(hours=age)

    from tools.publish_r2 import R2

    deleted, aborted = cleanup_stale(R2(), None, None, orphan_hours=24, now=now)
    assert deleted == []
    assert set(aborted) == {stale_1, stale_2, stale_3, stale_4}
    assert stale_1 not in uploads and stale_2 not in uploads and stale_3 not in uploads
    assert fresh in uploads and boundary in uploads
    assert [r[:3] for r in requests].count(("r2", "GET", "uploads-list")) >= 5


def test_cleanup_failure_does_not_break_release(site, capsys):
    args, objects, requests, faults, _ = site
    faults["r2", "GET", "list"] = response(503)
    faults["r2", "GET", "uploads-list"] = response(500)
    main(args)
    data = json.loads(objects[MANIFEST])
    assert data["version"] == "2.1"
    out = capsys.readouterr().out
    assert "::warning::" in out

    # 单对象删除失败同样只发告警，不回滚或炸毁正式发版。
    stale_name = f"app-{'0' * 64}.zip"
    objects[stale_name] = b"old"
    faults.clear()
    faults["r2", "DELETE", stale_name] = response(503)
    args[2] = "2.2"
    main(args)
    assert json.loads(objects[MANIFEST])["version"] == "2.2"
    assert stale_name in objects
    assert "::warning::" in capsys.readouterr().out


def test_orphan_upload_hours_validation(site):
    args, *_ = site
    for bad in ("0", "-1"):
        with pytest.raises(SystemExit) as error:
            main([*args, "--orphan-upload-hours", bad])
        assert error.value.code == 2


def test_cleanup_translation_only_never_deletes_old_layers_or_non_translation_uploads(site, tmp_path):
    args, objects, requests, _, state = site
    uploads, upload_times, _ = state
    bundle = Path(args[0])
    t1 = tmp_path / "t1.zip"
    t1.write_bytes(b"t1")
    t2 = tmp_path / "t2.zip"
    t2.write_bytes(b"t2")

    publish(bundle, "1.0", "v1", BASE, translation_zip=t1)
    # 放入已不在清单里的 N-2 旧 App 层包、旧版本化整包及超时分片上传。
    orphan_app = f"app-{'9' * 64}.zip"
    orphan_models = f"models-{'8' * 64}.zip"
    orphan_portable = "GridStruct-V2-v0.1.0-portable.zip"
    objects[orphan_app] = b"old-app"
    objects[orphan_models] = b"old-models"
    objects[orphan_portable] = b"old-portable"
    objects["GridStruct-V2-v0.1.0-Setup.exe"] = b"old-setup"
    objects[PORTABLE] = b"alias"
    old_app_upload = (f"app-{'7' * 64}.zip", "app-up")
    old_portable_upload = ("GridStruct-V2-v0.2.0-portable.zip", "portable-up")
    old_trans_upload = (f"translation-{'6' * 64}.zip", "trans-up")
    past = datetime.now(timezone.utc) - timedelta(hours=48)
    for pair in (old_app_upload, old_portable_upload, old_trans_upload):
        uploads[pair] = {}
        upload_times[pair] = past

    main(["--translation-only", "--translation-zip", str(t2), "--base-url", BASE])
    assert orphan_app in objects and orphan_models in objects
    assert orphan_portable in objects and PORTABLE in objects
    assert "GridStruct-V2-v0.1.0-Setup.exe" in objects
    assert old_app_upload in uploads and old_portable_upload in uploads
    assert old_trans_upload not in uploads


def test_cleanup_generic_prereleases(site):
    from tools.publish_r2 import R2

    _, objects, *_ = site
    stale = {"GridStruct-V2-v1.2.3-alpha.1-Setup.exe", "GridStruct-V2-v1.2.3-preview.1.2-portable.zip"}
    custom = "GridStruct-V2-v1.2.3-preview.1.extra-portable.zip"
    for name in (*stale, custom):
        objects[name] = b"old"
    deleted, _ = cleanup_stale(R2(), None, base_url=BASE)
    assert set(deleted) == stale
    assert custom in objects


def test_cleanup_protects_urls_with_query_and_fragment(site):
    args, objects, *_ = site
    from tools.publish_r2 import R2

    app_name = f"app-{'a' * 64}.zip"
    trans_name = f"translation-{'b' * 64}.zip"
    stale_name = f"app-{'c' * 64}.zip"
    for name in (app_name, trans_name, stale_name):
        objects[name] = b"zip"
    current = {
        "layers": {"app": {"url": f"{BASE}/{app_name}?v=2.1#sha"}},
        "translation": {"url": f"{BASE}/{trans_name}?token=ok#pack"},
    }
    deleted, aborted = cleanup_stale(R2(), current, None, base_url=BASE)
    assert deleted == [stale_name]
    assert aborted == []
    assert app_name in objects and trans_name in objects and stale_name not in objects


def test_cleanup_skips_unmanaged_expired_multipart_uploads(site):
    args, objects, requests, _, state = site
    uploads, upload_times, _ = state
    from tools.publish_r2 import R2

    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    past = now - timedelta(hours=72)
    managed = (f"app-{'d' * 64}.zip", "managed-1")
    unmanaged = (
        ("archive/custom.zip", "u-1"),
        ("guide.html", "u-2"),
        (PORTABLE, "u-3"),
    )
    for pair in (managed, *unmanaged):
        uploads[pair] = {}
        upload_times[pair] = past

    _, aborted = cleanup_stale(R2(), None, None, base_url=BASE, orphan_hours=24, now=now)
    assert aborted == [managed]
    assert managed not in uploads
    for pair in unmanaged:
        assert pair in uploads


def test_list_endpoints_return_empty_on_404(site, capsys):
    args, objects, requests, faults, _ = site
    faults["r2", "GET", "list"] = response(404)
    faults["r2", "GET", "uploads-list"] = response(404)
    from tools.publish_r2 import R2

    r2 = R2()
    assert r2.list_objects() == []
    assert r2.list_multipart_uploads() == []
    deleted, aborted = cleanup_stale(r2, None, None, base_url=BASE)
    assert (deleted, aborted) == ([], [])
    assert "::warning::" not in capsys.readouterr().out


def test_rerun_same_version_preserves_previous_release_objects(site, tmp_path):
    args, objects, requests, faults, state = site
    uploads, upload_times, _ = state
    bundle = Path(args[0])
    portable_1 = tmp_path / "p1.zip"
    portable_1.write_bytes(b"portable-1")
    portable_2 = tmp_path / "p2.zip"
    portable_2.write_bytes(b"portable-2")
    t1 = tmp_path / "t1.zip"
    t1.write_bytes(b"trans-1")

    publish(bundle, "1.0", "v1", BASE, translation_zip=t1, portable_zip=portable_1)
    v1 = json.loads(objects[MANIFEST])
    v1_app = v1["layers"]["app"]["url"].rsplit("/", 1)[1]
    v1_trans = v1["translation"]["url"].rsplit("/", 1)[1]
    v1_portable = "GridStruct-V2-v1.0-portable.zip"
    v2_portable = "GridStruct-V2-v2.0-portable.zip"

    # 1.0 -> 2.0 首发写入 manifest(2.0) 后公开校验失败，再重跑 2.0 时不得误删 1.0 的整包和层包。
    write(bundle, APP, b"app-v2")
    faults["public", "HEAD", v2_portable] = response(503)
    with pytest.raises(SystemExit) as error:
        main([str(bundle), "--version", "2.0", "--notes", "v2", "--base-url", BASE, "--portable-zip", str(portable_2)])
    assert error.value.code == 1
    assert json.loads(objects[MANIFEST])["version"] == "2.0"

    stale_upload = ("GridStruct-V2-v0.9-portable.zip", "stale-1")
    uploads[stale_upload] = {}
    upload_times[stale_upload] = datetime.now(timezone.utc) - timedelta(hours=30)

    faults.clear()
    requests.clear()
    publish(bundle, "2.0", "v2", BASE, portable_zip=portable_2)
    assert v1_portable in objects and v1_app in objects and v1_trans in objects
    assert v2_portable in objects and PORTABLE in objects
    assert not any(m == "DELETE" and "?" not in n for _, m, n, _ in requests)
    assert stale_upload not in uploads


def test_rerun_same_translation_preserves_previous_translation(site, tmp_path):
    args, objects, requests, faults, state = site
    uploads, upload_times, _ = state
    bundle = Path(args[0])
    t1 = tmp_path / "t1.zip"
    t1.write_bytes(b"t1")
    t2 = tmp_path / "t2.zip"
    t2.write_bytes(b"t2")

    publish(bundle, "1.0", "v1", BASE, translation_zip=t1)
    t1_name = json.loads(objects[MANIFEST])["translation"]["url"].rsplit("/", 1)[1]
    t2_name = f"translation-{sha256(b't2').hexdigest()}.zip"

    # 写入 t2 清单后公开校验失败，重跑同一 t2（含 --force-upload）时必须保留上一版 t1。
    faults["public", "HEAD", t2_name] = response(503)
    with pytest.raises(SystemExit) as error:
        main(["--translation-only", "--translation-zip", str(t2), "--base-url", BASE])
    assert error.value.code == 1
    assert json.loads(objects[MANIFEST])["translation"]["url"].endswith(t2_name)

    stale_trans = (f"translation-{'5' * 64}.zip", "stale-t")
    stale_app = (f"app-{'4' * 64}.zip", "stale-a")
    past = datetime.now(timezone.utc) - timedelta(hours=30)
    for pair in (stale_trans, stale_app):
        uploads[pair] = {}
        upload_times[pair] = past

    faults.clear()
    requests.clear()
    main(["--translation-only", "--translation-zip", str(t2), "--base-url", BASE, "--force-upload"])
    assert t1_name in objects and t2_name in objects
    assert not any(m == "DELETE" and "?" not in n for _, m, n, _ in requests)
    assert stale_trans not in uploads and stale_app in uploads
