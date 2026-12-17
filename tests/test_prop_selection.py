"""用可控的锁、输入时钟和 UIA 身份，复现划词过程中的竞态。"""

from ctypes import wintypes
from math import floor
from threading import Event
from types import SimpleNamespace

from hypothesis import example, given, strategies as st
import pytest
from PySide6.QtCore import QRect, QSize

from selection import card, clipboard, controller, uia
from selection.gesture import Gesture
from translation import TranslationError


class FakeWin32Clipboard:
    def __init__(self, sequence, owner, formats, failures):
        self.sequence, self.owner = sequence, owner
        self.data = {13: "选区"}
        self.backup = {fmt: 1000 + fmt for fmt in formats}
        self.failures = failures
        self.lock = None
        self.transferred, self.freed = [], []
        self.empties = 0

    def OpenClipboard(self, window):
        assert self.lock is None
        self.lock = window.value
        return True

    def CloseClipboard(self):
        assert self.lock
        self.lock = None

    def GetClipboardSequenceNumber(self):
        return self.sequence

    def GetClipboardOwner(self):
        return self.owner

    def GetClassNameW(self, owner, name, size):
        name.value = "CLIPBRDWNDCLASS" if owner == 12 else "Document"

    def GetTickCount(self):
        return 0xFFFFFFFE

    def advance(self):
        self.sequence = (self.sequence + 1) % (1 << 32)

    def EmptyClipboard(self):
        assert self.lock
        self.owner = self.lock
        self.empties += 1
        self.data.clear()
        self.advance()
        return True

    def SetClipboardData(self, fmt, handle):
        assert self.lock == self.owner and handle.value == self.backup[fmt]
        if fmt == 13 and self.failures:
            self.failures -= 1
            return 0
        self.transferred.append(handle.value)
        self.data[fmt] = handle.value
        self.advance()
        return handle.value

    def GlobalFree(self, handle):
        self.freed.append(handle.value)


@pytest.mark.parametrize("host, writer, event", [
    ("ms-teams", "msedgewebview2", "mixed"),
    ("ms-teams", "msedgewebview2", "private"),
    ("ms-teams", "msedgewebview2", "busy"),
    ("ms-teams", "msedgewebview2", "ok"), ("zoom", "zoom", "ok"),
    ("ms-teams", "msedgewebview2", "input"), ("ms-teams", "msedgewebview2", "changed"),
    ("ms-teams", "msedgewebview2", "empty"), ("ms-teams", "unrelated", "foreign"),
    ("zoom", "zoom", "blur"),
    ("ms-teams", "msedgewebview2", "otherTree"),
    ("ms-teams", "msedgewebview2", "unknownTree"),
    ("ms-teams", "ms-teams", "otherWindow"),
    ("zoom", "zoom", "otherTree"),
])
def test_renderer_copy(monkeypatch, host, writer, event):
    target = uia.CopyTarget(10, 11, frozenset({41, 42}), (1,))
    win = FakeWin32Clipboard(100, 15 if event == "otherWindow" else 12, {13}, 0)
    now = 0
    sent = []

    def tick(delay):
        nonlocal now
        now += delay
        if sent and win.sequence == sent[0][1] and now - sent[0][0] >= .7:
            win.advance()
        elif win.sequence == 101 and event == "changed":
            win.advance()

    def recheck(original):
        assert original == target
        tick(.2)
        return True

    monkeypatch.setattr(clipboard, "_user", win, raising=False)
    monkeypatch.setattr(clipboard, "_kernel", win, raising=False)
    if event == "busy":
        win.OpenClipboard = lambda window: False
    if event in ("mixed", "private"):
        formats = [0xc001, 2, 8, 17, 7, 16]
        win.backup = {16: 1016}
        if event == "mixed":
            for fmt in (13, 15, 0xc002, 0xc003, 0xc004):
                formats.append(fmt)
                win.backup[fmt] = 1000 + fmt
        names = {0xc001: "Teams private", 0xc002: "HTML Format", 0xc003: "Rich Text Format", 0xc004: "PNG"}
        win.CountClipboardFormats = lambda: len(formats)
        iterator = iter(formats)
        win.EnumClipboardFormats = lambda fmt: next(iterator)
        win.GetClipboardFormatNameW = lambda fmt, buf, size: setattr(buf, "value", names[fmt])

        def get(fmt):
            assert fmt not in (2, 0xc001)
            if fmt == 8:
                win.advance()  # 持锁请求延迟渲染也可能改变序号。
                return None
            return fmt

        win.GetClipboardData = get
        win.GlobalSize = lambda h: {17: 70 << 20}.get(h.value, 32)
        monkeypatch.setattr(clipboard, "_duplicate", lambda h, fmt, flags: 0 if fmt == 7 else win.backup[fmt],
                            raising=False)
    else:
        monkeypatch.setattr(clipboard, "_snapshot", lambda saved: saved.update(win.backup) or True)
    monkeypatch.setattr(clipboard, "_keys_held", lambda: now < .5)
    monkeypatch.setattr(clipboard, "_last_input", win.GetTickCount)
    monkeypatch.setattr(clipboard, "_send_copy", lambda: sent.append((now, win.sequence)) or True)
    monkeypatch.setattr(clipboard, "_read_text", lambda: None if event == "empty" else uia.Selection("选区"))
    monkeypatch.setattr(clipboard, "sleep", tick)
    monkeypatch.setattr(clipboard, "monotonic", lambda: now)
    monkeypatch.setattr(uia, "foreground", lambda: 90 if sent and event == "blur" else 10)
    monkeypatch.setattr(uia, "focused_window", lambda hwnd: 11)
    monkeypatch.setattr(uia, "window_pid", lambda hwnd: {10: 41, 11: 42, 12: 43, 15: 41}[hwnd])
    parents = {43: 44, 44: 91 if event == "otherTree" else 41}
    monkeypatch.setattr(uia, "_process_parents", lambda: {} if event == "unknownTree" else parents.copy())
    monkeypatch.setattr(uia, "_allowed", lambda *a, **kw: True)
    monkeypatch.setattr(uia, "_allowed_image", lambda pid, **kw: host if pid == 41 else writer, raising=False)
    result = clipboard.copy_selection(target, 30, lambda: False, recheck,
                                      lambda tick=None: bool(sent) and event == "input")
    if event == "busy":
        assert not sent and result is clipboard.CLIPBOARD_UNAVAILABLE
        return
    assert len(sent) == 1
    if event == "private":
        assert win.freed == [1016]
        assert result == uia.Selection("选区") and not win.empties and win.data == {13: "选区"}
    elif event in ("ok", "mixed"):
        assert result == uia.Selection("选区") and win.data == win.backup and win.empties == 1
    elif event in ("foreign", "otherTree", "unknownTree", "otherWindow"):
        assert result is None and win.empties == 0 and win.data == {13: "选区"}
    else:
        if isinstance(result, clipboard.Recovery):
            assert result.uncertain and not result.retry()
            result.release()
        else:
            assert result is None
        assert not win.empties and win.data == {13: "选区"}


@given(st.sampled_from(["copy", "cancel", "pending", "owner", "sequence", "backoff", "ole"]),
       st.sets(st.sampled_from([1, 7, 8, 16, 17])), st.integers(0, 5), st.integers(2, 0xFFFFFFFF))
@example("cancel", {1, 8}, 2, 20)
@example("pending", {8}, 0, 20)
@example("sequence", {1}, 0, 20)
@example("sequence", {1}, 0, 0xFFFFFFFF)
@example("owner", {17}, 0, 20)
@example("backoff", {8, 17}, 1, 20)
@example("ole", {7}, 0, 20)
@example("ole", set(), 0, 0xFFFFFFFF)
def test_copy_transaction(event, formats, failures, sequence):
    target = uia.CopyTarget(10, 11, frozenset({42}), (1,))
    win = FakeWin32Clipboard(sequence, 12 if event == "ole" else 11, formats | {13},
                            max(1, failures) if event == "backoff" else failures)
    recovery = clipboard.Recovery(target, wintypes.HWND(30), win.backup.copy())
    cancelled = False
    elapsed = 0
    external = {13: "用户新复制"}

    def between_locks(delay):
        nonlocal cancelled, elapsed
        elapsed += delay
        assert win.lock is None
        if event == "cancel":
            cancelled = True
        if (event in ("owner", "sequence") and not win.empties) or (event == "backoff" and win.empties):
            win.data = external.copy()
            if event == "owner":
                win.owner = 14  # 同进程另一份文档，序号未变。
            else:
                win.advance()

    def read():
        assert win.lock and not cancelled
        if event == "ole":
            win.advance()
        return win.data[13]

    def pending(tick):
        assert tick == win.GetTickCount() and not win.lock
        return event == "pending"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(clipboard, "_user", win, raising=False)
        patch.setattr(clipboard, "_kernel", win, raising=False)
        patch.setattr(clipboard, "_last_input", win.GetTickCount)
        patch.setattr(clipboard, "_read_text", read)
        patch.setattr(clipboard, "sleep", between_locks)
        patch.setattr(clipboard, "monotonic", lambda: elapsed)
        patch.setattr(uia, "window_pid", lambda hwnd: 42)
        result = clipboard._collect(recovery, sequence - 1, lambda: cancelled, lambda: False, pending)
        if event in ("owner", "sequence", "backoff"):
            # 部分格式已移交或序号读不到时，调用方还需接管剩余备份。
            assert result is (recovery if event == "backoff" or not win.sequence else None)
            assert not recovery.matches()
            # 序号为零表示暂时无法核实，不能把它当成新内容已获确认。
            if win.sequence and recovery.sequence:
                assert recovery.changed
            assert not recovery.restore(confirmed=True) and not recovery.retry(confirmed=True)
            assert win.data == external
            assert win.empties == int(event == "backoff")
        else:
            if event == "pending":
                assert result is recovery and recovery.uncertain
                assert not recovery.retry() and not win.empties
            if result is recovery:
                assert recovery.saved
                win.failures = 0
                if not recovery.sequence:
                    # 零序号持续时必须保留备份，重新读到有效序号也要再确认一次。
                    remaining = recovery.saved.copy()
                    assert not recovery.retry(confirmed=True)
                    assert recovery.saved == remaining
                    win.advance()
                    assert not recovery.retry(confirmed=True)
                    assert recovery.saved == remaining
                assert recovery.retry(confirmed=True)
            else:
                assert result == (None if cancelled else "选区")
            assert win.data == win.backup and win.empties == 1
        recovery.release()
        assert win.lock is None
        assert sorted(win.transferred + win.freed) == sorted(win.backup.values())


@given(st.integers(0, 0xFFFFFFFF), st.integers(-0x7FFFFFFF, 0x7FFFFFFF))
@example(0xFFFFFFFF, 1)
@example(1, -2)
@example(0, 0)
def test_input_order_across_wrap(locked_at, delta):
    state = SimpleNamespace(copy_input=Event(), _click_time=(locked_at + delta) % (1 << 32))
    state.copy_input.set()
    with pytest.MonkeyPatch.context() as patch:
        # 同步结算队列，不依赖宿主 Windows 当前是否有原始输入。
        patch.setattr(controller, "sys", SimpleNamespace(platform="offscreen"))
        patch.setattr(controller, "QTimer", SimpleNamespace(singleShot=lambda ms, obj, fn: fn()))
        assert controller.SelectionController._input_pending(state, locked_at) == (delta <= 0)


def test_unsettled_input_on_exit_blocks_restore():
    state = SimpleNamespace(copy_input=Event())
    queued = []
    settled = SimpleNamespace(wait=lambda timeout: False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(controller, "Event", lambda: settled)
        patch.setattr(controller, "QTimer", SimpleNamespace(singleShot=lambda ms, obj, fn: queued.append(fn)))
        assert controller.SelectionController._input_pending(state, 10)
        assert queued and state._pending_ack is settled


coordinate = st.floats(-4000, 4000)
length = st.floats(0.01, 2000, exclude_min=True)
point = st.tuples(st.integers(-6000, 6000), st.integers(-6000, 6000))


@given(st.tuples(coordinate, coordinate, length, length), point, point)
@example((-1.25, 9.4, 10.4, 1.3), (9, 10), (10, 11))
@example((10., 10., 8., 4.), (0, 11), (11, 0))
def test_fractional_rows_and_diagonal_drag(row, p, q):
    x, y, w, h = row
    rect = uia._pixel_rect(row)
    left, top, width, height = rect
    for px in (p[0], floor(x), floor(x) + 1, floor(x + w), floor(x + w) - 1):
        for py in (p[1], floor(y), floor(y) + 1, floor(y + h), floor(y + h) - 1):
            inside = x <= px < x + w and y <= py < y + h
            assert (left <= px < left + width and top <= py < top + height) == inside
            assert uia._near_selection(row, ((px, py), (px, py))) == inside
    if width and height:  # UIA 只把含实际像素的行送入跨行判定。
        right, bottom = left + width - 1, top + height - 1
        for a, b in ((p, q), (p, (left, bottom)), ((left - 2, top), (left - 1, bottom))):
            # 分离轴定理：除横纵投影外，还要看四角是否全在线段的同一侧。
            ax, ay = a
            bx, by = b
            sides = [(bx - ax) * (j - ay) - (by - ay) * (i - ax)
                     for i in (left, right) for j in (top, bottom)]
            expected = (min(ax, bx) <= right and max(ax, bx) >= left
                        and min(ay, by) <= bottom and max(ay, by) >= top
                        and min(sides) <= 0 <= max(sides))
            assert uia._crosses_line(rect, (a, b)) == uia._crosses_line(rect, (b, a)) == expected


@given(st.booleans(), st.booleans(), st.integers(-2000, 2000))
@example(False, False, 10)
@example(True, True, 10)
def test_focus_rechecked_after_read(same, password, x):
    focus = iter(("original", "current"))

    def query(obj, slot, *args, **kwargs):
        if slot == 8:
            return next(focus)
        assert slot == 3 and args == ("original", "current")
        return SimpleNamespace(value=same)

    selected = uia.Selection("旧页", (x, 10, 60, 20))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(uia, "foreground", lambda: 10)
        patch.setattr(uia, "window_pid", lambda hwnd: 42)
        patch.setattr(uia, "_allowed", lambda pid: True)
        patch.setattr(uia, "_automation", lambda stack: object())
        patch.setattr(uia, "_client_area", lambda *args: True)
        patch.setattr(uia, "_get", query)
        patch.setattr(uia, "_interface", lambda stack, obj: obj)
        patch.setattr(uia, "_integer", lambda obj, slot: 42 if slot == 20 else password)
        patch.setattr(uia, "_selected", lambda *args: selected)
        result = uia.read(10, lambda: False, points=((x, 12), (x + 40, 12)))
        assert result == (selected if same and not password else None)


tokens = st.sampled_from(["2026-12-13T14:36:00+08:00", "二〇二六年十二月十三日", "¥12,345.67",
                          "ＡＢ－２０２６", "（2026）沪01民初123号", "￥１，２３４．５６", "Dec 13, 2026"])


@given(tokens, st.integers(1, 100), st.text(max_size=60))
@example("ＡＢ－２０２６", 8, "尾段")
@example("￥１，２３４．５６", 12, "尾段")
@example("2026-12-13T14:36:00+08:00", 16, "尾段")
def test_utf8_parts_preserve_fields(token, offset, suffix):
    budget = 3600 - (1 + (offset - 1) % (len(token.encode()) - 1))
    count, rest = divmod(budget, 3)
    prefix = "文" * (count - rest) + "😀" * rest
    source = prefix + token + "元。" + (suffix + "中英ABC\n") * 40
    parts = list(card._parts(source))
    assert "".join(parts) == source and all(0 < len(p.encode()) <= 3600 for p in parts)
    assert any(token in part for part in parts)


@given(st.integers(3601, 7200))
@example(3601)
def test_indivisible_identifier_rejected(length):
    with pytest.raises(TranslationError):
        list(card._parts("A" * length))


size = st.tuples(st.integers(1, 4096), st.integers(1, 4096))


@given(point, size, point, size, size)
def test_card_fits_screen(origin, screen, anchor, extent, requested):
    area = QRect(*origin, *screen)
    out = card.placement(QRect(*anchor, *extent), area, QSize(*requested))
    assert area.contains(out) and out.size() == QSize(*requested).boundedTo(area.size())


@given(st.lists(st.tuples(st.sampled_from(["press", "release", "reset"]), st.integers(1, 2),
                          st.integers(-9, 9), st.integers(-9, 9), st.integers(0, 501)),
                min_size=1, max_size=25))
@example([("press", 1, 0, 0, 0), ("release", 1, 8, 0, 500), ("press", 1, 0, 0, 0),
          ("release", 2, 9, 9, 0)])
@example([("press", 1, 0, 0, 0), ("release", 1, 0, 0, 0), ("press", 1, 0, 0, 501),
          ("release", 1, 0, 0, 0), ("press", 1, 0, 0, 500), ("release", 1, 4, 4, 0)])
def test_gesture_sequence(events):
    gesture = Gesture(500)
    now = 0
    down = click = None
    for action, hwnd, x, y, delay in events:
        now += delay
        if action == "reset":
            gesture.reset()
            down = click = None
        elif action == "press":
            gesture.press(hwnd, (x, y), now)
            down = hwnd, x, y, now
        else:
            fired = gesture.release(hwnd, (x, y), now)
            if not down or hwnd != down[0]:
                assert not fired
                click = None
            elif (x - down[1]) ** 2 + (y - down[2]) ** 2 >= 64:
                assert fired
                click = None
            elif now - down[3] > 500:
                assert not fired
                click = None
            else:
                assert fired == bool(click and click[0] == hwnd and down[3] - click[3] <= 500
                                     and abs(down[1] - click[1]) <= 4 and abs(down[2] - click[2]) <= 4)
                click = down
            down = None
