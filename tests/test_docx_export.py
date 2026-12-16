"""只使用匿名块树，独立解包检查 Word 使用的 OPC 与 WordprocessingML 子集。"""

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from table import docx_export
from table.layout import Column, ColumnGroup, PageLayout, TableBlock, TextBlock
from table.model import CellMerge, GridSpec, Rect, TableCell, TableDocument

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
RECT = Rect(0, 0, 600, 100)


def page(*blocks):
    return PageLayout("page", (), (800, 1000), blocks, (), ())


def paragraph(text, role="body"):
    return TextBlock(role, RECT, (), text)


def data_table():
    grid = GridSpec((0, 30, 60, 90), (0, 120, 200, 400), (CellMerge(0, 0, 2, 2),))
    values = (("00123456789012345678", "", " 0.00 "), ("", "", "1,234.50"), ("=2+3", "a\nb", ""))
    cells = tuple(tuple(TableCell(v) for v in row) for row in values)
    return TableBlock(RECT, "id", (), TableDocument(grid, cells))


def contents(path):
    with ZipFile(path) as archive:
        assert len(archive.namelist()) == 5
        assert archive.testzip() is None
        return {name: ET.fromstring(archive.read(name)) for name in archive.namelist()}


def names(element):
    return [child.tag.removeprefix(W) for child in element]


def test_opc_styles_letterhead_and_pages(tmp_path):
    path = tmp_path / "test.docx"
    header = ColumnGroup(RECT, (Column(2, (paragraph("Name", "heading"),)),
                                Column(3, (paragraph("A\r\nB\nC", "address"),)),
                                Column(1, (paragraph("No. 03", "aside"),))))
    docx_export.save([page(header, paragraph(" <&>\x00\x0b\ud800\ufffe\tZ ")), page(), page(paragraph("End"))], path)
    parts = contents(path)
    types = parts["[Content_Types].xml"]
    ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
    assert types.tag == ns + "Types"
    assert {e.get("Extension"): e.get("ContentType") for e in types.findall(ns + "Default")} == {
        "rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml"}
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml."
    assert {e.get("PartName"): e.get("ContentType") for e in types.findall(ns + "Override")} == {
        "/word/document.xml": mime + "document.main+xml", "/word/styles.xml": mime + "styles+xml"}
    rel = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    for filename, kind, target in (("_rels/.rels", "officeDocument", "word/document.xml"),
                                   ("word/_rels/document.xml.rels", "styles", "styles.xml")):
        root = parts[filename]
        assert root.tag == rel + "Relationships"
        edge, = root
        assert edge.tag == rel + "Relationship" and edge.get("Id")
        assert edge.get("Type") == "http://schemas.openxmlformats.org/officeDocument/2006/relationships/" + kind
        assert edge.get("Target") == target
        assert str(Path(filename).parent.parent.joinpath(target).as_posix()) in parts
    styles = parts["word/styles.xml"]
    assert styles.find(f"{W}style[@{W}styleId='Heading1']/{W}pPr/{W}outlineLvl").get(W+"val") == "0"
    body = parts["word/document.xml"].find(W+"body")
    assert body[-1].tag == W+"sectPr"
    table = body[0]
    assert names(table) == ["tblPr", "tblGrid", "tr"]
    assert table.find(f"{W}tblPr/{W}tblLayout").get(W+"type") == "fixed"
    assert all(b.get(W+"val") == "nil" for b in table.find(f"{W}tblPr/{W}tblBorders"))
    assert len(table[2]) == 3
    assert table.find(f".//{W}pStyle").get(W+"val") == "Heading1"
    assert len(list(table.iter(W+"br"))) == 2
    assert len(body.findall(f".//{W}br[@{W}type='page']")) == 2
    texts = list(body.iter(W+"t"))
    assert [t.text for t in texts] == ["Name", "A", "B", "C", "No. 03", " <&>", "Z ", "End"]
    assert texts[-2].get("{http://www.w3.org/XML/1998/namespace}space") == "preserve"
    assert len(list(body.iter(W+"tab"))) == 1


def test_column_section_ends_before_combined_merges(tmp_path):
    path = tmp_path / "columns.docx"
    columns = ColumnGroup(RECT, (Column(1, (paragraph("Left"), data_table())),
                                 Column(2, (paragraph("Right"),))))
    docx_export.save([page(paragraph("Intro"), columns, data_table())], path)
    body = contents(path)["word/document.xml"].find(W+"body")
    sections = list(body.iter(W+"sectPr"))
    assert [s.find(W+"cols").get(W+"num") for s in sections] == ["1", "2", "1"]
    assert all(s.find(W+"type").get(W+"val") == "continuous" for s in sections[1:])
    assert len(body.findall(f".//{W}br[@{W}type='column']")) == 1
    assert body[-3].find(f"{W}pPr/{W}sectPr") is sections[1]
    inner, wide = body.findall(W+"tbl")
    assert sum(int(c.get(W+"w")) for c in inner[1]) < sum(int(c.get(W+"w")) for c in wide[1])
    assert names(wide) == ["tblPr", "tblGrid", "tr", "tr", "tr"]
    assert names(wide[0]) == ["tblW", "tblBorders", "tblLayout"]
    assert names(wide[1]) == ["gridCol"] * 3
    for row, merge in zip(wide[2:4], ["restart", "continue"]):
        assert names(row) == ["tc", "tc"]
        assert names(row[0][0]) == ["tcW", "gridSpan", "vMerge"]
        assert row[0][0][1].get(W+"val") == "2"
        assert row[0][0][2].get(W+"val") == merge
    assert all(cell[-1].tag == W+"p" for cell in body.iter(W+"tc"))
    assert [t.text for t in wide.iter(W+"t")] == ["00123456789012345678", " 0.00 ", "1,234.50", "=2+3", "a", "b"]


def test_letterhead_and_adjacent_tables_remain_separate(tmp_path):
    path = tmp_path / "tables.docx"
    header = ColumnGroup(RECT, (Column(2, (paragraph("Name", "heading"),)),
                                Column(3, (paragraph("Address", "address"),))))
    docx_export.save([page(header, data_table(), data_table(), paragraph("Next"), data_table())], path)
    body = contents(path)["word/document.xml"].find(W+"body")
    assert names(body) == ["tbl", "p", "tbl", "p", "tbl", "p", "tbl", "sectPr"]
    assert len(body[1]) == len(body[3]) == 0
    assert body[5].find(f".//{W}t").text == "Next"


def wide_table(columns, merges=()):
    grid = GridSpec((0, 30, 60), tuple(range(0, (columns + 1) * 10, 10)), merges)
    cells = ((TableCell(),) * columns,) * 2
    return TableBlock(RECT, "wide", (), TableDocument(grid, cells))


@pytest.mark.parametrize("table", [wide_table(63), wide_table(64, (CellMerge(0, 0, 2, 2),))])
def test_63_actual_cells_per_row_allowed(tmp_path, table):
    path = tmp_path / "wide.docx"
    docx_export.save([page(table)], path)
    rows = contents(path)["word/document.xml"].iter(W+"tr")
    assert [len(row.findall(W+"tc")) for row in rows] == [63, 63]


def test_64_cells_in_second_row_keeps_original(tmp_path):
    path = tmp_path / "original.docx"
    docx_export.save([page(paragraph("Original"))], path)
    original = path.read_bytes()
    table = wide_table(64, (CellMerge(0, 0, 1, 2),))
    with pytest.raises(ValueError, match="63"):
        docx_export.save([page(table)], path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["write", "lock", "corrupt"])
def test_failure_keeps_original(tmp_path, monkeypatch, failure):
    path = tmp_path / "原件.docx"
    path.write_bytes(b"original")
    write = ZipFile.writestr

    def failing_write(self, name, data):
        if name == "word/document.xml":
            if failure == "write":
                raise OSError("disk full")
            data = b"<wrong/>"
        write(self, name, data)

    def locked(source, target):
        assert Path(source).parent == tmp_path
        raise PermissionError("in use")

    if failure == "lock":
        monkeypatch.setattr("os.replace", locked)
    else:
        monkeypatch.setattr(ZipFile, "writestr", failing_write)
    with pytest.raises(ValueError if failure == "corrupt" else OSError):
        docx_export.save([page(paragraph("new"))], path)
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]
