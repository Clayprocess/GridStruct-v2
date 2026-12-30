"""原图上的透明文字层：滑选、双击复制识别出的文字；四点几何映射至截图逻辑坐标。"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QFont, QPolygonF, QTextCursor, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsObject, QGraphicsTextItem, QMenu
from styles import tokens as T
from ui import show_toast, menu_icon
from .model import OCRDocument


class _SelectableTextItem(QGraphicsTextItem):
    selectionChanged = Signal(object, str)

    def __init__(self, result, layer, dpr):
        super().__init__(result.text, layer)
        self._ids = (result.item_id,)
        self._layer = layer
        self._hovered = False
        self._focused = False
        self.setAcceptHoverEvents(True)
        self.document().setDocumentMargin(0)
        font = QFont()
        font.setPixelSize(max(1, result.box.height()))
        self.setFont(font)
        self.setDefaultTextColor(QColor(Qt.transparent))
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        # Qt 给只读可选文本也开启输入法，中文候选框会截走贴图的 T、L 等快捷键。
        self.setFlag(QGraphicsTextItem.ItemAcceptsInputMethod, False)
        bounds = self.boundingRect()
        source = QPolygonF([bounds.topLeft(), bounds.topRight(), bounds.bottomRight(), bounds.bottomLeft()])
        if result.polygon:
            target = QPolygonF([QPointF(x / dpr, y / dpr) for x, y in result.polygon])
        else:
            box = result.box
            target = QPolygonF([QPointF(box.left(), box.top()), QPointF(box.left() + box.width(), box.top()),
                                QPointF(box.left() + box.width(), box.top() + box.height()),
                                QPointF(box.left(), box.top() + box.height())])
        # 三参数重载明确返回成功标志，避免不同绑定把元组或 None 交给 setTransform。
        transform = QTransform()
        if not QTransform.quadToQuad(source, target, transform):
            delta = target[0] - source[0]
            transform = QTransform.fromTranslate(delta.x(), delta.y())
        self.setTransform(transform)
        self.selectionChanged.connect(layer.selectionChanged)

    def hoverEnterEvent(self, event):
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def paint(self, painter, option, widget=None):
        # 视图定位和选字反馈不写入 scene.render 的图片导出。
        if widget is None:
            return
        # 不调用 QGraphicsTextItem.paint：Qt 会用不透明的 HighlightedText 重画选中的识别文字，
        # 盖住原图字形；这里只画半透明的选区和悬停底色，原图像素始终可见。
        painter.save()
        painter.setPen(Qt.NoPen)
        if self._hovered or self._focused:
            painter.setBrush(QColor(*T.OCR_HOVER))
            painter.drawRect(self.boundingRect())
        cursor = self.textCursor()
        if cursor.hasSelection():
            painter.setBrush(QColor(*T.OCR_SELECTION))
            for rect in self._selection_rects(cursor.selectionStart(), cursor.selectionEnd()):
                painter.drawRect(rect)
        painter.restore()

    def _selection_rects(self, start, end):
        layout = self.document().documentLayout()
        block = self.document().begin()
        while block.isValid():
            origin = layout.blockBoundingRect(block).topLeft()
            lines = block.layout()
            for index in range(lines.lineCount()):
                line = lines.lineAt(index)
                first = max(start, block.position() + line.textStart()) - block.position()
                last = min(end, block.position() + line.textStart() + line.textLength()) - block.position()
                if first < last:
                    left, right = line.cursorToX(first)[0], line.cursorToX(last)[0]
                    yield QRectF(origin.x() + left, origin.y() + line.y(), right - left, line.height())
            block = block.next()

    def _emit_selection(self):
        self.selectionChanged.emit(self, self.textCursor().selectedText().replace("\u2029", "\n"))

    def mousePressEvent(self, event):
        self._layer.document.focus(self._ids)
        super().mousePressEvent(event)
        self._emit_selection()

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self._emit_selection()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._emit_selection()

    def mouseDoubleClickEvent(self, event):
        # 双击复制这一处识别出的整行文字（实测决定），选区同时铺满整行作为反馈。
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        cursor = self.textCursor()
        cursor.select(QTextCursor.Document)
        self.setTextCursor(cursor)
        text = self.toPlainText()
        QApplication.clipboard().setText(text)
        show_toast(f"已复制：{text if len(text) <= 24 else text[:24] + '…'}", anchor=self._layer.toast_anchor)
        event.accept()
        self._emit_selection()

    def keyPressEvent(self, event):
        super().keyPressEvent(event)
        self._emit_selection()

    def contextMenuEvent(self, event):
        if self._layer.on_show_results is None:
            super().contextMenuEvent(event)
        else:
            self._layer.document.focus(self._ids)
            menu = QMenu(event.widget())
            selected = self.textCursor().selectedText().replace("\u2029", "\n")
            copy = menu.addAction(menu_icon("copy"), "复制选中文字\tCtrl+C", lambda: QApplication.clipboard().setText(selected))
            copy.setEnabled(bool(selected))
            menu.addAction(menu_icon("mode-text"), "复制这一行", lambda: QApplication.clipboard().setText(self.toPlainText()))
            menu.addAction(menu_icon("open-wb"),
                           "打开识别工作台", self._layer.on_show_results)
            menu.exec(event.screenPos())
            menu.deleteLater()
            event.accept()
        self._emit_selection()


class _TextLayer(QGraphicsObject):
    selectionChanged = Signal(object, str)

    def __init__(self, document, mode, on_show_results, dpr, toast_anchor):
        super().__init__()
        self.document = document
        self.mode = mode
        self.on_show_results = on_show_results
        self.toast_anchor = toast_anchor
        self.setZValue(1000)
        # 识别结果的文字不会再变（改字只进全文），文字层建一次就够。
        # 自定义图元要留 Python 引用，否则包装对象被回收，重写的 paint 和事件随之失效。
        self._items = [_SelectableTextItem(result, self, dpr) for result in document.results
                       if result.text and not result.box.isEmpty()]
        self.document.focused.connect(self._focus)
        self._focus(document.focused_ids)

    def boundingRect(self):
        return self.childrenBoundingRect()

    def paint(self, painter, option, widget=None):
        pass

    @Slot(object)
    def _focus(self, ids):
        selected = set(ids)
        for item in self.childItems():
            item._focused = bool(selected.intersection(item._ids))
            item.update()


def add_text_layer(scene, results, mode="light", on_show_results=None, *, dpr=None, toast_anchor=None):
    """文件页只缓存文字证据，四点框按当前显示的原图 DPR 换算。"""
    document = results if isinstance(results, OCRDocument) else OCRDocument(results)
    if dpr is None:
        dpr = document.image.devicePixelRatio()
    layer = _TextLayer(document, mode, on_show_results, dpr, toast_anchor)
    scene.addItem(layer)
    return layer
