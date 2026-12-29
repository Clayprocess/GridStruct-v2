"""补尾只看同一次抓取覆盖旧框的部分，全部尺寸均为物理像素。"""

from itertools import product
import os
from time import perf_counter_ns

import cv2
import numpy as np
import pytest

from capture.longshot_seam import verify_tail_seam


@pytest.fixture(scope='module', autouse=True)
def single_thread():
    previous = cv2.getNumThreads()
    cv2.setNumThreads(1)
    yield
    cv2.setNumThreads(previous)


@pytest.fixture(scope='module', params=[(720, 320), (2160, 3840)])
def page(request):
    h, w = request.param
    data = np.random.default_rng(188).integers(0, 256, (h+20, w, 4), np.uint8)
    data[:, :, 3] = 255
    return data


def test_visible_local_scroll(page):
    a = page[10:-10]
    h, w = a.shape[:2]
    b = a.copy()
    refused = 0
    for rows, x, d in product((24, 48, 64, 96), (0, w//2, w-1), (2, 3, 4, 5, 6, -4)):
        area = np.s_[h-rows:h, x:x+80]
        b[area] = page[10+d:10+d+h][area]
        assert not np.array_equal(a[area], b[area])
        result = verify_tail_seam(a, b)
        assert not result.accepted, (rows, x, d, result)
        refused += 1
        b[area] = a[area]
    print(f'{w}×{h} local scroll rejected {refused}/72')
    assert refused == 72


@pytest.mark.parametrize('footer', [1, 48, 64, 96])
def test_both_physical_seams_and_canvas(page, footer):
    a = page[:320, :257]
    b = a.copy()
    j = len(a)-footer
    bands = {end: a[end-64:end].copy() for end in (j, len(a))}
    assert verify_tail_seam(a, b, footer=footer, canvas_bands=bands).accepted
    for y in (j-64, j-1, len(a)-64, len(a)-1):
        for channel in range(3):
            b[y, -1, channel] ^= 1
            assert not verify_tail_seam(a, b, footer=footer, dpr=1.5).accepted
            b[y, -1, channel] ^= 1
    b[j-24:j, 63:65] = a[j-22:j+2, 63:65] if footer >= 2 else a[j-26:j-2, 63:65]
    assert not verify_tail_seam(a, b, footer=footer).accepted
    bands[j][0, 0, 0] ^= 1
    assert not verify_tail_seam(a, a, footer=footer, canvas_bands=bands).accepted
    del bands[j]
    assert not verify_tail_seam(a, a, footer=footer, canvas_bands=bands).accepted


@pytest.mark.parametrize('h', [32, 64, 65])
def test_physical_guard_boundary(page, h):
    a = page[:h, :320]
    b = a.copy()
    b[0, 0, 0] ^= 1
    assert verify_tail_seam(a, b, dpr=2).accepted == (h > 64)


@pytest.mark.parametrize('d', [2, 4, 200, -4])
def test_global_motion_even_with_blank_edges(page, d):
    a = page[10:-10].copy()
    assert not verify_tail_seam(a, np.roll(a, -d, axis=0)).accepted
    sparse = np.full_like(a, 255)
    sparse[310:326, 40:100] = a[310:326, 40:100]
    assert not verify_tail_seam(sparse, np.roll(sparse, -d, axis=0)).accepted


def test_far_motion_and_change_limits(page):
    a = page[:720, :320]
    b = a.copy()
    for d in (-4, 2, 6):
        b[118:148, 63:70] = a[118+d:148+d, 63:70]
        assert not verify_tail_seam(a, b).accepted
    for area in (np.s_[:145, 0], np.s_[:16, :300]):
        b = a.copy()
        b[area] ^= 1
        assert not verify_tail_seam(a, b).accepted
    b = a.copy()
    b[:, :, 3] = 0
    assert verify_tail_seam(a, b).accepted


@pytest.mark.parametrize('kind', ['same', 'caret', 'hover', 'edge'])
def test_seam_budget(page, kind):
    a = page[10:-10]
    b = a.copy()
    if kind == 'caret':
        b[130:160, 85:88, :3] = 0
    elif kind == 'hover':
        b[120:136, 60:120, :3] = 128
    elif kind == 'edge':
        b[-2:, -2:, :3] = 0
    result = verify_tail_seam(a, b)
    assert result.accepted == (kind != 'edge')
    if len(a) == 2160:
        samples, scans = [], []
        for _ in range(100):
            start = perf_counter_ns()
            cv2.norm(a, b, cv2.NORM_INF)
            scans.append(perf_counter_ns()-start)
            start = perf_counter_ns()
            result = verify_tail_seam(a, b)
            samples.append(perf_counter_ns()-start)
            assert result.accepted == (kind != 'edge')
        p95 = np.percentile(samples, 95)/1e6
        # 与同机一次全框扫描比较；参考机仍按原有 2 ms 预算验收。
        scan = np.percentile(scans, 95)/1e6
        print(f'4K seam {kind} n=100 p95={p95:.3f} ms scan={scan:.3f} ms')
        assert p95 <= max(1.8*scan, scan+1)
        if os.getenv('GRIDSTRUCT_STRICT_4K_MS'):
            assert p95 < 2


@pytest.mark.parametrize('d', [2, 4, -4, 200])
def test_motion_of_a_solid_mark_on_blank_page(d):
    a = np.full((720, 320, 4), 255, np.uint8)
    a[300:314, 30:54, :3] = 0
    assert not verify_tail_seam(a, np.roll(a, -d, axis=0)).accepted


def test_small_motion_beside_a_hover(page):
    a = page[:720, :320]
    b = a.copy()
    b[120:136, :60, :3] = 0
    b[120:136, -1, :3] = 0
    b[120:136, 70:75] = a[124:140, 70:75]
    assert not verify_tail_seam(a, b).accepted


@pytest.mark.parametrize('delta', [4, -4, 1, 8])
def test_far_amount_scroll_under_stationary_gradient(delta):
    gray = np.full((720, 320), 220, np.uint8)
    cv2.putText(gray, '89470.66', (38, 320), cv2.FONT_HERSHEY_SIMPLEX, .6, 32, 1, cv2.LINE_AA)
    a, b = (cv2.cvtColor(np.roll(gray, -d, axis=0), cv2.COLOR_GRAY2BGRA) for d in (0, delta))
    for image in (a, b):
        image[:, :, 0] += (np.arange(720) % 32).astype(np.uint8)[:, None]
    bands = {end: a[end-64:end].copy() for end in (624, 720)}
    verdict = verify_tail_seam(a, b, footer=96, canvas_bands=bands)
    if delta == 4:
        assert (verdict.changed_pixels, verdict.changed_rows) == (850, 18)
    assert not verdict.accepted and verdict.reason == 'motion'
