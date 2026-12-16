"""译文只按节拍提交纯文本。柔边是排版层的临时前景色，不进入剪贴板。"""

from time import monotonic
from unicodedata import category

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QSyntaxHighlighter

from . import motion


class StreamEdge(QSyntaxHighlighter):
    def __init__(self, document, color):
        self._color = color
        self._alpha = []
        super().__init__(document)

    def show_edge(self, alpha):
        if not alpha and not self._alpha:
            return
        self._alpha = alpha
        self.rehighlightBlock(self.document().lastBlock())

    def highlightBlock(self, text):
        if not self._alpha or self.currentBlock() != self.document().lastBlock():
            return
        color = QColor(self._color())
        end = self.currentBlock().length() - 1
        for char, opacity in zip(reversed(text), reversed(self._alpha)):
            # QTextLayout 的下标按 UTF-16 单元计，不能拆开扩展汉字。
            size = 2 if ord(char) > 0xffff else 1
            end -= size
            color.setAlphaF(opacity)
            self.setFormat(end, size, color)


class StreamMotion(QObject):
    text = Signal(str)
    edge = Signal(list)
    waiting = Signal(float, float)

    def __init__(self, parent):
        super().__init__(parent)
        self._timer = QTimer(self, timerType=Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self.reset()

    def reset(self, *, keep=False):
        # 主动停止或断流时一次补全已收到的部分，此后不再持有旧译文和收尾回调。
        if keep and self._received != self._shown:
            self.text.emit(self._received)
        self._timer.stop()
        self._done = None
        self._received = ""
        self._shown = ""
        self._births = []
        self._rate = 110.0
        self._credit = 0.0
        self._sweep = False
        self.waiting.emit(0, 0)
        self.edge.emit([])

    def start(self, *, wait=True):
        self.reset()
        self._animate = motion.motion_enabled()
        self._start = monotonic()
        if wait:
            self._timer.start(300)

    def feed(self, chunk):
        if not chunk:
            return
        now = monotonic()
        if not self._received or not self._timer.isActive():
            self._last = now
            self._credit = 0.0
            self._timer.start(16)
        if not self._received:
            self._first = now
        self._received += chunk
        self._deadline = now + .16
        if not self._animate:
            self._timer.stop()
            self.waiting.emit(0, 0)
            self._shown = self._received
            self.text.emit(self._shown)

    def finish(self, result, done):
        # 服务可能清理段首尾空白，保留已经展示的公共前缀和选区。
        if not result.startswith(self._shown):
            self.reset()
            self.text.emit(result)
            done()
            return
        if result != self._received:
            self._received = self._shown
            self.feed(result[len(self._shown):])
        if self._shown == result and not self._births:
            self.reset()
            done()
        else:
            self._done = done
            self._deadline = min(self._deadline, monotonic() + .12)

    def _tick(self):
        now = monotonic()
        phase = ((now - self._start - .3) % 1.3) / 1.3
        if not self._received:
            self.waiting.emit(phase, 1)
            if self._animate and not self._sweep:
                self._sweep = True
                self._timer.setInterval(16)
            elif not self._animate:
                self._timer.stop()
            return
        if self._sweep:
            opacity = max(0.0, 1 - (now - self._first) / .064)
            self.waiting.emit(phase, opacity)
            if opacity:
                self._last = now
                return
            self._sweep = False
        self._advance(now)
        if self._shown == self._received and not self._births:
            self._timer.stop()
            if self._done:
                done = self._done
                self.reset()
                done()

    def _advance(self, now):
        dt = now - self._last
        start = len(self._shown)
        backlog = len(self._received) - start
        if backlog:
            target = max(0.4 * 110, backlog / .18)
            self._rate += (target - self._rate) * min(1.0, dt * 6)
            # 按余下帧数分摊突发长段，避免最后一帧一次跳完。
            remaining = self._deadline - self._last
            self._credit += max(self._rate, backlog / max(dt, remaining)) * dt
            count = backlog if now >= self._deadline else min(backlog, int(self._credit))
            self._credit %= 1
            if count:
                end = start + count
                while end < len(self._received) and category(self._received[end]) in {"Po", "Pe", "Pf", "Mn", "Mc"}:
                    end += 1
                self._births = (self._births + [now] * min(5, end - start))[-5:]
                self._shown = self._received[:end]
                self.text.emit(self._shown)
        self._last = now
        self._births = [t for t in self._births if now - t < .045]
        size = len(self._births)
        self.edge.emit([min(1.0, (now - t) / .045 + (size - i - 1) / 5)
                        for i, t in enumerate(self._births)])
