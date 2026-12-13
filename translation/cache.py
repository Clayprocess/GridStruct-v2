"""下载残件只通过本次打开的目录和文件操作。遇到替换时连异常清理也停止。"""

from contextlib import ExitStack, contextmanager
import os
import secrets
import stat

from .package import TranslationError, _plain

if os.name == "nt":
    from msvcrt import get_osfhandle
    from . import windows

PART = "package.part"
META = "package.json"
_CHANGED = "下载文件已变化，请清除未完成的下载后重试。"
_CHANGED_DETAIL = "下载缓存路径、链接数或长度已改变，已停止操作，请检查缓存目录。"


def _identity(info, directory=False):
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise TranslationError(_CHANGED) from ValueError(_CHANGED_DETAIL)
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise TranslationError(_CHANGED) from ValueError(_CHANGED_DETAIL)
    return info.st_dev, info.st_ino, 0 if directory else info.st_size


def _file_id(stream):
    fd = stream.fileno()
    if os.name == "nt":
        return windows.cache_identity(get_osfhandle(fd))
    return _identity(os.fstat(fd))


@contextmanager
def open_cache(root, *, writable=False, create=False):
    with ExitStack() as stack:
        for path in (root.parent, root):
            _plain(path, directory=True)
            if os.name == "nt":
                windows.pin_directory(path, stack)
        folder = root / ".download"
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
        yield Cache(folder, stack, writable)


class Cache:
    def __init__(self, folder, stack, writable):
        self.folder, self.stack, self.writable = folder, stack, writable
        if os.name == "nt":
            self.directory = windows.pin_directory(folder, stack)
        else:
            self.fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, self.fd)
            self.directory = _identity(os.fstat(self.fd), directory=True)
        self.files = {}
        self.expected = {}
        for name in (PART, META):
            identity = self._lookup(name)
            if identity is not None:
                self._open(name, identity)
        self.verify()

    def _lookup(self, name):
        try:
            if os.name == "nt":
                return windows.cache_path_identity(self.folder / name)
            return _identity(os.stat(name, dir_fd=self.fd, follow_symlinks=False))
        except FileNotFoundError:
            return None

    def _open(self, name, identity=None):
        create = identity is None
        if os.name == "nt":
            fd = windows.open_cache(self.folder / name, self.writable, create)
        else:
            flags = os.O_RDWR if self.writable else os.O_RDONLY
            if create:
                flags |= os.O_CREAT | os.O_EXCL
            fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd)
        stream = self.stack.enter_context(os.fdopen(fd, "r+b" if self.writable else "rb", buffering=0))
        actual = _file_id(stream)
        if identity is not None and identity != actual:
            raise TranslationError(_CHANGED) from ValueError(_CHANGED_DETAIL)
        self.files[name] = stream
        self.expected[name] = actual

    def verify(self):
        if os.name == "nt":
            current = windows.cache_path_identity(self.folder, directory=True)
        else:
            current = _identity(self.folder.lstat(), directory=True)
        if current != self.directory:
            raise TranslationError(_CHANGED) from ValueError(_CHANGED_DETAIL)
        for name in self.files.keys() | {PART, META}:
            expected = self.expected.get(name)
            if (self._lookup(name) != expected
                    or expected is not None and _file_id(self.files[name]) != expected):
                raise TranslationError(_CHANGED) from ValueError(_CHANGED_DETAIL)

    def clear(self):
        self.verify()
        for name in list(self.files):
            self.verify()
            stream = self.files[name]
            if os.name == "nt":
                windows.change_cache(get_osfhandle(stream.fileno()))
            else:
                os.unlink(name, dir_fd=self.fd)
            stream.close()
            del self.files[name], self.expected[name]

    def write(self, name, data):
        self.verify()
        stream = self.files[name]
        device, inode, size = self.expected[name]
        stream.seek(size)
        written = stream.write(data)
        self.expected[name] = (device, inode, size + written)
        if written != len(data):
            raise TranslationError("无法保存下载文件，请检查磁盘空间后重试。")

    def reset(self, metadata):
        self.clear()
        self._open(PART)
        if metadata:
            temp = secrets.token_hex(16) + ".tmp"
            self._open(temp)
            self.write(temp, metadata)
            self.verify()
            if os.name == "nt":
                windows.change_cache(get_osfhandle(self.files[temp].fileno()), self.folder / META)
            else:
                os.replace(temp, META, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            self.files[META] = self.files.pop(temp)
            self.expected[META] = self.expected.pop(temp)
        self.verify()
