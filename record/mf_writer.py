"""Media Foundation 的 H.264 MP4 写入与逐帧读取。时间单位为 100 ns。"""
from contextlib import contextmanager
import ctypes as c
from ctypes import byref, c_void_p, c_uint, c_longlong
from uuid import UUID

FPS = 15
SECOND = 10_000_000


def _guid(text):
    return UUID(text).bytes_le


_MAJOR = _guid("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
_SUBTYPE = _guid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
_SIZE = _guid("1652c33d-d6b2-4012-b834-72030849a37d")
_RATE = _guid("c459a2e8-3d2c-4e44-b132-fee5156c7bb0")
_ASPECT = _guid("c6376a1e-8d0a-4027-be45-6d9a0ad39bb6")
_INTERLACE = _guid("e2724bb8-e676-4806-b4b2-a8d6efb44ccd")
_BITRATE = _guid("20332624-fb0d-4d9e-bd0d-cbf6786c102e")
_VIDEO = _guid("73646976-0000-0010-8000-00aa00389b71")
_RGB32 = _guid("00000016-0000-0010-8000-00aa00389b71")
_H264 = _guid("34363248-0000-0010-8000-00aa00389b71")
_ADVANCED_VIDEO_PROCESSING = _guid("0f81da2c-b537-4672-a8b2-a681b17307a3")
_HARDWARE = _guid("a634a91c-822b-41b9-a494-4de4643612b0")
_FIRST_VIDEO = 0xFFFFFFFC


class _Interface(c_void_p):
    """每个 COM 输出指针独占一个引用；槽位按 mfobjects.h / mfreadwrite.h。"""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self:
            c.WINFUNCTYPE(c_uint)(2, "Release")(self)

    def call(self, index, name, *args):
        # 各接口仅传指针、DWORD 与显式 64 位整数。HRESULT 失败由 ctypes 转为 OSError。
        types = [c_longlong if isinstance(arg, c_longlong) else c_uint if isinstance(arg, int)
                 else c_void_p for arg in args]
        c.WINFUNCTYPE(c.HRESULT, *types)(index, name)(self, *args)


@contextmanager
def _media():
    # Qt 主线程已是 STA，工作线程也用 STA，保持初始化与释放在同一线程。
    ole = c.OleDLL("ole32")
    mf = c.OleDLL("mfplat")
    rw = c.OleDLL("mfreadwrite")
    ole.CoInitializeEx(None, 2)
    try:
        mf.MFStartup(0x20070, 0)
        try:
            yield mf, rw
        finally:
            mf.MFShutdown()
    finally:
        c.windll.ole32.CoUninitialize()


@contextmanager
def _video_type(mf, subtype, size=None):
    with _Interface() as media:
        mf.MFCreateMediaType(byref(media))
        media.call(24, "SetGUID", _MAJOR, _VIDEO)
        media.call(24, "SetGUID", _SUBTYPE, subtype)
        if size:
            w, h = size
            media.call(21, "SetUINT32", _INTERLACE, 2)  # 逐行
            media.call(22, "SetUINT64", _SIZE, c_longlong(w << 32 | h))
            media.call(22, "SetUINT64", _RATE, c_longlong(FPS << 32 | 1))
            media.call(22, "SetUINT64", _ASPECT, c_longlong(1 << 32 | 1))
            if subtype == _H264:
                media.call(21, "SetUINT32", _BITRATE, max(1_000_000, w * h * 4))
        yield media


@contextmanager
def writer(path, size):
    """输入为 Windows 自下而上的 BGRX 位图。退出前写完 MP4 索引。"""
    with _media() as (mf, rw), _Interface() as attrs, _Interface() as sink:
        mf.MFCreateAttributes(byref(attrs), 1)
        attrs.call(21, "SetUINT32", _HARDWARE, 1)
        rw.MFCreateSinkWriterFromURL(str(path), None, attrs, byref(sink))
        stream = c_uint()
        with _video_type(mf, _H264, size) as output, _video_type(mf, _RGB32, size) as source:
            sink.call(3, "AddStream", output, byref(stream))
            sink.call(4, "SetInputMediaType", stream.value, source, None)
        sink.call(5, "BeginWriting")
        length = size[0] * size[1] * 4

        def write(pixels, timestamp, duration):
            with _Interface() as buffer, _Interface() as sample:
                mf.MFCreateMemoryBuffer(length, byref(buffer))
                data = c_void_p()
                buffer.call(3, "Lock", byref(data), None, None)
                c.memmove(data, pixels, length)
                buffer.call(4, "Unlock")
                buffer.call(6, "SetCurrentLength", length)
                mf.MFCreateSample(byref(sample))
                sample.call(42, "AddBuffer", buffer)
                sample.call(36, "SetSampleTime", c_longlong(timestamp))
                sample.call(38, "SetSampleDuration", c_longlong(duration))
                sink.call(6, "WriteSample", stream.value, sample)

        yield write
        sink.call(11, "Finalize")


def frames(path):
    """仅解码本模块生成的无声 MP4，预览和 GIF 共用，逐帧释放原生缓冲。"""
    with _media() as (mf, rw), _Interface() as attrs, _Interface() as reader:
        mf.MFCreateAttributes(byref(attrs), 1)
        attrs.call(21, "SetUINT32", _ADVANCED_VIDEO_PROCESSING, 1)
        rw.MFCreateSourceReaderFromURL(str(path), attrs, byref(reader))
        with _video_type(mf, _RGB32) as rgb:
            reader.call(7, "SetCurrentMediaType", _FIRST_VIDEO, None, rgb)
        with _Interface() as actual:
            reader.call(6, "GetCurrentMediaType", _FIRST_VIDEO, byref(actual))
            packed = c_longlong()
            actual.call(8, "GetUINT64", _SIZE, byref(packed))
            size = packed.value >> 32, packed.value & 0xFFFFFFFF
        flags, timestamp, duration = c_uint(), c_longlong(), c_longlong()
        while True:
            with _Interface() as sample, _Interface() as buffer:
                reader.call(9, "ReadSample", _FIRST_VIDEO, 0, None, byref(flags),
                            byref(timestamp), byref(sample))
                if flags.value & 1:
                    raise OSError("无法解码录制文件")
                if flags.value & 2:
                    return
                if not sample:
                    continue
                sample.call(37, "GetSampleDuration", byref(duration))
                sample.call(41, "ConvertToContiguousBuffer", byref(buffer))
                data, length = c_void_p(), c_uint()
                buffer.call(3, "Lock", byref(data), None, byref(length))
                pixels = c.string_at(data, length.value)
                buffer.call(4, "Unlock")
            if len(pixels) != size[0] * size[1] * 4:
                raise OSError("视频帧大小与录制尺寸不符")
            yield timestamp.value, duration.value, size, pixels
