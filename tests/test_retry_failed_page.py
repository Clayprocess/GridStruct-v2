"""Issue #205 回归：点击失败页码直达原图页 + 无损仅重试此页。"""

from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QLabel

from table import TableDialog
from table.analysis import TableResult
from table.export_plan import ExportPlan
from table.grid import STRUCTURE, Candidate, Suggestion
from table.model import CORRECTED, GridSpec, Rect, Token
from table.pages import ImagePage
from ui import MessageDialog


def _apply(dialog, page, rows, *, page_height=1000):
    rect = QRect(40, 200, 400, 40 * len(rows))
    cols = len(rows[0])
    col_w = rect.width() // cols
    grid = GridSpec(
        tuple(range(0, 40 * len(rows) + 1, 40)),
        tuple(c * col_w for c in range(cols)) + (rect.width(),),
    )
    tokens = tuple(
        Token(value, 1.0, Rect(c * col_w + 5, r * 40 + 5, (c + 1) * col_w - 5, r * 40 + 25))
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    page_tokens = tuple(
        Token(value, 1.0, Rect(rect.x() + c * col_w + 5, rect.y() + r * 40 + 5,
                               rect.x() + (c + 1) * col_w - 5, rect.y() + r * 40 + 25))
        for r, row in enumerate(rows)
        for c, value in enumerate(row)
        if value
    )
    suggestion = Suggestion(Candidate(grid, STRUCTURE, 1), (), "")
    dialog.apply_analysis(page_tokens, [TableResult(rect, tokens, suggestion)], page=page, page_height=page_height)


def _eight_page_dialog(mode="table"):
    image = QImage(500, 1000, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image.copy(), label=f"第 {i + 1} 页") for i in range(8)],
                         initial_mode=mode)
    for page in range(8):
        dialog._states[page].queued = True
        if page == 6:
            dialog.show_error("模型超时", page=6)
        else:
            _apply(dialog, page, (("项目", "金额"), (f"行{page + 1}", str((page + 1) * 100))))
    return dialog


def test_failed_page_link_jumps_to_page_and_shows_retry(qapp):
    dialog = _eight_page_dialog()
    try:
        # 正常页不常驻重试按钮，但有可点击的失败页码入口。
        dialog.show_page(5)
        assert not dialog._retry_page.isVisibleTo(dialog)
        assert not dialog._failed_pages.isHidden()
        assert '<a href="6">第 7 页</a>' in dialog._failed_pages.text()

        # 点击第 7 页链接 -> 直达第 7 页，显示失败原因与「重试此页」。
        dialog._failed_pages.linkActivated.emit("6")
        assert dialog._index == 6
        assert "模型超时" in dialog._status.text()
        assert not dialog._retry_page.isHidden() and dialog._retry_page.isEnabled()
    finally:
        dialog.close()


def test_export_dialog_failed_page_link_jumps_without_exporting(qapp):
    dialog = _eight_page_dialog()
    try:
        dialog.show_page(0)
        links_seen = []

        def click_page_7(_parent, _title, _text, *, confirm_text, cancel_text="取消", destructive=False,
                         links=(), on_link=None):
            links_seen.extend(links)
            # 模拟用户点击导出确认框里的「第 7 页」。
            assert links == (("第 7 页", 6),)
            on_link(6)
            return False

        with patch("table.dialog.ask_confirmation", side_effect=click_page_7), \
                patch("table.dialog.QFileDialog.getSaveFileName") as save:
            dialog._export_file()
            save.assert_not_called()
        assert links_seen == [("第 7 页", 6)]
        assert dialog._index == 6
        assert "模型超时" in dialog._status.text()
    finally:
        dialog.close()


def test_message_dialog_renders_clickable_failed_page_link(qapp):
    jumped = []
    dialog = MessageDialog(None, "部分页面识别失败", "第 7 页识别失败，导出结果将不包含这些页面。",
                           confirm_text="仍导出 7/8 页", cancel_text="取消",
                           links=(("第 7 页", 6),), on_link=jumped.append)
    try:
        link_label = dialog.findChild(QLabel, "FailedPagesLink")
        assert link_label is not None
        assert '<a href="0">第 7 页</a>' in link_label.text()
        link_label.linkActivated.emit("0")
        assert dialog.result() == MessageDialog.Rejected
        assert jumped == [6]
    finally:
        dialog.close()


def test_retry_single_page_success_is_lossless_and_updates_scope(qapp):
    dialog = _eight_page_dialog()
    try:
        # 第 6 页（index 5）与第 8 页（index 7）的人工改字与导出类型覆盖必须完全保留。
        review6 = dialog._states[5].table.review
        review6.edit(1, 0, "第6页手改")
        review6.set_export_type([(1, 1)], "text")
        review6.confirm(1, 0)

        review8 = dialog._states[7].table.review
        review8.edit(1, 0, "第8页手改")
        review8.set_export_type([(1, 1)], "text")
        review8.confirm(1, 0)
        doc6_before = review6.document
        doc8_before = review8.document

        dialog.show_page(6)
        requests = []
        dialog.analysisRequested.connect(lambda: requests.append(dialog.take_next_page()))

        with patch("table.dialog.QFileDialog.getSaveFileName") as save:
            dialog._retry_page.click()
            assert requests == [6]
            # 正在重试时其他页 queued 状态未动，第 7 页处于 waiting，不自动导出。
            assert all(dialog._states[i].queued for i in range(8))
            assert ExportPlan.evaluate(dialog._states).waiting == (6,)
            save.assert_not_called()

            # 第 7 页重试成功。
            _apply(dialog, 6, (("项目", "金额"), ("行7", "700")))
            save.assert_not_called()

        plan = ExportPlan.evaluate(dialog._states)
        assert plan.failed == () and plan.completed == tuple(range(8))
        assert dialog._failed_pages.isHidden()
        assert dialog._retry_page.isHidden()

        # 第 6、8 页的 TableReview 对象、人工改字、导出类型和确认状态零受损。
        assert dialog._states[5].table.review is review6
        assert review6.document is doc6_before
        assert review6.document.cell(1, 0).text == "第6页手改"
        assert review6.document.cell(1, 0).status == CORRECTED
        assert review6.document.cell(1, 1).export_type == "text"

        assert dialog._states[7].table.review is review8
        assert review8.document is doc8_before
        assert review8.document.cell(1, 0).text == "第8页手改"
        assert review8.document.cell(1, 0).status == CORRECTED
        assert review8.document.cell(1, 1).export_type == "text"

        # 重试成功后按 #204 规则安全接续（第 7 页接第 6 页，第 8 页接第 7 页），且第 8 页改字未丢。
        assert dialog._states[6].table.joined and dialog._states[6].table.auto_joined
        assert dialog._states[7].table.joined and dialog._states[7].table.auto_joined
        (_, combined, members), = dialog._sheets()
        assert len(members) == 8
        assert combined.rows[-1][0] == "第8页手改"
    finally:
        dialog.close()


def test_retry_preserves_manual_off_on_next_page(qapp):
    dialog = _eight_page_dialog()
    try:
        dialog.show_page(7)
        dialog._states[7].table.join_mode = "manual_off"
        dialog._states[7].table.joined = False

        dialog.show_page(6)
        dialog._retry_page.click()
        _apply(dialog, 6, (("项目", "金额"), ("行7", "700")))

        assert dialog._states[7].table.join_mode == "manual_off"
        assert not dialog._states[7].table.joined
    finally:
        dialog.close()


def test_retry_failure_keeps_latest_reason_and_failed_list(qapp):
    dialog = _eight_page_dialog()
    try:
        dialog.show_page(6)
        review6 = dialog._states[5].table.review
        review6.edit(1, 0, "保持第6页")

        dialog._retry_page.click()
        dialog.show_error("磁盘读取失败", page=6)

        plan = ExportPlan.evaluate(dialog._states)
        assert plan.failed == (6,)
        assert not dialog._failed_pages.isHidden()
        assert '<a href="6">第 7 页</a>' in dialog._failed_pages.text()
        assert not dialog._retry_page.isHidden()
        assert "磁盘读取失败" in dialog._status.text()
        assert review6.document.cell(1, 0).text == "保持第6页"
    finally:
        dialog.close()


def test_text_mode_failed_page_retry(qapp):
    dialog = _eight_page_dialog(mode="text")
    try:
        dialog.show_page(6)
        assert "模型超时" in dialog._wait_label.text()
        assert not dialog._retry_page.isHidden()

        requests = []
        dialog.analysisRequested.connect(lambda: requests.append(dialog.take_next_page()))
        dialog._retry_page.click()
        assert requests == [6]
        assert dialog._retry_page.isHidden()

        _apply(dialog, 6, (("项目", "金额"), ("行7", "700")))
        assert ExportPlan.evaluate(dialog._states).failed == ()
        assert dialog._failed_pages.isHidden()
        assert dialog._retry_page.isHidden()
    finally:
        dialog.close()


def test_many_failed_pages_compacts_inline_links(qapp):
    image = QImage(200, 200, QImage.Format_RGB32)
    image.fill(0)
    dialog = TableDialog([ImagePage(image.copy()) for _ in range(8)], initial_mode="table")
    try:
        for i in range(7):
            dialog.show_error("失败", page=i)
        assert not dialog._failed_pages.isHidden()
        assert 'href="more"' in dialog._failed_pages.text()
        assert "等 7 页" in dialog._failed_pages.text()
    finally:
        dialog.close()
