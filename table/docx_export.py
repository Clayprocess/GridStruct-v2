"""从冻结的文档树写可编辑的 Word 文档。"""

from itertools import accumulate, pairwise
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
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


def _paragraph(parent, text, role="body"):
    paragraph = _w(parent, "p")
    if role == "heading":
        _w(_w(paragraph, "pPr"), "pStyle", val="Heading1")
    run = _w(paragraph, "r")
    for part in re.split(r"(\r\n|[\r\n\t])", _ILLEGAL.sub("", text)):
        if part == "\t":
            _w(run, "tab")
        elif part in ("\n", "\r", "\r\n"):
            _w(run, "br")
        elif part:
            node = _w(run, "t")
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            node.text = part


def _widths(weights, total):
    # 每格至少留一个单位，再按累计位置取整，避免最后一格伸出栏外。
    if total < len(weights):
        raise ValueError("表格列数过多，无法在当前栏宽内排版。")
    scale = (total - len(weights)) / sum(weights)
    edges = (round(x * scale) for x in accumulate(weights, initial=0))
    return [b - a + 1 for a, b in pairwise(edges)]


def _table(body, widths, *, borders):
    # Word 会把没有段落分隔的相邻表格合并，抬头布局表也一样。
    if len(body) and body[-1].tag == _W + "tbl":
        _w(body, "p")
    table = _w(body, "tbl")
    props = _w(table, "tblPr")
    _w(props, "tblW", w=sum(widths), type="dxa")
    lines = _w(props, "tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        _w(lines, side, val="single" if borders else "nil")
    _w(props, "tblLayout", type="fixed")
    grid = _w(table, "tblGrid")
    for width in widths:
        _w(grid, "gridCol", w=width)
    return table


def _cell(row, width, span=1, vertical=None):
    cell = _w(row, "tc")
    props = _w(cell, "tcPr")
    _w(props, "tcW", w=width, type="dxa")
    if span > 1:
        _w(props, "gridSpan", val=span)
    if vertical:
        _w(props, "vMerge", val=vertical)
    return cell


def _data_table(body, document, width):
    grid = document.grid
    widths = _widths([b - a for a, b in pairwise(grid.vertical_lines)], width)
    table = _table(body, widths, borders=True)
    for r, cells in enumerate(document.cells):
        row = _w(table, "tr")
        for c, value in enumerate(cells):
            merge = grid.merge_at(r, c)
            if merge and c != merge.left:
                continue
            right = merge.right if merge else c + 1
            vertical = None
            # 纵向续格仍占相同列宽，保留空段落，不重复锚点文字。
            if merge and merge.bottom - merge.top > 1:
                vertical = "restart" if r == merge.top else "continue"
            cell = _cell(row, sum(widths[c:right]), right - c, vertical)
            _paragraph(cell, "" if vertical == "continue" else value.text)


def _section(parent, widths=(_WIDTH,), gap=0):
    props = _w(parent, "sectPr")
    _w(props, "type", val="continuous")
    _w(props, "pgSz", w=11906, h=16838)
    _w(props, "pgMar", top=_MARGIN, right=_MARGIN, bottom=_MARGIN, left=_MARGIN,
       header=0, footer=0, gutter=0)
    cols = _w(props, "cols", num=len(widths), equalWidth=int(len(widths) == 1))
    if len(widths) > 1:
        for i, width in enumerate(widths):
            _w(cols, "col", w=width, space=0 if i == len(widths) - 1 else gap)


def _block(body, block, width):
    if isinstance(block, TextBlock):
        _paragraph(body, block.text, block.role)
    else:
        _data_table(body, block.document, width)


def _columns(body, group):
    weights = [col.width for col in group.columns]
    if all(isinstance(b, TextBlock) and b.role in ("heading", "address", "aside")
           for col in group.columns for b in col.blocks):
        widths = _widths(weights, _WIDTH)
        row = _w(_table(body, widths, borders=False), "tr")
        for col, width in zip(group.columns, widths):
            cell = _cell(row, width)
            for block in col.blocks:
                _paragraph(cell, block.text, block.role)
        return

    if len(weights) > 45:
        raise ValueError("并排栏数超过 Word 支持的 45 栏，请先调整版式。")
    gap = min(240, _WIDTH // (2 * len(weights)))
    widths = _widths(weights, _WIDTH - gap * (len(weights) - 1))
    # 段落的 sectPr 描述到该段为止的节。分栏前结束单栏，分栏后恢复通栏。
    _section(_w(_w(body, "p"), "pPr"))
    for i, (col, width) in enumerate(zip(group.columns, widths)):
        if i:
            _w(_w(_w(body, "p"), "r"), "br", type="column")
        for block in col.blocks:
            _block(body, block, width)
    _section(_w(_w(body, "p"), "pPr"), widths, gap)


def _document(pages):
    root = ET.Element(_W + "document")
    body = _w(root, "body")
    for i, page in enumerate(pages):
        if i:
            _w(_w(_w(body, "p"), "r"), "br", type="page")
        for block in page.blocks:
            if isinstance(block, ColumnGroup):
                _columns(body, block)
            else:
                _block(body, block, _WIDTH)
    _section(body)
    return root


def _relationship(kind, target):
    root = ET.Element("Relationships", xmlns=_PACKAGE + "relationships")
    ET.SubElement(root, "Relationship", Id="rId1", Type=_REL + kind, Target=target)
    return root


def _parts(pages):
    types = ET.Element("Types", xmlns=_PACKAGE + "content-types")
    ET.SubElement(types, "Default", Extension="rels",
                  ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(types, "Override", PartName="/word/document.xml", ContentType=_MIME + "document.main+xml")
    ET.SubElement(types, "Override", PartName="/word/styles.xml", ContentType=_MIME + "styles+xml")
    return {
        "[Content_Types].xml": types,
        "_rels/.rels": _relationship("officeDocument", "word/document.xml"),
        "word/_rels/document.xml.rels": _relationship("styles", "styles.xml"),
        "word/styles.xml": _styles(),
        "word/document.xml": _document(pages),
    }


def _verify(path, parts):
    with ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(parts):
            raise ValueError("Word 文件部件不完整。")
        roots = {}
        for name, expected in parts.items():
            data = archive.read(name)
            if data != expected:
                raise ValueError("Word 文件写入内容不一致。")
            roots[name] = ET.fromstring(data)
    for name, target in (("_rels/.rels", "word/document.xml"), ("word/_rels/document.xml.rels", "styles.xml")):
        if len(roots[name]) != 1 or roots[name][0].get("Target") != target:
            raise ValueError("Word 文件部件关系错误。")
    body = roots["word/document.xml"].find(_W + "body")
    if body is None or not len(body) or body[-1].tag != _W + "sectPr" or any(
            not len(cell) or cell[-1].tag != _W + "p" for cell in body.iter(_W + "tc")):
        raise ValueError("Word 正文结构不完整。")
    # 跨列合并只占一个实际单元格，不能按 tblGrid 的列数判断。
    if any(len(row.findall(_W + "tc")) > 63 for row in body.iter(_W + "tr")):
        raise ValueError("Word 表格每行最多支持 63 个单元格，请合并单元格或拆分表格后再导出。")


def save(pages, path):
    """完成全部页写入并回读后才替换原件。"""
    path = Path(path)
    parts = {name: ET.tostring(root, encoding="utf-8", xml_declaration=True)
             for name, root in _parts(pages).items()}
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
