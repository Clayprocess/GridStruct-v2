"""用合成资产回放离线安装、中断恢复、跨进程占用和拒收路径。"""

from contextlib import ExitStack
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import translation as tr
from tools import build_translation_package as builder


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_lease(data, source):
    assert tr.is_installed(data)
    metadata = tr.verify_install(data)
    with tr.use_install(data) as shared:
        assert shared == metadata
    for action in (lambda: tr.uninstall_package(data), lambda: tr.install_package(source, data)):
        try:
            action()
        except tr.TranslationError as exc:
            assert "正在安装或使用" in str(exc), exc
        else:
            raise AssertionError("并发写入未阻止")


def hold_lease(data, source, manifest_hash, pipe):
    with patch("translation.package.MANIFEST_SHA256", manifest_hash), tr.use_install(data):
        check_lease(data, source)
        pipe.send("ready")
        pipe.recv()


class OfflineInstall(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(TemporaryDirectory()))
        self.source = self.base / "local.zip"
        self.data = self.base / "user-data"
        self.root = self.data / "translation"
        self.dest = self.root / tr.PACKAGE_ID
        self.stage = self.root / f".{tr.PACKAGE_ID}.stage"
        self.backup = self.root / f".{tr.PACKAGE_ID}.backup"
        self.model = self.dest / "model.gguf"

        inputs = self.base / "inputs"
        inputs.mkdir()
        for name in builder.SOURCES:
            (inputs / name).write_bytes(name.encode())
        with ZipFile(inputs / "runtime.zip", "w") as archive:
            for name in tr.RUNTIME_FILES:
                archive.writestr(name, name.encode())
            archive.writestr("llama-cli.exe", b"excluded")
        sources = {name: (url, digest((inputs / name).read_bytes()))
                   for name, (url, _) in builder.SOURCES.items()}
        stack.enter_context(patch.object(builder, "SOURCES", sources))
        sample = self.base / "sample.zip"
        builder.write_archive(inputs, sample)
        with ZipFile(sample) as archive:
            self.files = {name: archive.read(name) for name in archive.namelist()}
        stack.enter_context(patch("translation.package.MANIFEST_SHA256", digest(self.files["package.json"])))
        stack.enter_context(patch("translation.package.ARCHIVE_SHA256", digest(sample.read_bytes())))
        stack.enter_context(patch("translation.package.ARCHIVE_BYTES", sample.stat().st_size))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("意外联网")))
        builder.build(inputs, self.source)
        self.original = self.source.read_bytes()

    def install(self, **kwargs):
        return tr.install_package(self.source, self.data, **kwargs)

    def test_portable_directory(self):
        def data_directory(*, create=True):
            if create:
                self.data.mkdir(exist_ok=True)
            return self.data

        settings = SimpleNamespace(data_directory=data_directory)
        with patch.dict(sys.modules, settings=settings):
            self.assertFalse(tr.is_installed())
            self.assertFalse(self.data.exists())
            self.assertTrue(tr.install_package(self.source))
            self.assertEqual(tr.verify_install().model, self.model)
            tr.uninstall_package()
            self.assertFalse(tr.is_installed())
        self.stage.mkdir()
        original = self.stage / "model.gguf"
        original.write_bytes(self.original)
        with self.assertRaisesRegex(tr.TranslationError, "原 ZIP"):
            tr.install_package(original, self.data)
        self.assertEqual(original.read_bytes(), self.original)

    def test_lifecycle(self):
        self.assertFalse(tr.is_installed(self.data))
        self.assertTrue(self.install())
        self.assertTrue(tr.is_installed(self.data))
        metadata = tr.verify_install(self.data / "unused" / "..")
        self.assertEqual(metadata.model, self.model)
        self.assertEqual(metadata.executable, self.dest / "llama-server.exe")
        self.assertTrue(metadata.executable.is_absolute())
        self.assertEqual(metadata.eos_token_id, 120020)
        self.assertEqual(digest(metadata.chat_template.encode()),
                         "b7491ec0e9c869dfce20f2176758099bf248d979dd05530ede99deb21698acee")
        self.assertEqual(list(self.dest.glob("*.exe")), [metadata.executable])
        self.assertFalse((self.dest / "runtime.zip").exists())
        old = self.model.stat().st_ino
        self.assertFalse(self.install())
        self.assertEqual(old, self.model.stat().st_ino)
        self.model.write_bytes(b"x" * self.model.stat().st_size)
        with self.assertRaisesRegex(tr.TranslationError, "已损坏") as failure:
            tr.verify_install(self.data)
        self.assertIn("model.gguf", str(failure.exception.__cause__))
        self.assertTrue(self.install())
        self.assertEqual(tr.verify_install(self.data), metadata)
        other = self.root / "other"
        other.mkdir()
        tr.uninstall_package(self.data)
        self.assertFalse(tr.is_installed(self.data))
        self.assertTrue(other.exists())
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse({"PySide6", "ocr", "table"} & sys.modules.keys())

    def test_rejects_changed_zip_even_when_installed(self):
        self.install()
        bad = self.original[:-1] + b"x"
        self.source.write_bytes(bad)
        with self.assertRaisesRegex(tr.TranslationError, "安装包不完整") as failure:
            self.install()
        self.assertNotIn("SHA-256", str(failure.exception))
        self.assertIn("SHA-256", str(failure.exception.__cause__))
        self.assertEqual(self.source.read_bytes(), bad)
        tr.verify_install(self.data)
        (self.base / "inputs/model.gguf").write_bytes(b"unknown")
        with self.assertRaises(ValueError):
            builder.build(self.base / "inputs", self.base / "bad.zip")
        self.assertFalse((self.base / "bad.zip").exists())

    def reject(self, entries, reason, *, encrypted=False, oversized=False):
        with ZipFile(self.source, "w") as archive:
            for name, data in entries:
                archive.writestr(builder.info(name) if isinstance(name, str) else name, data)
        data = self.source.read_bytes()
        if encrypted:
            start = data.index(b"PK\x01\x02") + 8
            data = data[:start] + b"\x01" + data[start + 1:]
            self.source.write_bytes(data)
        if oversized:
            # 中央目录首条的压缩和展开大小相同，但总量超过 ZIP 大小。
            start = data.index(b"PK\x01\x02") + 20
            data = data[:start] + len(data).to_bytes(4, "little") * 2 + data[start + 8:]
            self.source.write_bytes(data)
        if b"model.gguf!.txt" in data:
            # ZipInfo 构造时会截断 NUL，需直接改写归档。
            data = data.replace(b"model.gguf!.txt", b"model.gguf\x00.txt")
            self.source.write_bytes(data)
        # 只在测试中替换外层摘要，确保真正走到内部白名单、属性和落盘哈希检查。
        with patch("translation.package.ARCHIVE_BYTES", len(data)), \
                patch("translation.package.ARCHIVE_SHA256", digest(data)), \
                self.assertRaisesRegex(tr.TranslationError, "翻译包") as failure:
            self.install()
        self.assertIn(reason, str(failure.exception.__cause__))
        self.assertEqual(self.source.read_bytes(), data)
        self.assertFalse(self.dest.exists() or self.stage.exists())

    def test_names_and_licenses(self):
        for name in ("LICENSE-MODEL.txt", "LICENSE-RUNTIME.txt", "LICENSE-LLVM-OpenMP", "SOURCES.json"):
            self.reject([(k, v) for k, v in self.files.items() if k != name], "文件缺失")
        entries = list(self.files.items())
        self.reject(entries + [("extra.exe", b"x")], "未授权")
        self.reject(entries[:-1] + [("MODEL.GGUF", b"x")], "重复")
        with self.assertWarns(UserWarning):
            self.reject(entries[:-1] + [entries[0]], "重复")
        for name in ("../escape", r"..\escape", "/abs", "C:/bad", "model.gguf:stream",
                     r"\\server\share\x", "model.gguf!.txt",
                     "NUL.txt", "COM1", "MODEL.GGUF", "model.gguf.", "pacKage.json"):
            with self.subTest(name=name):
                self.reject(entries[1:] + [(name, b"x")], "未授权")
        self.reject(entries[:-2] + [("é", b"x"), ("e\u0301", b"x")], "重复")
        self.assertFalse((self.root / "escape").exists())

    def test_attributes_and_limits(self):
        entries = list(self.files.items())
        for attr in (stat.S_IFLNK << 16, (0o100600 << 16) | stat.FILE_ATTRIBUTE_REPARSE_POINT):
            item = builder.info(entries[0][0])
            item.external_attr = attr
            self.reject([(item, b"x")] + entries[1:], "链接")
        self.reject(entries, "加密", encrypted=True)
        item = builder.info(entries[0][0])
        item.compress_type = ZIP_DEFLATED
        self.reject([(item, b"x")] + entries[1:], "非标准条目")
        self.reject(entries, "展开大小超限", oversized=True)
        self.reject({**self.files, "package.json": b"x" * 16385}.items(), "超限")
        self.reject({**self.files, "model.gguf": b"x" * 100000}.items(), "大小不符")
        self.reject({**self.files, "package.json": b"{}"}.items(), "清单摘要")
        self.reject({**self.files, "model.gguf": b"x" * len(self.files["model.gguf"])}.items(), "损坏")
        manifest = json.loads(self.files["package.json"])
        for key in ("schema", "platform", "abi", "package_id"):
            changed = builder.encode({**manifest, key: "other"})
            with patch("translation.package.MANIFEST_SHA256", digest(changed)):
                self.reject({**self.files, "package.json": changed}.items(), "版本")

    def test_space_and_permissions(self):
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)), \
                self.assertRaisesRegex(tr.TranslationError, "空间不足"):
            self.install()
        self.assertFalse(self.stage.exists())
        with patch.object(Path, "mkdir", side_effect=PermissionError("只读")), \
                self.assertRaisesRegex(tr.TranslationError, "可写文件夹"):
            self.install()
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_invalid_source(self):
        for source in (self.base, self.base / "missing.zip"):
            with self.assertRaisesRegex(tr.TranslationError, "无法读取所选 ZIP"):
                tr.install_package(source, self.data)
            self.assertFalse(self.data.exists())

    def test_read_only_status(self):
        self.assertFalse(tr.is_installed(self.data))
        self.assertFalse(self.data.exists())
        self.data.mkdir()
        self.data.chmod(0o555)
        try:
            self.assertFalse(tr.is_installed(self.data))
            self.assertFalse(self.root.exists())
        finally:
            self.data.chmod(0o755)
        self.root.mkdir()
        self.assertFalse(tr.is_installed(self.data))
        self.assertEqual(list(self.root.iterdir()), [])
        self.install()
        shutil.copytree(self.dest, self.backup)
        with patch("translation.package._hash", side_effect=AssertionError("状态查询读取了模型")):
            self.assertTrue(tr.is_installed(self.data))
        self.assertTrue(self.backup.exists())

    def test_lease_error(self):
        self.install()
        for error in (ConnectionRefusedError(), TimeoutError(), BrokenPipeError()):
            with self.assertRaises(type(error)) as raised, tr.use_install(self.data):
                raise error
            self.assertIs(raised.exception, error)
        tr.uninstall_package(self.data)

    def test_recovery_needs_exclusive_lock(self):
        self.install()
        with tr.use_install(self.data):
            self.stage.mkdir()
            with self.assertRaisesRegex(tr.TranslationError, "正在安装或使用"):
                tr.verify_install(self.data)
            self.assertTrue(self.stage.exists())
        with tr.use_install(self.data):
            self.assertFalse(self.stage.exists())
            check_lease(self.data, self.source)

    def test_cross_process_lease(self):
        self.install()
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        with parent, child, ExitStack() as cleanup:
            proc = ctx.Process(target=hold_lease, args=(
                self.data, self.source, digest(self.files["package.json"]), child,
            ))
            with tr.use_install(self.data):
                check_lease(self.data, self.source)
                proc.start()
                cleanup.callback(proc.join, 15)
                cleanup.callback(proc.kill)
                child.close()
                self.assertTrue(parent.poll(15))
                self.assertEqual(parent.recv(), "ready")
            check_lease(self.data, self.source)
        self.assertFalse(proc.is_alive())
        self.assertFalse(self.install())
        tr.uninstall_package(self.data)

    @unittest.skipUnless(os.name == "nt", "仅 NTFS 目录联接")
    def test_junction(self):
        self.install()
        self.dest.rename(self.base / "outside")
        subprocess.run(["cmd", "/c", "mklink", "/J", self.dest, self.base / "outside"], check=True)
        try:
            for action in (tr.verify_install, tr.uninstall_package):
                with self.assertRaisesRegex(tr.TranslationError, "不支持的文件或快捷方式"):
                    action(self.data)
        finally:
            self.dest.rmdir()
        self.assertTrue((self.base / "outside/model.gguf").exists())

    def test_unknown_file(self):
        self.install()
        foreign = self.dest / "extra.dll"
        foreign.write_bytes(b"other")
        for action in (tr.verify_install, tr.uninstall_package):
            with self.assertRaisesRegex(tr.TranslationError, "其他文件"):
                action(self.data)
        self.assertEqual(foreign.read_bytes(), b"other")
        self.assertTrue(self.model.exists())

    @unittest.skipIf(os.name == "nt", "Windows 创建符号链接需要额外权限")
    def test_links(self):
        self.install()
        self.model.unlink()
        self.model.symlink_to(self.source)
        with self.assertRaisesRegex(tr.TranslationError, "不支持的文件或快捷方式"):
            tr.verify_install(self.data)
        self.stage.symlink_to(self.base, target_is_directory=True)
        with self.assertRaisesRegex(tr.TranslationError, "不支持的文件或快捷方式"):
            tr.uninstall_package(self.data)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_cancel_and_recover(self):
        self.install()
        self.model.write_bytes(b"damaged")

        def cancel():
            return (self.stage / "model.gguf").exists()

        with self.assertRaises(tr.TranslationCancelled):
            self.install(cancel=cancel)
        self.assertFalse(self.stage.exists())
        self.assertEqual(self.model.read_bytes(), b"damaged")
        self.assertEqual(self.source.read_bytes(), self.original)
        self.install()
        self.dest.rename(self.backup)
        self.stage.mkdir()
        (self.stage / "model.gguf").write_bytes(b"partial")
        self.assertFalse(tr.is_installed(self.data))
        self.assertTrue(self.stage.exists() and self.backup.exists())
        tr.verify_install(self.data)
        self.assertTrue(tr.is_installed(self.data))
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.backup.exists())
        shutil.copytree(self.dest, self.backup)
        self.model.unlink()
        tr.verify_install(self.data)
        self.assertFalse(self.backup.exists())
        shutil.copytree(self.dest, self.backup)
        tr.verify_install(self.data)
        self.assertFalse(self.backup.exists())

    def test_rename_rollback(self):
        self.install()
        old = self.dest.stat().st_ino
        real_rename = Path.rename

        def rename(path, target):
            if path == self.stage:
                raise PermissionError("模拟发布失败")
            return real_rename(path, target)

        # 模拟已有版本被判为需修复，验证第二次改名失败后的原目录。
        with patch.object(Path, "rename", rename), patch(
            "translation.package._healthy", return_value=False
        ):
            with self.assertRaisesRegex(tr.TranslationError, "无法访问离线翻译包") as failure:
                self.install()
            self.assertIn("模拟发布失败", str(failure.exception.__cause__))
        self.assertEqual(self.dest.stat().st_ino, old)
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.backup.exists())
        tr.verify_install(self.data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
