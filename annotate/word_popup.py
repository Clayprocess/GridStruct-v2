"""截图原文停留查词，不改变编辑器的光标或选区。"""

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QRegularExpression, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from dictionary import HOVER_PATTERN, lookup
from styles import tokens as T
from ui import AppButton
from ui.motion import animation


_WORD = QRegularExpression(HOVER_PATTERN)


class WordPopup(QWidget):
    def __init__(self, editor):
        super().__init__(editor, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.setObjectName("OCRWordPopup")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.editor = editor
        self.view = editor.viewport()
        self._composing = False
        self.view.setMouseTracking(True)
        self._wait = QTimer(self, singleShot=True, interval=350, timerType=Qt.PreciseTimer)
        self._wait.timeout.connect(self._lookup)
        self._leave = QTimer(self, singleShot=True, interval=180)
        self._fade = animation(self, b"windowOpacity", T.MOTION_FAST)
        self._fade.setStartValue(1.)
        self._fade.setEndValue(0.)
        self._fade.finished.connect(self.hide)
        self._leave.timeout.connect(self._fade.start)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("OCRDefinition")
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(T.SPACE_3, T.SPACE_2, T.SPACE_3, T.SPACE_3)
        layout.setSpacing(T.SPACE_2)
        header = QHBoxLayout()
        self.word = QLabel()
        self.word.setObjectName("OCRHeading")
        self.phonetic = QLabel()
        header.addWidget(self.word)
        header.addWidget(self.phonetic, 1)
        copy = AppButton("复制释义", kind="icon", icon="copy")
        copy.setFocusPolicy(Qt.NoFocus)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.meaning.text()))
        header.addWidget(copy)
        layout.addLayout(header)
        self.meaning = QLabel()
        self.meaning.setObjectName("OCRMeaning")
        self._copy_value = None
        self.meaning.installEventFilter(self)
        self._copied = QTimer(self, singleShot=True, interval=1100)
        self._copied.timeout.connect(self.phonetic.clear)
        self.forms = QLabel()
        for label in (self.meaning, self.forms):
            label.setWordWrap(True)
            layout.addWidget(label)

        self.view.installEventFilter(self)
        editor.installEventFilter(self)
        editor.window().installEventFilter(self)
        editor.verticalScrollBar().valueChanged.connect(self.dismiss)
        editor.document().contentsChange.connect(self.dismiss)

    def dismiss(self):
        visible = self.isVisible()
        self._wait.stop()
        self._leave.stop()
        self._fade.stop()
        self.hide()
        return visible

    def enterEvent(self, event):
        self._wait.stop()
        self._keep()

    def _keep(self):
        self._leave.stop()
        self._fade.stop()
        self.setWindowOpacity(1.)

    def leaveEvent(self, event):
        self._schedule_hide()

    def _schedule_hide(self):
        if self.isVisible() and not self._leave.isActive() and self._fade.state() == QAbstractAnimation.Stopped:
            self._leave.start()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.meaning:
            if self._copy_value and kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                QApplication.clipboard().setText(self._copy_value)
                self.phonetic.setText("已复制")
                self._copied.start()
            return False
        if kind == QEvent.InputMethod:
            self._composing = bool(event.preeditString())
        elif kind == QEvent.FocusOut:
            self._composing = False
        if kind in (QEvent.Hide, QEvent.Move, QEvent.Resize, QEvent.Wheel, QEvent.MouseButtonPress,
                    QEvent.KeyPress, QEvent.InputMethod, QEvent.ContextMenu):
            self.dismiss()
        elif obj is self.view and kind == QEvent.Leave:
            self._wait.stop()
            self._schedule_hide()
        elif obj is self.view and kind == QEvent.MouseMove:
            if self._composing or event.buttons() or QApplication.activePopupWidget():
                self.dismiss()
                return False
            self._point = event.position().toPoint()
            if self.isVisible():
                if self._start <= self._hit() < self._end:
                    self._keep()
                    self._wait.stop()
                    return False
                self._schedule_hide()
            self._wait.start()
        return False

    def _hit(self):
        # cursorForPosition 会把整行尾部空白也归到最后一个字。
        offset = QPoint(self.editor.horizontalScrollBar().value(), self.editor.verticalScrollBar().value())
        return self.editor.document().documentLayout().hitTest(QPointF(self._point + offset), Qt.ExactHit)

    def _lookup(self):
        if QApplication.mouseButtons() or QApplication.activePopupWidget():
            return
        pos = self._hit()
        if pos < 0:
            return
        block = self.editor.document().findBlock(pos)
        # Qt 位置按 UTF-16 计，正则匹配也用 Qt 的偏移量。
        matches = _WORD.globalMatch(block.text())
        while matches.hasNext():
            match = matches.next()
            start = block.position() + match.capturedStart()
            end = block.position() + match.capturedEnd()
            if start <= pos < end:
                entry = lookup(match.captured())
                if entry:
                    self._start, self._end = start, end
                    self._present(entry)
                return

    def _present(self, entry):
        self._copied.stop()
        self._copy_value = entry.get("copyValue")
        self.meaning.setCursor(Qt.PointingHandCursor if self._copy_value else Qt.ArrowCursor)
        self.word.setText(entry["word"])
        self.phonetic.setText(f"/{entry['phonetic']}/" if entry["phonetic"] else "")
        self.meaning.setText(entry["result"])
        self.forms.setText("  ·  ".join(entry["forms"]))
        self.forms.setVisible(bool(entry["forms"]))
        area = self.editor.screen().availableGeometry()
        self.setFixedWidth(min(T.OCR_WORD_WIDTH, area.width()))
        self.resize(self.width(), self.heightForWidth(self.width()))
        line = self.editor.cursorRect(self.editor.cursorForPosition(self._point))
        point = self.view.mapToGlobal(line.bottomLeft())
        x = min(point.x() - T.SPACE_3, area.right() + 1 - self.width())
        y = point.y() + T.SPACE_1
        if y + self.height() > area.bottom() + 1:
            y = point.y() - line.height() - T.SPACE_1 - self.height()
        self.move(max(area.left(), x), max(area.top(), y))
        self._keep()
        self.show()
