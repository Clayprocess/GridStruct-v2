"""在 urllib 的传输边界拦截请求，保留实际签名、重定向和 HTTP 状态处理。"""

from base64 import b64decode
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
from tools.publish_r2 import main, publish, verify_public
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
def site(tmp_path, monkeypatch):
    bundle = tmp_path / "便携版"
    for path in (APP, DOCUMENT, UPDATER, DLL, *MODELS):
        write(bundle, path, path.encode())
    monkeypatch.setenv("R2_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("R2_BUCKET", "test-bucket")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    objects = {}
    requests = []
    faults = {}
    uploads = {}

    def multipart(req, method, name, query, body):
        # 分片请求按操作记录为 name?uploads / name?part1 / name?complete / name?abort。
        if method == "POST" and "uploads" in query:
            upload = f"upload {len(uploads)}/+"
            uploads[upload] = {}
            xml = f'<InitiateMultipartUploadResult xmlns="{S3}"><UploadId>{upload}</UploadId></InitiateMultipartUploadResult>'
            return "uploads", lambda: response(200, xml.encode())
        parts = uploads[query["uploadId"]]
        if method == "PUT":
            number = int(query["partNumber"])

            def store():
                assert b64decode(req.get_header("Content-md5")) == md5(body).digest()
                parts[number] = body
                return response(200, ETag=f'"{md5(body).hexdigest()}"')
            return f"part{number}", store
        if method == "DELETE":
            def abort():
                del uploads[query["uploadId"]]
                return response(204)
            return "abort", abort

        def complete():
            listed = [(int(p.findtext(f"{{{S3}}}PartNumber")), p.findtext(f"{{{S3}}}ETag"))
                      for p in ElementTree.fromstring(body)]
            assert listed == [(n, f'"{md5(parts[n]).hexdigest()}"') for n in sorted(parts)]
            if req.get_header("If-none-match") == "*" and name in objects:
                return response(412)
            objects[name] = b"".join(parts[n] for n in sorted(parts))
            del uploads[query["uploadId"]]
            xml = f'<CompleteMultipartUploadResult xmlns="{S3}"><ETag>"m-{len(parts)}"</ETag></CompleteMultipartUploadResult>'
            return response(200, xml.encode())
        return "complete", complete

    def serve(self, req):
        target = urlsplit(req.full_url)
        api = target.hostname == HOST
        method = req.get_method()
        name = target.path.rsplit("/", 1)[1]
        body = req.data or b""
        if not isinstance(body, bytes):
            body = body.read()
        handler = None
        if target.query:
            operation, handler = multipart(req, method, name, dict(parse_qsl(target.query, keep_blank_values=True)), body)
            name = f"{name}?{operation}"
        route = ("r2" if api else "public", method, name)
        requests.append((*route, req))
        if api:
            assert target.path == f"/test-bucket/stable/{name.split('?')[0]}"
            check_signature(req, body)
        else:
            assert req.full_url == f"{BASE}/{name}"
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
            return response(200)
        if name not in objects:
            return response(404)
        content = objects[name]
        return response(200, content if method == "GET" else b"",
                        **{"Content-Length": str(len(content)), "ETag": '"previous"'})

    monkeypatch.setattr(HTTPSHandler, "https_open", serve)
    args = [str(bundle), "--version", "2.1", "--notes", "说明", "--base-url", BASE]
    return args, objects, requests, faults


def test_upload_order_headers_and_repeat(site, tmp_path):
    args, objects, requests, _ = site
    portable = tmp_path / "full.zip"
    portable.write_bytes(b"first install")
    main([*args, "--portable-zip", str(portable)])
    data = json.loads(objects[MANIFEST])
    assert (data["version"], data["notes"]) == ("2.1", "说明")
    names = [f"{key}-{data['layers'][key]['sha256']}.zip" for key in ("app", "models", "runtime")]
    assert [r[:3] for r in requests] == [
        ("r2", "GET", MANIFEST),
        *(("r2", method, name) for name in names for method in ("HEAD", "PUT")),
        ("r2", "PUT", PORTABLE), ("r2", "PUT", MANIFEST),
        ("public", "GET", MANIFEST), *(("public", "HEAD", name) for name in names),
    ]
    puts = {name: req for _, method, name, req in requests if method == "PUT"}
    for name in names:
        assert puts[name].get_header("Cache-control") == "public, max-age=31536000, immutable"
        assert puts[name].get_header("If-none-match") == "*"
    assert objects[PORTABLE] == portable.read_bytes() and PORTABLE not in str(data)
    for name in (PORTABLE, MANIFEST):
        assert puts[name].get_header("Cache-control") == "no-cache, max-age=60"
    assert puts[MANIFEST].get_header("Content-type") == "application/json; charset=utf-8"
    assert puts[MANIFEST].get_header("If-none-match") == "*"

    requests.clear()
    main(args)
    assert [name for _, method, name, _ in requests if method == "PUT"] == [MANIFEST]
    assert [name for host, method, name, _ in requests if (host, method) == ("r2", "HEAD")] == names
    assert next(req for _, m, _, req in requests if m == "PUT").get_header("If-match") == '"previous"'


def test_publish_033_over_032_with_legacy_document(site, tmp_path, monkeypatch):
    args, objects, requests, _ = site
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
    args, objects, requests, _ = site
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
    args, objects, requests, _ = site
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
    assert requests[-1][:3] == ("public", "HEAD", name)
    source.write_bytes(b"new")
    main([*args, "--translation-zip", str(source)])
    new = json.loads(objects[MANIFEST])["translation"]
    assert new["sha256"] == sha256(b"new").hexdigest()
    assert objects[new["url"].rsplit("/", 1)[1]] == b"new"
    assert objects[name] == b"old"


@pytest.mark.parametrize("method,status", [("GET", 403), ("HEAD", 500), ("HEAD", 200),
                                            ("PUT", 503), ("GET", 302)])
def test_abort_before_manifest(site, method, status):
    args, objects, requests, faults = site
    faults["r2", method, "*"] = response(status, Location="https://other.example.org/leak")
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 1
    assert MANIFEST not in objects
    assert all(req.host == HOST for *_, req in requests)


def test_retry_after_interrupted_release(site, tmp_path):
    args, objects, requests, faults = site
    archive = tmp_path / "portable.zip"
    archive.write_bytes(b"complete")
    args.extend(["--portable-zip", str(archive)])
    faults["r2", "PUT", PORTABLE] = response(503)
    with pytest.raises(SystemExit):
        main(args)
    assert len(objects) == 3 and MANIFEST not in objects
    requests.clear()
    faults.clear()
    main(args)
    assert [n for _, m, n, _ in requests if m == "PUT"] == [PORTABLE, MANIFEST]


def test_reject_older_release_and_concurrent_overwrite(site):
    args, objects, requests, faults = site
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
    args, objects, requests, faults = site
    main(args)
    layer = json.loads(objects[MANIFEST])["layers"]["app"]
    name = layer["url"].rsplit("/", 1)[1]
    objects["alias.zip"] = objects[name]
    faults["public", "HEAD", name] = response(302, Location=f"{BASE}/alias.zip")
    main(args)
    assert ("public", "HEAD", "alias.zip") in [r[:3] for r in requests]


@pytest.mark.parametrize("fault", ["missing", "wrong_size", "cross_origin", "stale", "partial"])
def test_public_failure_exits(site, fault):
    args, objects, requests, faults = site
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
    from tools.build_guide import build_guide

    args, objects, requests, _ = site
    guide = tmp_path / "guide.html"
    build_guide(guide)
    main([*args, "--guide", str(guide)])
    html = objects["guide.html"].decode()
    assert 'href="https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md"' in html
    assert all(word in html for word in ("截图与贴图", "二维码", "离线解码", "主动点击", "HTTP(S)", "系统默认浏览器"))
    assert all(word in html for word in ("卸载", "关闭开机自启", "系统托盘", "删除便携程序目录", "user-data", "不上传"))
    assert all(word in html for word in ("light dark", "Alt+1", "Alt+2", "Alt+4", "Alt+T", "离线翻译", "增量更新", "识别文档"))
    puts = {name: req for _, method, name, req in requests if method == "PUT"}
    assert puts["guide.html"].get_header("Content-type") == "text/html; charset=utf-8"
    assert puts["guide.html"].get_header("Cache-control") == puts[MANIFEST].get_header("Cache-control")


@pytest.fixture
def multipart(site, tmp_path, monkeypatch):
    # 阈值和分片调小到字节级，真实分片逻辑不变：12 字节切为 5、5、2 三片。
    monkeypatch.setattr("tools.publish_r2.MULTIPART_THRESHOLD", 8)
    monkeypatch.setattr("tools.publish_r2.PART_SIZE", 5)
    sleeps = []
    monkeypatch.setattr("tools.publish_r2.sleep", sleeps.append)
    args, objects, requests, faults = site
    main(args)
    requests.clear()
    pack = tmp_path / "translation.zip"
    pack.write_bytes(b"translation!")
    name = f"translation-{sha256(pack.read_bytes()).hexdigest()}.zip"
    command = ["--translation-only", "--translation-zip", str(pack), "--base-url", BASE]
    return command, name, sleeps


def test_translation_only_multipart_keeps_release(site, multipart):
    args, objects, requests, faults = site
    command, name, _ = multipart
    before = json.loads(objects[MANIFEST])
    main(command)
    after = json.loads(objects[MANIFEST])
    assert objects[name] == b"translation!"
    assert after == {**before, "translation": {"size": 12, "sha256": sha256(b"translation!").hexdigest(),
                                               "url": f"{BASE}/{name}"}}
    assert list(after) == [*before, "translation"]
    layers = [layer["url"].rsplit("/", 1)[1] for layer in before["layers"].values()]
    assert [r[:3] for r in requests] == [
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
    args, objects, requests, faults = site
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
    args, objects, requests, faults = site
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

    for extra in (["--version", "2.1"], ["--portable-zip", "x.zip"], [args[0]]):
        with pytest.raises(SystemExit) as error:
            main([*command, *extra])
        assert error.value.code == 2
    for argv in (["--translation-only", "--base-url", BASE], [*args, "--force-upload"], ["--version", "2.1"]):
        with pytest.raises(SystemExit) as error:
            main(argv)
        assert error.value.code == 2


def test_release_large_layers_use_multipart(site, monkeypatch):
    args, objects, requests, faults = site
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
