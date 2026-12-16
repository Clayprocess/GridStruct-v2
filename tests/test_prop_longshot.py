"""以虚拟卷轴的行像素为真值，横纵两条路径必须交付同一段正文。"""

from unittest.mock import Mock

from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule, run_state_machine_as_test
import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QRect
from PySide6.QtGui import QImage, QPixmap

from capture.longshot import ImageStitcher, LongShotFlow, MAX_STITCH_LENGTH
from capture.longshot_matching import (
    context_matches, find_context_shift, find_overlap, find_viewport_end,
)


def texture(height, seed=104):
    rows = np.random.default_rng(seed).integers(0, 1 << 24, (height, 120), dtype=np.uint32)
    rows[:, 0] = np.arange(height)
    return rows | np.uint32(255 << 24)


def pixmap(rows, horizontal=False):
    pixels = np.ascontiguousarray(np.rot90(rows) if horizontal else rows)
    h, w = pixels.shape
    image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_RGB32)
    return QPixmap.fromImage(image.copy())


def check_pixels(pm, expected):
    image = pm.toImage().convertToFormat(QImage.Format_RGB32)
    actual = np.frombuffer(image.constBits(), np.uint32).reshape(image.height(), image.width())
    if not np.array_equal(actual, expected):
        pytest.fail(f"成图与原卷轴不一致，实际尺寸 {actual.shape}，预期 {expected.shape}")


class LongShotStitchMachine(RuleBasedStateMachine):
    @initialize(height=st.integers(240, 1200), span=st.integers(56, 112),
                header=st.integers(0, 10), footer=st.integers(0, 10),
                repeat=st.integers(0, 10), noise=st.booleans())
    def start(self, height, span, header, footer, repeat, noise):
        self.page = texture(height)
        self.page[2 * span:2 * span + repeat] = self.page[span:span + repeat]
        self.header, self.footer, self.span = header, footer, span
        self.noise = noise
        self.limit = height - span
        self.vertical = ImageStitcher()
        self.horizontal = ImageStitcher(horizontal=True)
        self.y = self.cursor = 0
        self.length = span
        self.preserve = False
        assert self.feed(0)
        self.exact_prefix()
        # 先有一段确定可拼的历史，否则始终拒拼也会通过保尾断言。
        assert self.feed(8)

    def view(self, y, length):
        frame = self.page[y:y + length].copy()
        frame[:self.header] = self.page[:self.header]
        if self.footer:
            frame[-self.footer:] = self.page[-self.footer:]
        return frame

    def feed(self, y, *, reverse=False, recovery=None, foreign=False, shift=None):
        self.y = y
        frame = texture(self.span, 999) if foreign else self.view(y, self.span)
        results = []
        for horizontal, stitcher in enumerate((self.vertical, self.horizontal)):
            pm = pixmap(frame, horizontal)
            if recovery == "relocate":
                results.append(stitcher.relocate(pm))
            else:
                results.append(stitcher.feed(pm, reverse=reverse, recover=bool(recovery), shift=shift))
        assert results[0] == results[1]
        if results[0]:
            assert not foreign
            self.cursor = y
            end = y + self.span
            if end > self.length:
                self.length = end
                self.preserve = False
            elif reverse and not self.preserve and not recovery:
                self.length = end
            elif recovery or end < self.length:
                self.preserve = True
        return results[0]

    @rule(step=st.integers(1, 240))
    def scroll_forward(self, step):
        self.feed(min(self.limit, self.y + step))

    @rule(step=st.integers(1, 160), reverse=st.booleans())
    def scroll_backward(self, step, reverse):
        self.feed(max(0, self.y - step), reverse=reverse)

    @rule()
    def feed_duplicate(self):
        assert not self.feed(self.cursor)

    @rule()
    def feed_foreign_window(self):
        assert not self.feed(self.y, foreign=True)

    @rule(offset=st.integers(0, 1200), mode=st.sampled_from(["relocate", "recover"]))
    def relocate_to_history(self, offset, mode):
        y = min(offset, self.length - self.span)
        frame = pixmap(self.view(y, self.span))
        assert find_viewport_end(self.vertical.result, frame, header=self.header,
                                 footer=self.footer) == y + self.span
        assert self.feed(y, recovery=mode)

    @rule(step=st.integers(1, 12))
    def resume_after_recovery(self, step):
        y = max(0, self.length - self.span - step)
        assert self.feed(y, recovery="relocate")
        if y < self.limit:
            assert self.feed(min(y + step + 1, self.limit))

    @rule(step=st.integers(1, 28))
    def check_reference(self, step):
        y = min(self.cursor + step, self.limit)
        if y == self.cursor:
            return
        # 框外固定栏的动态噪声只能影响定位，绝不能写进成图。
        band = texture(24, 101)
        samples = []
        for pos in (self.cursor, y):
            rows = np.vstack([band[:12], self.view(pos, self.span), band[12:]])
            if self.noise and pos == y:
                rows[[2, -3], 30] ^= 1
            samples.append(pixmap(rows))
        motions = context_matches(*samples, 12, self.span)
        shift = find_context_shift(*samples, 12, self.span)
        if step <= 8:
            assert any(m.delta == y - self.cursor for m in motions)
        if len(motions) > 1:
            assert shift in (0, None)
        elif step <= 8 and not self.noise:
            assert shift == y - self.cursor
        if shift:
            assert shift == y - self.cursor
            assert any(m.delta == shift for m in motions)
            assert self.feed(y, shift=shift)

    @invariant()
    def exact_prefix(self):
        expected = self.view(0, self.length)
        for stitcher in (self.vertical, self.horizontal):
            assert stitcher.height == self.length <= MAX_STITCH_LENGTH
            assert stitcher.viewport_start == self.cursor
            assert stitcher._viewport_end == self.cursor + self.span
        check_pixels(self.vertical.result, expected)
        check_pixels(self.horizontal.result, np.rot90(expected))


def test_scroll_history(qapp):
    run_state_machine_as_test(LongShotStitchMachine)


@given(st.integers(1, 12), st.integers(0, 50), st.booleans())
@example(1, 0, True)
@example(1, 1, False)
@example(3, 2, False)
@example(8, 7, False)
def test_indistinguishable_rows(qapp, period, step, solid):
    tile = texture(period)
    if solid:
        tile[:] = tile[0, 0]
    page = np.tile(tile, (240 // period + 1, 1))
    a, b = pixmap(page[:120]), pixmap(page[step:step + 120])
    assert find_overlap(a, b) == 0
    assert find_context_shift(a, b, 30, 60) in (0, None)
    assert find_viewport_end(pixmap(page), b) == 0


@given(st.integers(50, 108), st.integers(1, 16), st.integers(0, 2))
@example(35, 8, 0)
@example(108, 12, 2)
def test_recovery_cannot_append_a_repeated_tail(qapp, period, extra, noise):
    page = texture(864)
    page[432:432 + period + extra] = np.tile(page[432 - period:432], (2, 1))[:period + extra]
    first, current = pixmap(page[216:432]), pixmap(page[432:648])
    stitcher = ImageStitcher()
    assert stitcher.feed(first) and stitcher.feed(pixmap(page[216 + extra:432 + extra]))
    assert stitcher.relocate(first)
    assert find_overlap(stitcher.result, current) == period + extra
    after = page[216:].copy()
    after[:noise, 40] ^= 1
    shift = find_context_shift(pixmap(page[:648]), pixmap(after), 216, 216)
    assert shift == 216 and stitcher.feed(current, shift=shift)
    assert stitcher.viewport_start == 216
    check_pixels(stitcher.result, page[216:648])


@given(st.integers(56, 110), st.integers(1, 4), st.integers(1, 6))
@example(87, 4, 6)
@example(59, 3, 4)
def test_small_step_with_reverse_competitor(qapp, span, footer, offset):
    # 前进 8 行时，底栏外露出的重复块仍能支持反向位移，不能只看正向候选。
    page = texture(240)
    repeat = offset + 8 - footer
    page[2 * span:2 * span + repeat] = page[span:span + repeat]
    band = texture(24, 101)
    frames = []
    for y in (span + offset, span + offset + 8):
        rows = np.vstack([band[:12], page[y:y + span - footer], page[-footer:], band[12:]])
        frames.append(pixmap(rows))
    assert {m.delta for m in context_matches(*frames, 12, span)} == {8 - span, 8}
    assert find_context_shift(*frames, 12, span) in (0, None)


@given(st.integers(2, 30))
@example(2)
@example(24)
def test_competing_edge_copy(qapp, overlap):
    # 边缘只有两种行，不足以提名，但横向纹理足以否决另一处接缝。
    page = texture(110)
    page[100 - overlap:100] = page[10:10 + overlap] = np.tile(page[10:12], (15, 1))[:overlap]
    a, b = pixmap(page[:100]), pixmap(page[10:])
    shifts = {m.delta for m in context_matches(a, b, 1, 98)}
    assert {10, 100 - overlap} <= shifts
    assert find_context_shift(a, b, 1, 98) in (0, None)


def test_short_edge_also_vetoes_shift_nomination(qapp):
    # 蓝图要求两帧提名也拒绝歧义。实际交付还会经由 context_matches 复核。
    page = texture(110)
    page[98:100] = page[10:12]
    a, b = pixmap(page[:100]), pixmap(page[10:])
    if {m.delta for m in context_matches(a, b, 10, 80)} != {10, 98}:
        pytest.fail("应同时保留原位移和仅露出两行的竞争位移")
    assert find_context_shift(a, b, 10, 80) in (0, None)


def replay(qapp, page, horizontal, steps):
    def sample(y):
        rows = page[y:y + 648].copy()
        rows[:168] = rows[480:] = page[0, 0]
        return pixmap(rows, horizontal)

    flow = LongShotFlow(qapp, lambda _: None)
    try:
        flow._horizontal = horizontal
        flow._inner = QRect(216, 0, 216, 120) if horizontal else QRect(0, 216, 120, 216)
        flow._reference = sample(0)
        flow._stitcher = ImageStitcher(horizontal)
        assert flow._stitcher.feed(flow._reference.copy(flow._inner))
        flow._bar = Mock()
        flow._bar.mode.isChecked.return_value = False
        flow._hook = Mock()
        flow._last_frame = flow._reference.copy(flow._inner)
        flow._running = True
        states = []
        for y in steps:
            flow._begin_sampling(False)
            flow._sample_deadline = -1
            flow._sample_frame(sample(y))
            stitcher = flow._stitcher
            states.append((stitcher.viewport_start, stitcher.height, flow._recovering))
            expected = page[216:216 + stitcher.height]
            check_pixels(stitcher.result, np.rot90(expected) if horizontal else expected)
        return states
    finally:
        flow.deleteLater()
        QCoreApplication.sendPostedEvents(flow, QEvent.DeferredDelete)


@given(st.integers(163, 216), st.booleans(), st.booleans())
@example(162, False, False)
@example(168, True, True)
@example(173, False, False)
@example(200, True, True)
def test_three_observations_cannot_authorize_a_gap(qapp, apparent, horizontal, jump):
    # #104：慢滚和跳过一段后补采看见完全相同的三帧，固定栏只露出中间 312 行。
    slow = texture(1200)
    slow[492:492 + 312 - apparent] = slow[168 + apparent:480]
    fast = slow.copy()
    fast[492:966] = slow[330:804]
    for a, b in ((0, 0), (162, 324), (324, 486)):
        assert np.array_equal(slow[168 + a:480 + a], fast[168 + b:480 + b])
    page, mid, end = (fast, 324, 486) if jump else (slow, 162, 324)
    stopped = [end, mid, end]
    slow_steps = range(81, end + 1, 81)
    states = replay(qapp, page, horizontal, [*stopped, *slow_steps])
    assert states[:3] == [(0, 216, True)] * 3
    if not jump and apparent != 162:
        assert states[3:] == [(y, y + 216, False) for y in slow_steps]
        return

    # 当前可见区的首尾是同一段正文，按半周期补采仍无法定位。
    assert np.array_equal(page[330:480], page[492:642])
    assert states[3:5] == [(81, 297, False), (81, 297, True)]
    # 单步最多半个可见区，避开第二段复制本身的周期。
    step = 156 if 324 - apparent != 156 else 155
    small_steps = [80, 161, 161 + step]
    if jump:
        small_steps.append(small_steps[-1] + 156)
    small_steps.append(end)
    states = replay(qapp, page, horizontal, [*stopped, *small_steps])
    assert states[3:] == [(y, y + 216, False) for y in small_steps]


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("first", [6, 12, 13, 24, 81])
def test_whole_visible_band_copy_cannot_bridge_a_gap(qapp, horizontal, first):
    page = texture(1100)
    page[492:804] = np.tile(page[330:492], (2, 1))[:312]
    # 0→81→162 与 0→81→324 的每一帧完全相同。
    assert np.array_equal(page[330:642], page[492:804])
    assert not np.array_equal(page[411:723], page[573:885])
    steps = [first, 324, 405, 80, 160, 240, 320, 400, 100, 251, 402, 405]
    states = replay(qapp, page, horizontal, steps)
    assert states[:3] == [(first, first + 216, False)] + [(first, first + 216, True)] * 2
    # 退回 80 不裁掉已保存的第 81 行。240 与 402 又有两种位置，歧义时保留前缀。
    assert states[3:5] == [(80, max(80, first) + 216, False), (160, 376, False)]
    assert states[5:8] == [(160, 376, True)] * 3
    assert states[8:] == [(100, 376, False), (251, 467, False), (402, 618, False), (405, 621, False)]


@pytest.mark.parametrize("horizontal", [False, True])
def test_half_period_cannot_prove_rollback(qapp, horizontal):
    page = texture(1100)
    page[492:804] = np.tile(page[330:492], (2, 1))[:312]
    for steps in ([81, 162, 243, 324], [6, 324, 81, 162, 243, 324], [6, 81, 324, 405]):
        states = replay(qapp, page, horizontal, steps)
        i = steps.index(81)
        assert states[i:] == [(81, 297, False)] + [(81, 297, True)] * (len(steps) - i - 1)
