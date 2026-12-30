"""长截图合成卷轴：计时只包围匹配或提交，生成样本和逐像素验收不计时。"""

from functools import lru_cache
import os
from time import perf_counter_ns

import cv2
from hypothesis import given, strategies as st
import numpy as np
import pytest

from capture.longshot_canvas import MAX_STITCH_LENGTH, StripCanvas
from capture.longshot_match import (
    MatchResult, MatchVerdict as V, classify_and_match, locate_in_history,
    match_with_context, plan_overlay_patches,
)

SEEDS = (75, 413, 991)
STEPS = (81, 122, 153, 187, 212, 247, 271, 305)
SMALL = (20, 25, 29, 36, 41, 47, 53, 60)
LARGE = (384, 400, 423, 435, 449, 467, 489, 512)
ACCEPT = (V.EXACT, V.TOLERANT)


@pytest.fixture(scope='module', autouse=True)
def single_thread():
    previous = cv2.getNumThreads()
    cv2.setNumThreads(1)
    yield
    cv2.setNumThreads(previous)


def text(page, label, x, y, scale=.55):
    cv2.putText(page, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, 32, 1, cv2.LINE_AA)


@lru_cache(12)
def document(seed, width=960, kind='report'):
    rng = np.random.default_rng(seed)
    page = np.full((3200 if width > 1920 else 1800, width), 249, np.uint8)
    if kind == 'sparse':
        for y in range(56, len(page), 186):
            text(page, str(rng.integers(100000, 999999)), 128, y)
    elif kind in ('ledger', 'periodic'):
        for y in range(0, len(page), 32):
            page[y] = 183
            value = rng.uniform(10, 99999) if kind == 'ledger' else 583.74
            for col, label in enumerate(('2026-04-01', 'CHECKED', 'USD', 'Transfer',
                                         f'{value:,.2f}', 'PAID', 'Details')):
                x = col * width // 7
                page[y:y+32, x] = 202
                text(page, label, x + 10, y + 22)
    else:
        words = 'Invoice assets monthly credit customer balance interest tax reference total'.split()
        y = 20
        while y < len(page):
            for x in range(24, width - 150, 285):
                label = f'{rng.choice(words)} {rng.integers(10000, 99999999):,}'
                text(page, label, x + int(rng.integers(32)), y, rng.choice([.49, .61, .75]))
                cv2.rectangle(page, (x, y+3), (x+int(rng.integers(25, 235)), y+6), 145, -1)
            y += int(rng.integers(25, 37))
    return page


@lru_cache(6)
def watermark(shape, dense, alpha):
    h, w = shape
    step_x, step_y = (245, 52) if dense else (298, 112)
    n = int(np.hypot(h, w)) + 80
    plane = np.zeros((n, n), np.uint8)
    for y in range(0, n, step_y):
        for x in range(0, n, step_x):
            cv2.putText(plane, 'STAFF ID 47-3952', (x, y), cv2.FONT_HERSHEY_SIMPLEX,
                        .77, 255, 2, cv2.LINE_AA)
        if dense:
            cv2.line(plane, (0, y+7), (n, y+7), 255, 1, cv2.LINE_AA)
    matrix = cv2.getRotationMatrix2D((n/2, n/2), 32, 1)
    matrix[:, 2] += [(w-n)/2, (h-n)/2]
    mask = cv2.warpAffine(plane, matrix, (w, h))
    return 255 - cv2.convertScaleAbs(mask, alpha=alpha)


def frame(page, pos, *, height=640, alpha=0, dense=True, fixed=False, hover=None):
    gray = page[pos:pos+height].copy()
    if fixed:
        gray[:72] = 104
        gray[-48:] = 140
        text(gray, 'Accounts payable', 47, 42)
        text(gray, 'Export', 600, height-15)
        cv2.circle(gray, (881, 516), 28, 73, -1)
    if hover is not None:
        rng = np.random.default_rng(hover)
        y = 90 + hover % 4 * 40
        gray[y:y+26] = cv2.subtract(gray[y:y+26], 29)
        gray[244:406, -330:] = cv2.resize(rng.integers(0, 256, (28, 51), np.uint8), (330, 162))
        x = 50 + 260 * (hover % 2)
        gray[350:420, x:x+235] = 145
        text(gray, 'Open attachment', x + 20, 385)
        gray[502:519, x:x+2] = 0
    if alpha:
        gray = cv2.multiply(gray, watermark(gray.shape, dense, alpha), scale=1/255)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGRA)


def timings(label, samples):
    median, p95 = np.percentile(samples, [50, 95]) / 1e6
    print(f'{label}: n={len(samples)} p50={median:.3f} p95={p95:.3f} ms')


@pytest.mark.parametrize('scene', [
    'light', 'dense', 'fixed', 'hover', 'ledger', 'sparse', 'small', 'large', 'large_dense',
    'rollback', 'rollback_dense', 'wide', 'wide_dense', 'combined',
    'ledger_dense', 'sparse_dense', '4k_dense',
])
def test_known_motion(scene):
    width, h = (3840, 2160) if scene.startswith('4k') else (1400, 900) if scene.startswith('wide') else (960, 640)
    kind = scene.split('_')[0]
    steps = SMALL if scene == 'small' else LARGE if kind == 'large' else STEPS
    samples, errors = [], []
    for seed, opacity in zip(SEEDS, (.10, .17, .25)):
        if width == 3840 and seed != SEEDS[-1]:
            continue
        page = document(seed, width, kind if kind in ('ledger', 'sparse') else 'report')
        alpha = opacity if 'dense' in scene or scene in ('light', 'combined') else 0
        if scene in ('ledger_dense', 'sparse_dense'):
            alpha = .25
        options = dict(height=h, alpha=alpha, dense=scene != 'light', fixed=scene == 'fixed')
        dynamic = scene in ('hover', 'combined')
        for i, step in enumerate(steps):
            pos = 23*i
            a = frame(page, pos, **options, hover=i if dynamic else None)
            if kind == 'rollback':
                canvas = StripCanvas()
                canvas.seed(a)
                canvas.apply_match(frame(page, pos+320, **options), MatchResult(V.EXACT, 320, seam_row=h-320))
                index = canvas.history_index()
                b = frame(page, pos+320-step, **options)
                step = -step
                start = perf_counter_ns()
                result = locate_in_history(index, b)
            else:
                b = frame(page, pos+step, **options, hover=i+1 if dynamic else None)
                start = perf_counter_ns()
                result = classify_and_match(a, b)
            samples.append(perf_counter_ns() - start)
            if result.verdict not in ACCEPT or result.delta != step:
                errors.append((seed, step, result))
            if scene == 'fixed':
                assert (result.header, result.footer) == (72, 48)
                patches = plan_overlay_patches(a, b, step, result.header, result.seam_row)
                canvas = StripCanvas()
                canvas.seed(a)
                canvas.apply_match(b, result, patches=patches)
                expected = frame(page, pos, height=h+step)
                expected[:72], expected[step+488:] = a[:72], b[488:]
                assert np.array_equal(pixels(canvas.materialize()), expected)
            if scene in ('light', 'dense', 'sparse', 'sparse_dense'):
                assert (result.header, result.footer) == (0, 0)
            if alpha:
                assert result.verdict == V.TOLERANT
            if scene in ('small', 'large', 'wide', 'rollback'):
                assert result.verdict == V.EXACT
    timings(scene, samples)
    assert not errors, errors


@pytest.mark.parametrize('scene', ['white', 'periodic', 'animation', 'foreign', 'gap', 'periodic_dense', 'swap'])
def test_no_commit(scene):
    samples = []
    for seed in SEEDS:
        page = document(seed, kind='periodic' if scene.startswith('periodic') else 'report')
        for i, step in enumerate(STEPS):
            y = 23*i
            alpha = .25 if scene in ('periodic_dense', 'swap') else 0
            a = frame(page, y, alpha=alpha)
            b = frame(page, y+step, alpha=alpha)
            if scene == 'white':
                a.fill(255)
                b.fill(255)
            elif scene == 'animation':
                a, b = frame(page, y, hover=i), frame(page, y, hover=i+1)
            elif scene == 'foreign':
                b = frame(document(seed+1), y)
            elif scene == 'gap':
                b = frame(page, y+740)
            elif scene == 'swap':
                b[:, 480:] = frame(document(seed+1), y, alpha=alpha)[:, 480:]
            start = perf_counter_ns()
            result = classify_and_match(a, b)
            samples.append(perf_counter_ns() - start)
            assert result.verdict not in ACCEPT and result.delta == 0, (seed, step, result)
            if scene == 'animation':
                assert result.verdict == V.IN_PLACE_DYNAMIC and not result.bottom_dynamic
            if scene == 'swap':
                assert result.verdict == V.CONFLICT
    timings(scene, samples)


@pytest.mark.parametrize('period', [551, 566, 580, 596, 605, 612, 621, 628])
def test_near_screen_alias(period):
    samples = []
    for seed in (10, 188, 1234):
        tile = document(seed)[:period]
        page = np.tile(tile, (3, 1))
        a = frame(page, 0, alpha=.25)
        for d in (3, 7, 8, 9, 11, 14, 17, 19):
            b = frame(page, period+d, alpha=.25)
            assert np.array_equal(b, frame(page, d, alpha=.25))
            start = perf_counter_ns()
            result = classify_and_match(a, b, allow_reverse=False)
            samples.append(perf_counter_ns() - start)
            assert result.verdict not in ACCEPT, (seed, period, d, result)
    timings(f'period {period}', samples)


@pytest.mark.parametrize('x', [8, 411, 822])
@pytest.mark.parametrize('angle, color', [(19, (96, 96, 96)), (-43, (34, 40, 211)), (57, (224, 83, 36))])
def test_local_edge_texture_vetoes_large_jump(x, angle, color):
    h, w = 612, 960
    y_grid, x_grid = np.ogrid[:h, :w]
    rad = np.deg2rad(angle)
    stripe = (y_grid*np.cos(rad) + x_grid*np.sin(rad)) % 37 < 5
    for overlap, small in ((18, 7), (31, 11), (50, 13)):
        tile = document(951)[:h-overlap].copy()
        tile[:72] = 249
        for y in range(12, 72, 19):
            text(tile, str(y*9731), x, y, .48)
        page = np.tile(tile, (3, 1))
        jump = len(tile)+small
        a, b = (frame(page, pos, height=h) for pos in (0, jump))
        assert np.array_equal(b, frame(page, small, height=h))
        for view in (a, b):
            view[stripe, :3] = view[stripe, :3]*.75 + np.array(color)*.25
        result = classify_and_match(a, b, allow_reverse=False)
        assert result.verdict == V.AMBIGUOUS and result.delta == 0, (jump, result)


def pixels(image):
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


@pytest.mark.parametrize('area', [np.s_[:, :480], np.s_[:, 480:], np.s_[160:480, :],
                                  np.s_[:320, :], np.s_[320:, :]])
@pytest.mark.parametrize('alpha', [0, .25])
def test_one_sided_clear_is_a_conflict(area, alpha):
    old, new = (frame(document(875), pos, alpha=alpha) for pos in (0, 168))
    new[area] = 255
    for a, b in ((old, new), (new, old)):
        canvas = StripCanvas()
        canvas.seed(a)
        result = classify_and_match(a, b)
        assert result.verdict == V.CONFLICT and not result.delta
        assert canvas.apply_match(b, result) is None
        assert np.array_equal(pixels(canvas.materialize()), a)


@pytest.mark.parametrize('alpha', [0, .25])
@pytest.mark.parametrize('scene', ['white', 'foreign', 'same_layout'])
def test_short_conflict_inside_rewritten_tail(alpha, scene):
    h = 599
    page = document(278, 995).copy()
    other = document(279, 995).copy()
    if scene == 'same_layout':
        # 同坐标、同字体的数字被换成另一组，不能仅靠笔画相关性放行。
        for doc, value in ((page, '31285.13'), (other, '89470.66')):
            doc[h-48:h] = 249
            for x in range(20, 950, 130):
                text(doc, value, x, h-4)
    old = frame(page, 0, height=h, alpha=alpha)
    for lost in (20, 31, 43):
        step = h - h//2 - lost
        new = frame(page, step, height=h, alpha=alpha)
        assert classify_and_match(old, new).delta == step
        replacement = frame(other, step, height=h, alpha=alpha)
        new[h//2:] = 255 if scene == 'white' else replacement[h//2:]
        result = classify_and_match(old, new)
        assert result.verdict == V.CONFLICT and not result.delta, (lost, result)
        canvas = StripCanvas()
        canvas.seed(old)
        assert canvas.apply_match(new, result) is None
        assert np.array_equal(pixels(canvas.materialize()), old)


@pytest.mark.parametrize('alpha', [0, .25])
@pytest.mark.parametrize('clear', [True, False])
def test_half_screen_conflict_cannot_trim_history(alpha, clear):
    page = document(821, 1024)
    first, last, back = (frame(page, pos, alpha=alpha) for pos in (0, 197, 88))
    canvas = StripCanvas()
    canvas.seed(first)
    canvas.apply_match(last, classify_and_match(first, last))
    saved = pixels(canvas.materialize())
    assert locate_in_history(canvas.history_index(), back).delta == -109
    replacement = frame(document(823, 1024), 26, alpha=alpha)
    for area in (np.s_[:, :512], np.s_[:, 512:], np.s_[:320, :], np.s_[320:, :]):
        bad = back.copy()
        bad[area] = 255 if clear else replacement[area]
        match = locate_in_history(canvas.history_index(), bad)
        assert match.verdict == V.CONFLICT and not match.delta, (area, match)
        assert canvas.apply_match(bad, match, reverse_trim=True) is None
        assert canvas.apply_match(bad, match, relocate_only=True) is None
        assert canvas.viewport_start == 197 and np.array_equal(pixels(canvas.materialize()), saved)


@pytest.mark.parametrize('bg, line', [(102, False), (237, False), (255, True)])
@pytest.mark.parametrize('horizontal', [False, True])
def test_light_bars_survive_reverse_trim(bg, line, horizontal):
    # 边界在正文自然空白内时，不能把整段空白都计入固定栏。
    page = document(312, 734).copy()
    page[page == 249] = 255
    top, footer, h = 47, 59, 528

    def view(y, size=h):
        gray = page[y:y+size].copy()
        gray[:top] = gray[-footer:] = bg
        text(gray, 'File', 20, 26)
        text(gray, 'Next', 610, size-21)
        if line:
            gray[top-1] = gray[-footer] = 228
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGRA)

    def screen(rows):
        return rows.swapaxes(0, 1) if horizontal else rows

    canvas = StripCanvas(horizontal=horizontal)
    prev = view(0)
    canvas.seed(screen(prev))
    pos = 0
    for y in (17, 178, 83, 32):
        curr = view(y)
        result = classify_and_match(prev, curr)
        assert (result.delta, result.header, result.footer) == (y-pos, top, footer)
        stats = canvas.apply_match(screen(curr), result, reverse_trim=True)
        assert stats.trimmed == (y < pos)
        assert np.array_equal(pixels(canvas.materialize()), screen(view(0, h+y)))
        prev, pos = curr, y


@pytest.mark.parametrize('width', [965, 1536])
def test_short_unruled_labels_survive_reverse_trim(width):
    top, footer, h = 53, 61, 661
    page = document(236, width).copy()
    page[page == 249] = 255
    # 正文边上的窄标尺使第一行和末行都能观察到位移，不给栏本身加分隔线。
    page[:, 0:12] = (np.arange(len(page)) % 127 + 80)[:, None]

    def view(pos, size=h):
        gray = page[pos:pos+size].copy()
        gray[:top] = gray[-footer:] = 255
        text(gray, 'ID', width-72, 34)
        text(gray, 'OK', 27, size-24)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGRA)

    canvas = StripCanvas()
    old = view(0)
    canvas.seed(old)
    for pos in (201, 99, 82):
        new = view(pos)
        match = classify_and_match(old, new)
        assert (match.delta, match.header, match.footer) == (pos-canvas.viewport_start, top, footer)
        canvas.apply_match(new, match, reverse_trim=True)
        assert np.array_equal(pixels(canvas.materialize()), view(0, h+pos))
        old = new


def test_shared_whitespace_is_not_a_bar():
    doc = document(285).copy()
    doc[:140] = doc[532:790] = 248
    for alpha in (0, .25):
        a, b = (frame(doc, y, alpha=alpha) for y in (0, 65))
        result = classify_and_match(a, b)
        assert (result.delta, result.header, result.footer) == (65, 0, 0)


def test_bottom_activity_and_reverse():
    page = document(75)
    a = frame(page, 0)
    b = a.copy()
    b[580:604, 430:530] = 0
    result = classify_and_match(a, b)
    assert result.verdict == V.IN_PLACE_DYNAMIC and result.bottom_dynamic and not result.delta
    for alpha in (0, .25):
        a, b = (frame(page, y, alpha=alpha) for y in (0, 111))
        assert classify_and_match(b, a).delta == -111
        assert classify_and_match(b, a, allow_reverse=False).verdict not in ACCEPT


@pytest.mark.parametrize('alpha', [0, .25])
def test_short_context(alpha):
    for seed in SEEDS:
        for i, d in enumerate(SMALL):
            a, b = (frame(document(seed), 23*i+y, height=360, alpha=alpha) for y in (0, d))
            match, = match_with_context(a, b, 120, 120)
            assert match.verdict in ACCEPT and match.delta == d and 0 <= match.seam_row <= 120-d
            canvas = StripCanvas()
            canvas.seed(a[120:240])
            canvas.apply_match(b[120:240], match)
            expected = np.vstack((a[120:120+d+match.seam_row], b[120+match.seam_row:240]))
            assert np.array_equal(pixels(canvas.materialize()), expected)


@pytest.mark.parametrize("reverse", [False, True])
def test_repeated_edge_cannot_override_longer_body_with_hover(reverse):
    page = np.random.default_rng(195).integers(0, 256, (900, 192, 4), np.uint8)
    page[:, :, 3] = 255
    # 两张卡片的标题相同。鼠标悬停只破坏长交叠中的一小块，短副本仍像素全等。
    page[550:640] = page[140:230]
    a, b = page[:720].copy(), page[140:860].copy()
    b[240:264, 90:100, :3] = 0
    if reverse:
        a, b = b, a
    match = classify_and_match(a, b, footer_hint=80)
    assert match.verdict == V.AMBIGUOUS
    assert match.delta == 0 and not match.competitors


@pytest.mark.parametrize('reverse', [False, True])
def test_sparse_orders_reject_repeated_card_despite_blank_rows(reverse):
    from capture.longshot_engine import Frame, ScrollSequence, TrackStatus

    page = np.full((900, 480, 4), 255, np.uint8)
    for i, line in enumerate(range(12, 900, 36)):
        cv2.putText(page, f'Order {i:06d} - item {379*i}', (10, line),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 0, 255), 1, cv2.LINE_AA)
    page[:, :, 3] = 255
    page[550:640] = page[140:230]
    a, b = page[:640], page[140:780].copy()
    b[240:264, 90:100, :3] = 0
    if reverse:
        a, b = b, a
    seq = ScrollSequence(a)
    motion = seq.advance(Frame(b))
    assert motion.verdict == V.AMBIGUOUS and not motion.competitors
    assert seq.track == TrackStatus.DETACHED_AMBIGUOUS and seq.stats.total_length == 640
    assert np.array_equal(pixels(seq.canvas.materialize()), a)


def test_edge_and_half_period_cannot_bridge_a_gap():
    page = np.random.default_rng(55).integers(0, 256, (1100, 120, 4), np.uint8)
    page[98:100] = page[10:12]
    candidates = match_with_context(page[:100], page[10:110], 10, 80)
    assert {c.delta for c in candidates} == {10, 98}
    assert all(c.verdict == V.AMBIGUOUS for c in candidates)
    page[492:804] = np.tile(page[330:492], (2, 1, 1))[:312]

    def sample(pos):
        view = page[pos:pos+648].copy()
        view[:168] = view[-168:] = page[0, 0]
        return view

    assert np.array_equal(sample(162), sample(324))
    assert match_with_context(sample(0), sample(81), 216, 216)[0].delta == 81
    for start, end in ((0, 324), (0, 162), (81, 162), (81, 324), (162, 324)):
        assert not any(m.verdict in ACCEPT for m in match_with_context(sample(start), sample(end), 216, 216))


@pytest.mark.parametrize('alpha', [0, .25])
def test_native_button_repairs_only_covered_pixels(alpha):
    mask = np.zeros((640, 960), np.uint8)
    cv2.circle(mask, (881, 516), 28, 1, -1)
    for seed in SEEDS:
        for i, d in enumerate(STEPS):
            page = document(seed)
            a, b = (frame(page, 23*i+y, fixed=True, alpha=alpha) for y in (0, d))
            match = classify_and_match(a, b)
            assert match.delta == d and match.seam_row <= 488
            # 即使接缝选在按钮下方，修补也必须恰好覆盖旧按钮，不能侵入旁边的水印。
            late = MatchResult(V.TOLERANT, d, 72, 48, 592-d)
            patch, = plan_overlay_patches(a, b, d, 72, late.seam_row)
            assert (patch.y_dst+d, patch.x, patch.h, patch.w) == (488, 853, 57, 57)
            assert np.array_equal(patch.mask, mask[488:545, 853:910])
            canvas = StripCanvas()
            canvas.seed(a)
            canvas.apply_match(b, late, patches=[patch])
            expected = np.vstack((a[:592], b[592-d:]))
            expected[:640][mask != 0] = b[:640-d][mask[d:] != 0]
            assert np.array_equal(pixels(canvas.materialize()), expected)


def test_dense_watermark_is_not_a_button():
    for seed in SEEDS:
        for i, d in enumerate(STEPS):
            a, b = (frame(document(seed), 23*i+y, alpha=.25) for y in (0, d))
            assert not plan_overlay_patches(a, b, d, 0, 640-d)


def test_seam_avoids_ink_and_preserves_watermark_phase():
    doc = document(991).copy()
    doc[560:580] = 255
    a, b = (frame(doc, y, alpha=.25) for y in (0, 187))
    match = classify_and_match(a, b)
    cut = match.seam_row + match.delta
    assert match.verdict == V.TOLERANT and not np.any(doc[cut-3:cut+4] < 200)
    canvas = StripCanvas()
    canvas.seed(a)
    canvas.apply_match(b, match)
    assert np.array_equal(pixels(canvas.materialize()), np.vstack((a[:cut], b[match.seam_row:])))


@given(st.booleans(), st.integers(0, 10), st.integers(0, 10),
       st.lists(st.integers(1, 49), min_size=3, max_size=8))
def test_strip_history(horizontal, header, footer, steps):
    page = np.random.default_rng(17).integers(0, 256, (640, 120, 4), np.uint8)
    span = 96

    def screen(rows):
        return rows.swapaxes(0, 1) if horizontal else rows

    def view(y, n=span):
        rows = page[y:y+n].copy()
        rows[:header] = page[:header]
        rows[n-footer:] = page[len(page)-footer:]
        return rows

    canvas = StripCanvas(horizontal=horizontal, dpr=1.5)
    canvas.seed(screen(view(0)))
    y = 0
    for step in steps:
        a, b = view(y), view(y+step)
        result = classify_and_match(a, b)
        assert (result.verdict, result.delta, result.header, result.footer) == (V.EXACT, step, header, footer)
        stats = canvas.apply_match(screen(b), result)
        y += step
        assert stats.viewport_start == y and stats.viewport_end == stats.total_length == span+y
        b.fill(0)
        assert np.array_equal(pixels(canvas.materialize()), screen(view(0, span+y)))
        assert canvas.apply_match(screen(a), MatchResult(V.CONFLICT)) is None
    for target, relocate in ((y-1, False), (1, True), (0, False)):
        b = view(target)
        result = locate_in_history(canvas.history_index(), b, header=header, footer=footer)
        assert result.verdict == V.EXACT and result.delta == target-canvas.viewport_start
        stats = canvas.apply_match(screen(b), result, reverse_trim=True, relocate_only=relocate)
        assert stats.trimmed == (target == y-1) and canvas.preserve_tail == (target != y-1)
        assert np.array_equal(pixels(canvas.materialize()), screen(view(0, span+y-1)))
    tail = screen(page[-8:])
    image = canvas.materialize(tail_bgra=tail)
    assert image.devicePixelRatio() == 1.5 and canvas.length == span+y-1
    expected = screen(np.vstack((view(0, span+y-1), page[-8:])))
    assert np.array_equal(pixels(image), expected)
    assert np.array_equal(pixels(canvas.render_preview(512, 512, 1, tail_bgra=tail)), expected)


def test_relocate_preserves_pixels_until_extension():
    page = document(75)
    a, b, back, next_frame = (frame(page, y, alpha=.25) for y in (0, 230, 117, 270))
    canvas = StripCanvas()
    canvas.seed(a)
    preview = pixels(canvas.render_preview(120, 250, 1))
    canvas.apply_match(b, classify_and_match(a, b))
    assert np.array_equal(pixels(canvas.render_preview(120, 250, 1))[:32], preview[:32])
    old = pixels(canvas.materialize())
    match = locate_in_history(canvas.history_index(), back)
    assert match.delta == -113 and match.verdict == V.TOLERANT
    canvas.apply_match(back, match, relocate_only=True)
    assert canvas.preserve_tail
    canvas.apply_match(next_frame, classify_and_match(back, next_frame))
    assert not canvas.preserve_tail
    assert np.array_equal(pixels(canvas.materialize()), np.vstack((old, next_frame[-40:])))


def test_append_at_limit():
    canvas = StripCanvas()
    rows = np.random.default_rng(25).integers(0, 256, (900, 1400, 4), np.uint8)
    canvas.seed(rows)
    samples = []
    while not canvas.at_limit:
        rows = np.roll(rows, -180, axis=0)
        start = perf_counter_ns()
        stats = canvas.apply_match(rows, MatchResult(V.EXACT, 180, seam_row=720))
        samples.append(perf_counter_ns()-start)
    timings('append 1400×29000', samples)
    assert np.percentile(samples, 95) < 1_000_000
    assert stats.total_length == stats.viewport_end == MAX_STITCH_LENGTH == 29000
    assert canvas.apply_match(rows, MatchResult(V.EXACT, 180)) is None
    image = canvas.materialize(tail_bgra=rows[:10])
    assert image.height() == 29000 and image.width() == 1400
    last = np.frombuffer(image.constBits(), np.uint8).reshape(29000, 1400, 4)[-20:]
    assert np.array_equal(last, rows[720:740])


def test_track_cannot_turn_a_gap_into_a_perfect_small_step():
    rng = np.random.default_rng(10)
    tile = np.full((624, 960), 249, np.uint8)
    for y in range(0, 624, 48):
        tile[y+3:y+13, ::2] = rng.integers(0, 256, (10, 480), np.uint8)
    page = np.tile(tile, (3, 1))
    a, b, c = (frame(page, pos) for pos in (0, 648, 24))
    for view in (a, b, c):
        view[:, 0, :3] = np.arange(640, dtype=np.uint8)[:, None]
    assert np.array_equal(b, c)
    for reverse in (False, True):
        result = classify_and_match(a, b, allow_reverse=reverse)
        assert result.verdict == V.AMBIGUOUS and result.delta == 0
        gap = classify_and_match(a, b, allow_reverse=reverse, expected_delta=648)
        assert (gap.verdict, gap.delta) == (V.NO_OVERLAP, 648)
        assert gap.period == 624 and 648 in gap.unverifiable
        assert classify_and_match(a, b, expected_delta=24, expected_tolerance=2).verdict == V.AMBIGUOUS


_ALIAS_STEPS = (3, 7, 8, 9, 11, 14, 17, 19, 24)


@pytest.mark.parametrize('h,w,periods,steps,total', [
    (640, 960, range(560, 629, 4), _ALIAS_STEPS, 972),
    (640, 960, range(605, 631), _ALIAS_STEPS+(25, 29, 36), 1872),
    (2160, 3840, (2050, 2100, 2112, 2120, 2136, 2140, 2144, 2148, 2152),
     (3, 8, 11, 19, 24, 25), 108),
], ids=['972', '1872', '4k-108'])
def test_periodic_jump_matrix(h, w, periods, steps, total):
    errors, samples = [], []
    for seed in ((10,) if h == 2160 else (10, 188, 1234)):
        for p in periods:
            page = np.tile(document(seed, w)[:p], (3, 1))
            for alpha in (.10, .25):
                a = frame(page, 0, height=h, alpha=alpha)
                for d in steps:
                    b = frame(page, p+d, height=h, alpha=alpha)
                    assert np.array_equal(b, frame(page, d, height=h, alpha=alpha))
                    start = perf_counter_ns()
                    result = classify_and_match(a, b, allow_reverse=False)
                    samples.append(perf_counter_ns()-start)
                    if result.verdict in ACCEPT or result.delta:
                        errors.append((p, d, alpha, seed, result))
    timings(f'periodic false joins {len(errors)}/{total}', samples)
    assert len(samples) == total and not errors, errors[:5]


def toolbar_pair(h, w, step):
    page = document(4242, w).copy()
    tile = np.random.default_rng(82).integers(0, 256, (4, w), np.uint8)
    bar = np.tile(tile, (12, 1))
    for x in range(20, w, 160):
        text(bar, 'Add', x, 30)
    page[:48] = page[h-40:h+8] = bar
    shifted = cv2.warpAffine(page, np.float32([[1, 0, 0], [0, 1, -step]]), (w, h),
                             flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return frame(page, 0, height=h), frame(shifted, 0, height=h)


@pytest.mark.parametrize('h,w', [(520, 640), (2160, 3840)])
@pytest.mark.parametrize('step', [10, 10.4])
def test_repeated_toolbar(h, w, step):
    a, b = toolbar_pair(h, w, step)
    result = classify_and_match(a, b, allow_reverse=False)
    assert result.verdict == (V.EXACT if step == 10 else V.TOLERANT)
    assert result.delta == 10
    if step != 10:
        assert result.seam_row == h-10


@pytest.mark.parametrize('step', [10, 10.4])
def test_repeated_edges_without_distinct_body(step):
    tile = np.random.default_rng(41).integers(0, 256, (4, 640), np.uint8)
    page = np.tile(tile, (140, 1))
    b = cv2.warpAffine(page, np.float32([[1, 0, 0], [0, 1, -step]]), (640, 520))
    result = classify_and_match(frame(page, 0, height=520), frame(b, 0, height=520))
    assert result.verdict not in ACCEPT and result.delta == 0


@pytest.mark.parametrize('h,w', [(520, 640), (2160, 3840)])
@pytest.mark.parametrize('bad', ['row', 'last', 'amount', 20, 31, 43])
def test_interpolation_does_not_hide_rewrites(h, w, bad):
    a, b = toolbar_pair(h, w, 10.4)
    cut = h-10
    if bad == 'row':
        b[cut-64, :, :3] = 0
    elif bad == 'last':
        b[cut-1, 140:154, :3] = 255
    elif bad == 'amount':
        cv2.putText(b, '89470.66', (120, cut-58), cv2.FONT_HERSHEY_SIMPLEX,
                    .55, (32, 32, 32, 255), 1, cv2.LINE_AA)
    else:
        b[cut-bad:cut, :, :3] = 255
    result = classify_and_match(a, b)
    assert result.verdict not in ACCEPT and not result.delta


def match_pixel_work(a, b):
    # 单独测量匹配热点算子的逻辑像素访问，避免把计数开销带入计时。
    # resize 按输出采样点计，其他算子按输入像素计，重复访问也累计。
    pixels = 0

    def measure(operation):
        def counted(*args, **kwargs):
            nonlocal pixels
            if operation is cv2_resize:
                width, height = args[1]
                pixels += width*height
            else:
                for array in args:
                    if isinstance(array, np.ndarray) and array.ndim >= 2:
                        pixels += array.size if operation is einsum else array.shape[0]*array.shape[1]
            return operation(*args, **kwargs)
        return counted

    cv2_resize, einsum = cv2.resize, np.einsum
    with pytest.MonkeyPatch.context() as patch:
        for name in ('resize', 'cvtColor', 'Sobel', 'norm', 'absdiff', 'inRange',
                     'countNonZero', 'addWeighted'):
            patch.setattr(cv2, name, measure(getattr(cv2, name)))
        patch.setattr(np, 'einsum', measure(einsum))
        patch.setattr(np, 'array_equal', measure(np.array_equal))
        classify_and_match(a, b)
    return pixels


def measure_4k_match(scene):
    h, w = 2160, 3840
    samples = []
    if scene == 'dense':
        page = document(991, w)
        pairs = [(frame(page, i*23, height=h, alpha=.25),
                  frame(page, i*23+step, height=h, alpha=.25), step)
                 for i, step in enumerate(STEPS)]
    elif scene == 'periodic':
        page = np.tile(document(10, w)[:2120], (3, 1))
        pairs = [(frame(page, 0, height=h, alpha=.25), frame(page, 2144, height=h, alpha=.25), 0)]
    else:
        pairs = [(*toolbar_pair(h, w, 10.4), 10)]
    work = max(match_pixel_work(a, b) for a, b, _ in pairs)
    for a, b, step in pairs * (80//len(pairs)):
        start = perf_counter_ns()
        result = classify_and_match(a, b)
        samples.append(perf_counter_ns()-start)
        assert result.delta == step and (result.verdict in ACCEPT) == bool(step)
    timings(f'4K {scene} pixels={work}', samples)
    # 热点访问合计不得超过七次全帧，防止多峰反证重读整张 4K 图。
    assert 0 < work <= 7*h*w
    return np.percentile(samples, 95)/1e6


@pytest.fixture(scope='module')
def dense_4k_p95():
    return measure_4k_match('dense')


@pytest.mark.parametrize('scene', ['dense', 'periodic', 'toolbar'])
def test_4k_match_budget(scene, dense_4k_p95):
    p95 = dense_4k_p95 if scene == 'dense' else measure_4k_match(scene)
    assert p95 <= max(1.8*dense_4k_p95, dense_4k_p95+10)
    if limit := os.getenv('GRIDSTRUCT_STRICT_4K_MS'):
        assert p95 < float(limit)


@pytest.mark.parametrize('period', [2148, 2152])
def test_short_period_with_a_blinking_caret(period):
    page = np.tile(document(10, 3840)[:period], (3, 1))
    a, b = (frame(page, pos, height=2160, alpha=.25) for pos in (0, period+3))
    b[-7:-2, 100:103, :3] = 0
    for left, right in ((a, b), (b, a)):
        result = classify_and_match(left, right)
        assert result.verdict not in ACCEPT and not result.delta


def test_isolated_two_row_duplicate_still_vetoes_exact():
    page = np.random.default_rng(55).integers(0, 256, (110, 120, 4), np.uint8)
    page[98:100] = page[10:12]
    result = classify_and_match(page[:100], page[10:])
    assert result.verdict == V.AMBIGUOUS and not result.delta


def test_exact_jump_with_caret_only_in_new_rows():
    page = np.tile(document(10)[:610], (3, 1))
    a, b = (frame(page, pos) for pos in (0, 634))
    b[-7:-2, 100:103, :3] = 0
    assert np.array_equal(a[24:], b[:-24])
    result = classify_and_match(a, b)
    assert result.verdict == V.AMBIGUOUS and not result.delta


@pytest.mark.parametrize('alpha', [0, .25])
def test_stationary_overlay_cannot_disprove_a_period(alpha):
    page = np.tile(document(10)[:600], (3, 1))
    a, b = (frame(page, pos, alpha=alpha) for pos in (0, 624))
    for view in (a, b):
        view[-6:-1, 240:720, :3] = 0
    result = classify_and_match(a, b)
    assert result.verdict not in ACCEPT and not result.delta


@pytest.mark.parametrize('step', [10, 10.4])
@pytest.mark.parametrize('row', [110, 200, 485, 509])
def test_isolated_rewrite_on_plain_page(step, row):
    page = document(4242, 640)
    shifted = cv2.warpAffine(page, np.float32([[1, 0, 0], [0, 1, -step]]), (640, 520))
    a, b = frame(page, 0, height=520), frame(shifted, 0, height=520)
    assert classify_and_match(a, b).delta == 10
    b[row, 100:120, :3] = 0
    result = classify_and_match(a, b)
    assert result.verdict not in ACCEPT and not result.delta


def test_relock_after_periodic_table():
    from capture.longshot_engine import Frame, ScrollSequence, TrackStatus
    from tools.check_longshot_windows import synthetic_page

    page = synthetic_page(height=1248)
    page[:648] = np.tile(page[:96], (8, 1, 1))[:648]
    seq = ScrollSequence(page[:648].copy())
    rejected = seq.advance(Frame(page[96:744].copy()))
    assert (rejected.verdict, rejected.delta) == (V.AMBIGUOUS, 0)
    assert seq.track == TrackStatus.DETACHED_AMBIGUOUS and seq.canvas.length == 648
    recovered = seq.advance(Frame(page[600:].copy()))
    assert (recovered.verdict, recovered.delta) == (V.EXACT, 600)
    assert seq.track == TrackStatus.LOCKED and seq.canvas.length == 1248
    assert np.array_equal(pixels(seq.canvas.materialize()), page)
    assert classify_and_match(page[600:], page[:648]).delta == -600


@pytest.mark.parametrize('alpha', [.1, .17])
def test_fractional_amount_under_watermark(alpha):
    def view(label, step):
        page = document(4242, 640).copy()
        page[420:470] = 249
        text(page, label, 120, 456)
        shifted = cv2.warpAffine(page, np.float32([[1, 0, 0], [0, 1, -step]]), (640, 520))
        return frame(shifted, 0, height=520, alpha=alpha)

    a = view('31285.13', 0)
    assert classify_and_match(a, view('31285.13', 10.4)).delta == 10
    result = classify_and_match(a, view('89470.66', 10.4))
    assert result.verdict == V.CONFLICT and not result.delta
