"""用可控时钟检查真实 Qt 定时器回调，避免用机器负载推断动画时长。"""

import pytest

from ui import stream_motion


@pytest.fixture
def stream(qapp, monkeypatch):
    now = 0.
    monkeypatch.setattr(stream_motion, "monotonic", lambda: now)
    monkeypatch.setattr(stream_motion.motion, "motion_enabled", lambda: True)
    flow = stream_motion.StreamMotion(None)
    frames, edges = [], []
    flow.text.connect(frames.append)
    flow.edge.connect(edges.append)

    def advance(ms=16):
        nonlocal now
        now += ms / 1000
        if flow._timer.isActive():
            flow._timer.timeout.emit()

    flow.start()
    return flow, advance, frames, edges


def test_irregular_chunks_keep_exact_prefix_and_punctuation(stream):
    flow, advance, frames, edges = stream
    chunks = ["中，文！", "abc.", "𠀀A\r\n", "后续内容" * 45, "。末段"]
    for chunk, delay in zip(chunks, [16, 21, 12, 33, 17]):
        flow.feed(chunk)
        advance(delay)
    for _ in range(14):
        advance()
    assert frames[0] == "中，"
    assert frames[-1] == "".join(chunks)
    assert len(frames) > len(chunks)
    assert all(a != b and b.startswith(a) for a, b in zip(frames, frames[1:]))
    assert any(len(edge) == 5 and edge[0] > edge[-1] == 0 for edge in edges)
    assert not edges[-1] and not flow._timer.isActive()


@pytest.mark.parametrize("wait", [False, True])
def test_finish_within_200ms(stream, wait):
    flow, advance, frames, edges = stream
    states = []
    flow.waiting.connect(lambda phase, alpha: states.append(alpha))
    assert flow._timer.interval() == 300
    if wait:
        advance(300)
        assert states == [1]
    text = "分段译文。" * 300
    done = []
    flow.feed(text)
    flow.finish(text, lambda: done.append(frames[-1]))
    for _ in range(12):
        advance()
    assert 2 < len(frames) <= 12 and done == [text]
    assert not edges[-1] and not flow._timer.isActive()
    if wait:
        assert 0 < states[1] < 1 and states[-1] == 0
    else:
        assert not any(states)


def test_cancel_during_drain_and_retry(stream):
    flow, advance, frames, edges = stream
    old = "旧译文" * 100
    done = []
    flow.feed(old)
    flow.finish(old, lambda: done.append(old))
    advance()
    assert frames[-1] != old
    flow.reset(keep=True)
    assert frames[-1] == old and not edges[-1] and not flow._timer.isActive()
    flow.start()
    frames.clear()
    flow.feed("新")
    flow.feed("译文")
    flow.finish("新译文", lambda: done.append("新"))
    for _ in range(15):
        advance()
    assert done == ["新"] and frames[-1] == "新译文"
    assert all("旧" not in frame for frame in frames)


def test_reduced_motion_and_same_length_correction(stream, monkeypatch):
    flow, advance, frames, edges = stream
    monkeypatch.setattr(stream_motion.motion, "motion_enabled", lambda: False)
    flow.start()
    advance(300)
    assert not flow._timer.isActive()
    flow.feed("金额")
    flow.feed("123")
    done = []
    flow.finish("金额321", lambda: done.append(True))
    assert frames == ["金额", "金额123", "金额321"] and done == [True]
    assert not any(edges) and not flow._timer.isActive()
