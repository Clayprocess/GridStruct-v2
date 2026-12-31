"""从冻结的文档树写可编辑的 Word 文档。"""

from itertools import accumulate, pairwise
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .layout import ColumnGroup, TextBlock

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/"
_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml."
ET.register_namespace("w", _W[1:-1])

# A4，四边各 2 厘米。节、栏与表格统一用 1/20 磅。
_MARGIN = 1134
_WIDTH = 11906 - 2 * _MARGIN
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_TEXT_SPLIT = re.compile(r"(\r\n|[\r\n\t])")
_SPECIAL_TEXT = re.compile(r"[\r\n\t\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_TOO_MANY_CELLS = "Word 表格每行最多支持 63 个单元格，请合并单元格或拆分表格后再导出。"

_DOC_HEADER = (
    "<?xml version='1.0' encoding='utf-8'?>\n"
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
)
_DOC_FOOTER = "</w:body></w:document>"
_DOC_PREFIX = _DOC_HEADER.encode("utf-8")
_DOC_SUFFIX = ("</w:sectPr>" + _DOC_FOOTER).encode("utf-8")
_BORDERS_SINGLE = (
    "<w:tblBorders>"
    '<w:top w:val="single"/><w:left w:val="single"/><w:bottom w:val="single"/>'
    '<w:right w:val="single"/><w:insideH w:val="single"/><w:insideV w:val="single"/>'
    "</w:tblBorders>"
)
_BORDERS_NIL = (
    "<w:tblBorders>"
    '<w:top w:val="nil"/><w:left w:val="nil"/><w:bottom w:val="nil"/>'
    '<w:right w:val="nil"/><w:insideH w:val="nil"/><w:insideV w:val="nil"/>'
    "</w:tblBorders>"
)


def _w(parent, tag, **attrs):
    return ET.SubElement(parent, _W + tag, {_W + k: str(v) for k, v in attrs.items()})


def _styles():
    root = ET.Element(_W + "styles")
    normal = _w(root, "style", type="paragraph", default=1, styleId="Normal")
    _w(normal, "name", val="Normal")
    _w(_w(normal, "rPr"), "sz", val=22)
    title = _w(root, "style", type="paragraph", styleId="Heading1")
    _w(title, "name", val="heading 1")
    _w(title, "basedOn", val="Normal")
    _w(title, "next", val="Normal")
    _w(title, "qFormat")
    _w(_w(title, "pPr"), "outlineLvl", val=0)
    run = _w(title, "rPr")
    _w(run, "b")
    _w(run, "sz", val=32)
    return root


def _relationship(kind, target):
    root = ET.Element("Relationships", xmlns=_PACKAGE + "relationships")
    ET.SubElement(root, "Relationship", Id="rId1", Type=_REL + kind, Target=target)
    return root


def _build_static_parts():
    types = ET.Element("Types", xmlns=_PACKAGE + "content-types")
    ET.SubElement(types, "Default", Extension="rels",
                  ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(types, "Override", PartName="/word/document.xml", ContentType=_MIME + "document.main+xml")
    ET.SubElement(types, "Override", PartName="/word/styles.xml", ContentType=_MIME + "styles+xml")
    roots = {
        "[Content_Types].xml": types,
        "_rels/.rels": _relationship("officeDocument", "word/document.xml"),
        "word/_rels/document.xml.rels": _relationship("styles", "styles.xml"),
        "word/styles.xml": _styles(),
    }
    return {name: ET.tostring(root, encoding="utf-8", xml_declaration=True) for name, root in roots.items()}


_STATIC_PARTS = _build_static_parts()


def _widths(weights, total):
    # 每格至少留一个单位，再按累计位置取整，避免最后一格伸出栏外。
    if total < len(weights):
        raise ValueError("表格列数过多，无法在当前栏宽内排版。")
    scale = (total - len(weights)) / sum(weights)
    edges = (round(x * scale) for x in accumulate(weights, initial=0))
    return [b - a + 1 for a, b in pairwise(edges)]


def _append_runs(out, text):
    if not text:
        return
    if not _SPECIAL_TEXT.search(text):
        out.append(f'<w:t xml:space="preserve">{escape(text)}</w:t>')
        return
    for part in _TEXT_SPLIT.split(_ILLEGAL.sub("", text)):
        if part == "\t":
            out.append("<w:tab/>")
        elif part in ("\n", "\r", "\r\n"):
            out.append("<w:br/>")
        elif part:
            out.append(f'<w:t xml:space="preserve">{escape(part)}</w:t>')


def _append_paragraph(out, text, role="body"):
    out.append('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r>' if role == "heading" else "<w:p><w:r>")
    _append_runs(out, text)
    out.append("</w:r></w:p>")


def _append_section(out, widths=(_WIDTH,), gap=0):
    equal = int(len(widths) == 1)
    out.append(
        f'<w:sectPr><w:type w:val="continuous"/><w:pgSz w:w="11906" w:h="16838"/>'
        f'<w:pgMar w:top="{_MARGIN}" w:right="{_MARGIN}" w:bottom="{_MARGIN}" w:left="{_MARGIN}" '
        f'w:header="0" w:footer="0" w:gutter="0"/>'
        f'<w:cols w:num="{len(widths)}" w:equalWidth="{equal}"'
    )
    if len(widths) > 1:
        out.append(">")
        last = len(widths) - 1
        for i, width in enumerate(widths):
            out.append(f'<w:col w:w="{width}" w:space="{0 if i == last else gap}"/>')
        out.append("</w:cols></w:sectPr>")
    else:
        out.append("/></w:sectPr>")


def _append_table_open(out, widths, *, borders, state):
    # Word 会把没有段落分隔的相邻表格合并，抬头布局表也一样。
    if state[0]:
        out.append("<w:p/>")
    out.append(
        f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/>'
        f'{_BORDERS_SINGLE if borders else _BORDERS_NIL}'
        f'<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>'
    )
    out.extend(f'<w:gridCol w:w="{w}"/>' for w in widths)
    out.append("</w:tblGrid>")


def _append_data_table(out, document, width, state):
    grid = document.grid
    widths = _widths([b - a for a, b in pairwise(grid.vertical_lines)], width)
    _append_table_open(out, widths, borders=True, state=state)
    append = out.append
    if not grid.merges:
        if len(widths) > 63:
            raise ValueError(_TOO_MANY_CELLS)
        prefixes = [f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/></w:tcPr><w:p><w:r>' for w in widths]
        for cells in document.cells:
            append("<w:tr>")
            for prefix, value in zip(prefixes, cells):
                append(prefix)
                text = value.text
                if text:
                    if not _SPECIAL_TEXT.search(text):
                        append(f'<w:t xml:space="preserve">{escape(text)}</w:t>')
                    else:
                        _append_runs(out, text)
                append("</w:r></w:p></w:tc>")
            append("</w:tr>")
    else:
        for r, cells in enumerate(document.cells):
            append("<w:tr>")
            row_cells = 0
            for c, value in enumerate(cells):
                merge = grid.merge_at(r, c)
                if merge and c != merge.left:
                    continue
                # 跨列合并只占一个实际单元格，就地按每行实际单元格数校验 63 列上限。
                row_cells += 1
                if row_cells > 63:
                    raise ValueError(_TOO_MANY_CELLS)
                right = merge.right if merge else c + 1
                span = right - c
                vertical = None
                # 纵向续格仍占相同列宽，保留空段落，不重复锚点文字。
                if merge and merge.bottom - merge.top > 1:
                    vertical = "restart" if r == merge.top else "continue"
                cell_w = widths[c] if span == 1 else sum(widths[c:right])
                append(f'<w:tc><w:tcPr><w:tcW w:w="{cell_w}" w:type="dxa"/>')
                if span > 1:
                    append(f'<w:gridSpan w:val="{span}"/>')
                if vertical:
                    append(f'<w:vMerge w:val="{vertical}"/>')
                append("</w:tcPr><w:p><w:r>")
                if vertical != "continue":
                    _append_runs(out, value.text)
                append("</w:r></w:p></w:tc>")
            append("</w:tr>")
    append("</w:tbl>")
    state[0] = True


def _append_block(out, block, width, state):
    if isinstance(block, TextBlock):
        _append_paragraph(out, block.text, block.role)
        state[0] = False
    else:
        _append_data_table(out, block.document, width, state)


def _append_columns(out, group, state):
    weights = [col.width for col in group.columns]
    if all(isinstance(b, TextBlock) and b.role in ("heading", "address", "aside")
           for col in group.columns for b in col.blocks):
        if len(weights) > 63:
            raise ValueError(_TOO_MANY_CELLS)
        widths = _widths(weights, _WIDTH)
        _append_table_open(out, widths, borders=False, state=state)
        out.append("<w:tr>")
        for col, width in zip(group.columns, widths):
            if not col.blocks:
                raise ValueError("Word 正文结构不完整。")
            out.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr>')
            for block in col.blocks:
                _append_paragraph(out, block.text, block.role)
            out.append("</w:tc>")
        out.append("</w:tr></w:tbl>")
        state[0] = True
        return

    if len(weights) > 45:
        raise ValueError("并排栏数超过 Word 支持的 45 栏，请先调整版式。")
    gap = min(240, _WIDTH // (2 * len(weights)))
    widths = _widths(weights, _WIDTH - gap * (len(weights) - 1))
    # 段落的 sectPr 描述到该段为止的节。分栏前结束单栏，分栏后恢复通栏。
    out.append("<w:p><w:pPr>")
    _append_section(out)
    out.append("</w:pPr></w:p>")
    state[0] = False
    for i, (col, width) in enumerate(zip(group.columns, widths)):
        if i:
            out.append('<w:p><w:r><w:br w:type="column"/></w:r></w:p>')
            state[0] = False
        for block in col.blocks:
            _append_block(out, block, width, state)
    out.append("<w:p><w:pPr>")
    _append_section(out, widths, gap)
    out.append("</w:pPr></w:p>")
    state[0] = False


def _document_xml(pages):
    out = [_DOC_HEADER]
    state = [False]
    for i, page in enumerate(pages):
        if i:
            out.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
            state[0] = False
        for block in page.blocks:
            if isinstance(block, ColumnGroup):
                _append_columns(out, block, state)
            else:
                _append_block(out, block, _WIDTH, state)
    _append_section(out)
    out.append(_DOC_FOOTER)
    return "".join(out).encode("utf-8")


def _parts(pages):
    return {**_STATIC_PARTS, "word/document.xml": _document_xml(pages)}


def _verify(path, parts):
    with ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(parts):
            raise ValueError("Word 文件部件不完整。")
        roots = {}
        for name, expected in parts.items():
            data = archive.read(name)
            if data != expected:
                raise ValueError("Word 文件写入内容不一致。")
            # 正文已在流式生成期校验每行 ≤63 列与完整结构，这里回读核对字节与首尾边界，避免二次 DOM 解析大文件。
            if name == "word/document.xml":
                if not data.startswith(_DOC_PREFIX) or not data.endswith(_DOC_SUFFIX):
                    raise ValueError("Word 正文结构不完整。")
            else:
                roots[name] = ET.fromstring(data)
    for name, target in (("_rels/.rels", "word/document.xml"), ("word/_rels/document.xml.rels", "styles.xml")):
        if len(roots[name]) != 1 or roots[name][0].get("Target") != target:
            raise ValueError("Word 文件部件关系错误。")


def save(pages, path):
    """完成全部页写入并回读后才替换原件。"""
    path = Path(path)
    parts = _parts(pages)
    temp = NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
    try:
        with temp, ZipFile(temp, "w", ZIP_DEFLATED) as archive:
            for name, data in parts.items():
                archive.writestr(name, data)
        _verify(temp.name, parts)
        os.replace(temp.name, path)
    except (BadZipFile, ET.ParseError) as exc:
        raise ValueError("Word 文件校验失败，未替换原文件。") from exc
    finally:
        Path(temp.name).unlink(missing_ok=True)
