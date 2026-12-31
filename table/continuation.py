"""跨页续表按当前工作表的首段定列，后续页不得改变已有列的含义。"""

from dataclasses import dataclass, field, replace
from functools import cached_property
import re
from statistics import median
from unicodedata import normalize

from .headers import COLUMN_FIELDS, PERIOD, has_numeric_column, numeric_evidence
from .model import CellMerge, GridSpec, Rect, TableCell, TableDocument


@dataclass(frozen=True)
class ColumnMismatch:
    """可唯一对应的冲突列（0-based 列号，展示时加 1）。"""
    first_col: int
    page_col: int
    first_label: str
    page_label: str


@dataclass(frozen=True)
class AmountMeta:
    """表级金额语义元数据；空串表示未标注，绝不猜测或自动换算。"""
    currency: str = ""
    unit: str = ""


@dataclass(frozen=True)
class MetaConflict:
    """币种或金额单位明确冲突。"""
    kind: str  # "currency" | "unit"
    first_label: str
    page_label: str


@dataclass(frozen=True)
class Alignment:
    columns: tuple[int, ...] = ()
    repeated: bool = False
    conflict: str = ""
    mismatches: tuple[ColumnMismatch, ...] = ()
    ambiguous: bool = False
    meta_conflict: MetaConflict | None = None


def _has_duplicate(labels: tuple[str, ...]) -> bool:
    seen = set()
    for name in labels:
        if name:
            if name in seen:
                return True
            seen.add(name)
    return False


def format_conflict_summary(alignment: Alignment, prev_label: str = "上一页") -> tuple[str, str]:
    """返回 (单行提示文案, 完整悬停说明)；无法唯一匹配时不伪造列对应。"""
    if alignment.meta_conflict is not None:
        meta = alignment.meta_conflict
        label = "币种" if meta.kind == "currency" else "金额单位"
        summary = f"无法接{prev_label}：{label}冲突（{meta.first_label} / {meta.page_label}）"
        detail = f"{prev_label}{label}：{meta.first_label}；本页{label}：{meta.page_label}"
        return summary, detail
    if alignment.mismatches and not alignment.ambiguous:
        if len(alignment.mismatches) == 1:
            m = alignment.mismatches[0]
            summary = f"无法接{prev_label}：第 {m.page_col + 1} 列「{m.first_label}」/「{m.page_label}」"
            detail = f"{prev_label}第 {m.first_col + 1} 列：{m.first_label}；本页第 {m.page_col + 1} 列：{m.page_label}"
            return summary, detail
        shown = "、".join(
            f"第 {m.page_col + 1} 列「{m.first_label}」/「{m.page_label}」"
            for m in alignment.mismatches[:2]
        )
        suffix = f" 等 {len(alignment.mismatches)} 列" if len(alignment.mismatches) > 2 else ""
        detail = "\n".join(
            f"{prev_label}第 {m.first_col + 1} 列：{m.first_label}；本页第 {m.page_col + 1} 列：{m.page_label}"
            for m in alignment.mismatches
        )
        return f"无法接{prev_label}：{shown}{suffix}", detail
    return f"无法接{prev_label}：{alignment.conflict}", alignment.conflict


@dataclass(frozen=True, slots=True)
class PageFeatures:
    """单页只读特征缓存：仅随页面 tokens 与 page_height 变化，供跨页续表复用。"""
    line_height: float
    band_positions: dict[tuple[str, str], tuple[float, ...]]
    band_tokens: tuple[tuple[int, str, str, float], ...]


@dataclass(frozen=True)
class PageContext:
    """自动续表判定所需的单页表与页面文字证据。"""
    document: TableDocument
    tokens: tuple = ()
    rect: Rect | None = None
    page_height: int = 0
    features: PageFeatures | None = field(default=None, repr=False, compare=False)

    @cached_property
    def _nearby(self) -> tuple:
        return tuple(_compute_nearby_tokens(self))

    @cached_property
    def _amount_meta(self) -> AmountMeta:
        return _compute_amount_meta(self)


_BAND_RATIO = 0.12
_BAND_POSITION_TOLERANCE = 0.03
_MAX_TITLE_GAP_LINES = 3.5

# 明确排除分页过渡行，避免把“本页小计/过次页”误判为整张表结束。
_TRANSITION_ROW = re.compile(
    r"(?:小\s*计|sub\s*[-]?\s*total|(?:承|接|转|过)\s*(?:前|上|次|下)\s*页|续\s*(?:上|下|前|次)\s*页)",
    re.IGNORECASE,
)
_GRAND_TOTAL = re.compile(
    r"(?:[合总]\s*计|\b(?:grand\s+)?total)[\s:：]*\Z",
    re.IGNORECASE,
)

# 伴随元信息与续表标记不作为新独立表标题否决自动续表。
_CONTINUATION_CUE = re.compile(
    r"^(?:[（(\[【]\s*续\s*表?\s*[）)\]】]|续\s*表|承\s*[前上]\s*页|接\s*上\s*页|cont(?:inued|\.|['’]d)?)\s*$"
    r"|[（(\[【]\s*续\s*表?\s*[）)\]】]\s*$"
    r"|续\s*表\s*$"
    r"|^\s*续\s*[:：]",
    re.IGNORECASE,
)
_TRAILING_CONTINUATION = re.compile(
    r"\s*(?:[（(\[【]\s*(?:续\s*表?|接\s*上\s*页|cont(?:inued|\.|['’]d)?)\s*[）)\]】]|续\s*表)\s*$",
    re.IGNORECASE,
)
_LEADING_CONTINUATION = re.compile(
    r"^\s*(?:续\s*表?\s*[:：]?\s*|[（(\[【]\s*续\s*[）)\]】]\s*)",
    re.IGNORECASE,
)
_METADATA_PATTERNS = (
    re.compile(r"^(?:第\s*\d+\s*页(?:\s*[/／]\s*共?\s*\d+\s*页)?|共\s*\d+\s*页)$"),
    re.compile(r"^page\s*\d+(?:\s*(?:of|/)\s*\d+)?$", re.IGNORECASE),
    re.compile(r"^[-—–]?\s*\d+(?:\s*[/／]\s*\d+)?\s*[-—–]?$"),
    re.compile(r"^(?:承\s*[前上]\s*页|接\s*上\s*页)$"),
    re.compile(r"^(?:打印|制表|导出|生成)?\s*(?:日期|时间)\s*[:：]"),
    re.compile(r"^\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"),
    re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$"),
    re.compile(r"^(?:金额)?(?:单位|币种|currency|unit)\s*[:：]", re.IGNORECASE),
    re.compile(r"^[\s\-—–_=·•:：/\\|.,，。；;()（）]+$"),
)


def _labels(document):
    return tuple(cell.text.strip() for cell in document.cells[0])


def _tall_header(document):
    return any(m.top == 0 and m.bottom > 1 for m in document.grid.merges)


def _column_label(value):
    return any(ch.isalpha() for ch in value) or bool(PERIOD.fullmatch(value))


def _same_unique_labels(header, labels):
    # 期间列中可能有缺报占位符。唯一列名整体换序足以阻止错列，但不足以删行。
    names = set(header)
    return len(names) == len(header) and names == set(labels) and all(map(_column_label, names))


def _header_evidence(document, labels):
    # 两张表要分别判断。相同的地名、人名甚至整行重复，都不能证明首行是表头。
    names = {label.casefold() for label in labels if label}
    if not all(map(_column_label, names)):
        return False
    known = names & COLUMN_FIELDS
    if "" in labels:
        # 横向合并的表头会留下空格，整列缺值本身不算表头证据。
        return bool(known and any(m.top == 0 and m.bottom == 1 for m in document.grid.merges))
    periods = {name for name in names if PERIOD.fullmatch(name)}
    if len(known) >= 2 or (known and periods):
        return True
    # 没有明确字段名时，多个四位数也可能都是金额，不能凭它们删除整行。
    if periods:
        return not any(period.isdigit() for period in periods) and has_numeric_column(document)
    return not any(ch.isdigit() for name in names for ch in name) and has_numeric_column(document)


_CURRENCY_ALIASES = {
    "人民币": "CNY",
    "rmb": "CNY",
    "cny": "CNY",
    "¥": "CNY",
    "￥": "CNY",
    "cn¥": "CNY",
    "rmb¥": "CNY",
    "美元": "USD",
    "美金": "USD",
    "usd": "USD",
    "us$": "USD",
    "$": "USD",
    "港币": "HKD",
    "港元": "HKD",
    "hkd": "HKD",
    "hk$": "HKD",
    "欧元": "EUR",
    "eur": "EUR",
    "€": "EUR",
    "日元": "JPY",
    "日圆": "JPY",
    "jpy": "JPY",
    "英镑": "GBP",
    "gbp": "GBP",
    "£": "GBP",
}
_CURRENCY_LABELS = {
    "CNY": "人民币",
    "USD": "美元",
    "HKD": "港币",
    "EUR": "欧元",
    "JPY": "日元",
    "GBP": "英镑",
}
_UNIT_ALIASES = {
    "元": "元",
    "千": "千元",
    "千元": "千元",
    "万": "万元",
    "万元": "万元",
    "十万": "十万元",
    "十万元": "十万元",
    "百万": "百万元",
    "百万元": "百万元",
    "亿": "亿元",
    "亿元": "亿元",
}
_CURRENCY_TOKEN_RE = (
    r"人民币|美元|美金|港币|港元|欧元|日元|日圆|英镑|"
    r"(?:RMB¥|CN¥|US\$|HK\$|RMB|CNY|USD|HKD|EUR|JPY|GBP|[¥￥$€£])"
)
_UNIT_TOKEN_RE = r"百万元|十万元|千元|万元|亿元|百万|十万|千|万|亿|元"
_CURRENCY_KEYS = frozenset(("币种", "货币", "金额币种", "金额货币", "currency"))
_UNIT_KEYS = frozenset(("单位", "金额单位", "unit"))
_COLON_RE = re.compile(r"(?<!\d):|:(?!\d)")
_KEY_BOUNDARY_RE = re.compile(r"[\s/|,;、。()（）\d\-]")
_VALUE_END_PATTERN = (
    r"(?=$"
    r"|\s*[/|,;、。()（）\n]"
    r"|\s*(?:第\s*\d+\s*页|page\s*\d+)"
    r"|\s*(?:\d{4}\s*[-/.年]|\d{1,2}:\d{2})"
    r"|\s+[\u4e00-\u9fffA-Za-z]{1,8}\s*:"
    r"|(?:[\u4e00-\u9fff]{1,5}|[A-Za-z]{1,8})\s*:)"
)
_CURRENCY_VALUE_RE = re.compile(
    rf"(?P<currency>{_CURRENCY_TOKEN_RE}|[A-Za-z]{{3}}(?![A-Za-z]))"
    rf"(?:\s*[/·,，、]?\s*(?P<unit1>{_UNIT_TOKEN_RE}))?"
    rf"{_VALUE_END_PATTERN}",
    re.IGNORECASE,
)
_UNIT_VALUE_RE = re.compile(
    rf"(?:(?P<currency>{_CURRENCY_TOKEN_RE})(?:\s*[/·,，、]?\s*(?P<unit1>{_UNIT_TOKEN_RE}))?"
    rf"|(?P<unit2>{_UNIT_TOKEN_RE}))"
    rf"{_VALUE_END_PATTERN}",
    re.IGNORECASE,
)
_HEADER_AMOUNT_COL_RE = re.compile(
    r"(?:金额|余额|借方|贷方|发生额|单价|税额|小计|合计|总计|amount|balance|debit|credit|price|total)",
    re.IGNORECASE,
)
_HEADER_PAREN_RE = re.compile(r"\(([^()]+)\)")
_HEADER_CURRENCY_UNIT_RE = re.compile(
    rf"^(?:(?P<currency>{_CURRENCY_TOKEN_RE})(?:\s*[/·,，、]?\s*(?P<unit1>{_UNIT_TOKEN_RE}))?"
    rf"|(?P<unit2>{_UNIT_TOKEN_RE}))$",
    re.IGNORECASE,
)


_WS_RE = re.compile(r"\s+")
_DIGIT_RE = re.compile(r"\d+")
_ALPHA3_RE = re.compile(r"[a-z]{3}")
_HEADER_SPLIT_RE = re.compile(r"[/,;:、\s]+")


def _currency_label(code: str) -> str:
    return _CURRENCY_LABELS.get(code, code)


def _normalize_currency(raw: str) -> str:
    cleaned = _WS_RE.sub("", normalize("NFKC", raw)).casefold()
    if not cleaned:
        return ""
    if cleaned in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[cleaned]
    if _ALPHA3_RE.fullmatch(cleaned):
        return cleaned.upper()
    return ""


def _normalize_unit(raw: str) -> str:
    cleaned = _WS_RE.sub("", normalize("NFKC", raw))
    return _UNIT_ALIASES.get(cleaned, "")


def _classify_meta_key(raw_before: str, in_open_value: bool) -> str:
    """判定冒号前的键是否为合法金额键：有边界时整键全匹配，无边界紧贴前值时仅认无歧义显式键。"""
    before = raw_before.rstrip()
    if not before:
        return ""
    parts = _KEY_BOUNDARY_RE.split(before)
    key = parts[-1]
    folded = key.casefold()
    if folded in _CURRENCY_KEYS:
        return "currency"
    if folded in _UNIT_KEYS:
        return "unit"
    if key.endswith(("金额币种", "金额货币")):
        return "currency"
    if key.endswith("金额单位"):
        return "unit"
    # 仅在无任何边界字符且紧贴上一非金额键值（如「单位：星辰制造有限公司币种：人民币」）时允许切出币种/货币；
    # 裸「单位」易与复合组织键混淆不切出，「原币种」非本位币明确排除。
    if len(parts) == 1 and in_open_value and key.endswith(("币种", "货币")) and not key.endswith(("原币种", "原货币")):
        return "currency"
    return ""


def _parse_meta_text(text: str) -> AmountMeta:
    """按结构化 Key:Value 从元数据文本提取明确的币种与金额单位，忽略组织名与复合非金额键。"""
    normalized = normalize("NFKC", text).strip()
    currency = ""
    unit = ""
    pos = 0
    in_open_value = False
    for colon in _COLON_RE.finditer(normalized):
        kind = _classify_meta_key(normalized[pos:colon.start()], in_open_value)
        if not kind:
            pos = colon.end()
            in_open_value = True
            continue
        val_start = colon.end()
        while val_start < len(normalized) and normalized[val_start].isspace():
            val_start += 1
        pattern = _CURRENCY_VALUE_RE if kind == "currency" else _UNIT_VALUE_RE
        match = pattern.match(normalized, val_start)
        if not match:
            pos = colon.end()
            in_open_value = True
            continue
        if kind == "currency":
            if not currency:
                currency = _normalize_currency(match.group("currency"))
            if not unit and match.group("unit1"):
                unit = _normalize_unit(match.group("unit1"))
        else:
            if not currency and match.group("currency"):
                currency = _normalize_currency(match.group("currency"))
            found_unit = match.group("unit1") or match.group("unit2")
            if not unit and found_unit:
                unit = _normalize_unit(found_unit)
        pos = match.end()
        in_open_value = False
    return AmountMeta(currency, unit)


def header_amount_meta(document: TableDocument) -> AmountMeta:
    """从表头金额列括号内补充单一明确的币种或单位（多列不一致时不武断取值）。"""
    if not document.cells:
        return AmountMeta()
    currencies = set()
    units = set()
    for cell in document.cells[0]:
        label = normalize("NFKC", cell.text).strip()
        if not _HEADER_AMOUNT_COL_RE.search(label):
            continue
        for match in _HEADER_PAREN_RE.finditer(label):
            for part in _HEADER_SPLIT_RE.split(match.group(1).strip()):
                pair = _HEADER_CURRENCY_UNIT_RE.fullmatch(part)
                if not pair:
                    continue
                if pair.group("currency"):
                    currencies.add(_normalize_currency(pair.group("currency")))
                found_unit = pair.group("unit1") or pair.group("unit2")
                if found_unit:
                    units.add(_normalize_unit(found_unit))
    currency = next(iter(currencies)) if len(currencies) == 1 else ""
    unit = next(iter(units)) if len(units) == 1 else ""
    return AmountMeta(currency, unit)


def merge_amount_meta(base: AmountMeta, current: AmountMeta) -> AmountMeta:
    return AmountMeta(current.currency or base.currency, current.unit or base.unit)


def amount_meta_conflict(first: AmountMeta, page: AmountMeta) -> MetaConflict | None:
    if first.currency and page.currency and first.currency != page.currency:
        return MetaConflict("currency", _currency_label(first.currency), _currency_label(page.currency))
    if first.unit and page.unit and first.unit != page.unit:
        return MetaConflict("unit", first.unit, page.unit)
    return None


def _meta_conflict_alignment(conflict: MetaConflict) -> Alignment:
    label = "币种" if conflict.kind == "currency" else "金额单位"
    return Alignment(
        conflict=f"{label}冲突（{conflict.first_label} / {conflict.page_label}）",
        meta_conflict=conflict,
    )


def _compute_nearby_tokens(context: PageContext) -> list:
    if not context.tokens or context.rect is None:
        return []
    line_h = _line_height(context)
    rect = context.rect
    max_gap = _MAX_TITLE_GAP_LINES * line_h
    bottom_limit = rect.top + max(2.0, 0.25 * line_h)
    return [
        token for token in context.tokens
        if token.text.strip()
        and token.box.bottom <= bottom_limit
        and (rect.top - token.box.bottom) <= max_gap
        and token.box.right >= rect.left - 2 * line_h
        and token.box.left <= rect.right + 2 * line_h
    ]


def _nearby_tokens(context: PageContext) -> tuple:
    return context._nearby


def _compute_amount_meta(context: PageContext) -> AmountMeta:
    """提取紧邻表上方的币种/单位元信息，保留页眉重复标注以免丢失真实量纲。"""
    currency = ""
    unit = ""
    nearby = _nearby_tokens(context)
    if nearby:
        for _top, _bottom, texts in _visual_line_tokens(nearby, _line_height(context)):
            # 先按 OCR 原框边界逐框解析，避免同行后框键反噬前框已提取的值；
            # 仍有缺失项且同行含多框时再补查整行，兼容键值被拆成相邻两框的情况。
            for text in texts:
                meta = _parse_meta_text(text)
                currency = currency or meta.currency
                unit = unit or meta.unit
            if len(texts) > 1 and not (currency and unit):
                meta = _parse_meta_text(" ".join(texts))
                currency = currency or meta.currency
                unit = unit or meta.unit
            if currency and unit:
                return AmountMeta(currency, unit)
    header = header_amount_meta(context.document)
    return AmountMeta(currency or header.currency, unit or header.unit)


def extract_amount_meta(context: PageContext) -> AmountMeta:
    """提取紧邻表上方的币种/单位元信息，保留页眉重复标注以免丢失真实量纲。"""
    return context._amount_meta


def assess(first: TableDocument, page: TableDocument, *,
           first_meta: AmountMeta | None = None, page_meta: AmountMeta | None = None) -> Alignment:
    """columns 按本页列序记录输出列号。无法安全放置时只返回冲突原因。"""
    alignment = _assess_columns(first, page)
    if not alignment.conflict and first_meta is not None and page_meta is not None:
        meta_conflict = amount_meta_conflict(first_meta, page_meta)
        if meta_conflict is not None:
            return _meta_conflict_alignment(meta_conflict)
    return alignment


def _assess_columns(first: TableDocument, page: TableDocument) -> Alignment:
    header, labels = _labels(first), _labels(page)
    width, count = len(header), len(labels)
    if count == width:
        both_headers = _header_evidence(first, header) and _header_evidence(page, labels)
        columns = tuple(range(width))
        if labels != header and (both_headers or _same_unique_labels(header, labels)):
            diff_indices = [i for i, (a, b) in enumerate(zip(header, labels)) if a != b]
            diff = "、".join(str(i + 1) for i in diff_indices)
            has_empty = any(not name for name in header) or any(not name for name in labels)
            has_dup = _has_duplicate(header) or _has_duplicate(labels)
            if has_empty or has_dup:
                if has_empty and has_dup:
                    cause = "表头缺失或存在重复列名，无法唯一匹配"
                elif has_empty:
                    cause = "表头缺失，无法唯一匹配"
                else:
                    cause = "存在重复列名，无法唯一匹配"
                return Alignment(conflict=f"第 {diff} 列表头与首表不符（{cause}）", ambiguous=True)
            mismatches = tuple(ColumnMismatch(i, i, header[i], labels[i]) for i in diff_indices)
            return Alignment(conflict=f"第 {diff} 列表头与首表不符", mismatches=mismatches)
        if not both_headers:
            return Alignment(columns)
        seen = set()
        for i, name in enumerate(labels, 1):
            if name and name in seen:
                return Alignment(conflict=f"第 {i} 列表头重复，无法唯一匹配", ambiguous=True)
            seen.add(name)
        repeated = (first.grid.row_count > 1 and page.grid.row_count > 1
                    and not _tall_header(first) and not _tall_header(page))
        return Alignment(columns, repeated)

    size = f"首表 {width} 列，本页 {count} 列"
    if count > width:
        extra = "、".join(str(i) for i, label in enumerate(labels, 1) if label not in header)
        detail = f"第 {extra} 列表头与首表不符" if extra else f"多出 {count - width} 列"
        return Alignment(conflict=f"{size}，{detail}，无法唯一匹配", ambiguous=True)
    if any(m.top == 0 for doc in (first, page) for m in doc.grid.merges):
        return Alignment(conflict=f"{size}，合并表头无法逐列匹配", ambiguous=True)
    if not all(_column_label(value) for value in header if value):
        return Alignment(conflict=f"{size}，首表首行含数值，无法确认表头", ambiguous=True)
    columns = []
    for i, label in enumerate(labels, 1):
        # 仅凭两页首行恰巧出现同一个数值，不能判定它是列名。
        if not label:
            return Alignment(conflict=f"{size}，第 {i} 列表头缺失，无法唯一匹配", ambiguous=True)
        if not _column_label(label) or label not in header:
            return Alignment(conflict=f"{size}，第 {i} 列没有可匹配的表头，无法唯一匹配", ambiguous=True)
        if labels.count(label) > 1 or header.count(label) > 1:
            return Alignment(conflict=f"{size}，第 {i} 列表头重复，无法唯一匹配", ambiguous=True)
        columns.append(header.index(label))
    if (first.grid.row_count == 1 or page.grid.row_count == 1
            or not _header_evidence(first, header) or not _header_evidence(page, labels)):
        return Alignment(conflict=f"{size}，无法确认双方首行都是表头", ambiguous=True)
    for merge in page.grid.merges:
        # 横向合并必须仍占连续、同序的列，否则会吞掉补空列或错置锚点。
        span = columns[merge.left:merge.right]
        if span != list(range(span[0], span[0] + len(span))):
            return Alignment(conflict=f"{size}，第 {merge.left + 1} 列起的合并单元格无法对齐", ambiguous=True)
    return Alignment(tuple(columns), repeated=True)


def _normalized_for_repeat(text: str) -> str:
    return _WS_RE.sub("", _DIGIT_RE.sub("#", normalize("NFKC", text))).casefold()


def page_features(tokens: tuple, page_height: int) -> PageFeatures:
    """一次扫描提取单页行高与页眉/页脚归一化特征，避免多页同步重复遍历整页 tokens。"""
    heights = [token.box.height for token in tokens if token.box.height > 0]
    line_h = max(12.0, float(median(heights))) if heights else 20.0
    if not tokens or page_height <= 0:
        return PageFeatures(line_h, {}, ())
    top_limit = page_height * _BAND_RATIO
    bottom_limit = page_height * (1 - _BAND_RATIO)
    positions: dict[tuple[str, str], list[float]] = {}
    entries: list[tuple[int, str, str, float]] = []
    for token in tokens:
        cy = token.box.center_y
        if cy <= top_limit:
            band = "top"
        elif cy >= bottom_limit:
            band = "bottom"
        else:
            continue
        if not token.text.strip():
            continue
        norm = _normalized_for_repeat(token.text)
        ratio = cy / page_height
        positions.setdefault((band, norm), []).append(ratio)
        entries.append((id(token), band, norm, ratio))
    return PageFeatures(line_h, {k: tuple(v) for k, v in positions.items()}, tuple(entries))


def _features(context: PageContext) -> PageFeatures:
    if context.features is None:
        object.__setattr__(context, "features", page_features(context.tokens, context.page_height))
    return context.features


def _header_footer_ids(context: PageContext, other: PageContext) -> set[int]:
    if not context.tokens or not other.tokens or context.page_height <= 0 or other.page_height <= 0:
        return set()
    other_band = _features(other).band_positions
    if not other_band:
        return set()
    ignored = set()
    for token_id, band, norm, ratio in _features(context).band_tokens:
        positions = other_band.get((band, norm))
        if positions and any(abs(ratio - pos) <= _BAND_POSITION_TOLERANCE for pos in positions):
            ignored.add(token_id)
    return ignored


def _line_height(context: PageContext) -> float:
    return _features(context).line_height


def _visual_line_tokens(tokens, line_h: float):
    # 按中心纵坐标归并同一行 OCR 片段，再由下往上（离表最近优先）检查。
    ordered = sorted(tokens, key=lambda t: (t.box.center_y, t.box.left))
    groups = []
    for token in ordered:
        if groups and abs(token.box.center_y - groups[-1][0]) <= 0.6 * line_h:
            groups[-1][1].append(token)
            items = groups[-1][1]
            groups[-1] = (sum(t.box.center_y for t in items) / len(items), items)
        else:
            groups.append((token.box.center_y, [token]))
    lines = []
    for _cy, items in groups:
        items.sort(key=lambda t: t.box.left)
        texts = tuple(t.text.strip() for t in items if t.text.strip())
        if texts:
            lines.append((min(t.box.top for t in items), max(t.box.bottom for t in items), texts))
    lines.sort(key=lambda item: item[1], reverse=True)
    return lines


def _visual_lines(tokens, line_h: float):
    return [(top, bottom, " ".join(texts)) for top, bottom, texts in _visual_line_tokens(tokens, line_h)]


def _normalize_title(text: str) -> str:
    cleaned = normalize("NFKC", text).strip()
    cleaned = _LEADING_CONTINUATION.sub("", cleaned)
    cleaned = _TRAILING_CONTINUATION.sub("", cleaned)
    cleaned = _WS_RE.sub("", cleaned).rstrip(":")
    return cleaned.casefold()


def _is_metadata_line(text: str) -> bool:
    stripped = normalize("NFKC", text).strip()
    if not stripped:
        return True
    if any(pattern.search(stripped) for pattern in _METADATA_PATTERNS):
        return True
    return not _normalize_title(stripped)


def _title_evidence(context: PageContext, other: PageContext) -> tuple[tuple[str, ...], bool]:
    nearby_all = _nearby_tokens(context)
    if not nearby_all:
        return (), False
    ignored = _header_footer_ids(context, other)
    line_h = _line_height(context)
    nearby = [token for token in nearby_all if id(token) not in ignored]
    titles = []
    has_cue = False
    for _top, _bottom, text in _visual_lines(nearby, line_h):
        if _CONTINUATION_CUE.search(normalize("NFKC", text).strip()):
            has_cue = True
        if _is_metadata_line(text):
            continue
        titles.append(_normalize_title(text))
    return tuple(titles), has_cue


def ends_with_grand_total(document: TableDocument) -> bool:
    """上一页表尾为总计/合计（不含小计与分页过渡行）时返回 True。"""
    for row in reversed(document.cells):
        texts = [cell.text.strip() for cell in row if cell.text.strip()]
        if not texts:
            continue
        if any(_TRANSITION_ROW.search(text) for text in texts):
            return False
        return any(_GRAND_TOTAL.search(text) for text in texts)
    return False


def _matching_numeric_columns(first: TableDocument, page: TableDocument) -> bool:
    if not page.cells or not any(cell.text.strip() for row in page.cells for cell in row):
        return False
    numeric_cols = [c for c, count in enumerate(first.numeric_counts) if count == len(first.cells) - 1]
    if not numeric_cols:
        return False
    for c in numeric_cols:
        values = [row[c].text.strip() for row in page.cells if row[c].text.strip()]
        if not values or not all(numeric_evidence(v) for v in values):
            return False
    return True


def _has_new_table_title(current_titles: tuple[str, ...], previous_titles: tuple[str, ...]) -> bool:
    if not current_titles:
        return False
    if not previous_titles:
        return True
    prev_joined = "".join(reversed(previous_titles))
    cur_joined = "".join(reversed(current_titles))
    if cur_joined == prev_joined:
        return False
    return not all(title in previous_titles for title in current_titles)


def should_auto_join(first_doc: TableDocument, previous: PageContext, current: PageContext, *,
                     group_meta: AmountMeta | None = None, page_meta: AmountMeta | None = None,
                     ignore_meta: bool = False) -> bool:
    """在既有安全列对齐规则基础上叠加币种/单位冲突、表尾合计与新表标题否决阀。"""
    first_meta = None if ignore_meta else (extract_amount_meta(previous) if group_meta is None else group_meta)
    current_meta = None if ignore_meta else (extract_amount_meta(current) if page_meta is None else page_meta)
    alignment = assess(first_doc, current.document, first_meta=first_meta, page_meta=current_meta)
    if alignment.conflict or not alignment.columns:
        return False
    current_titles, has_cue = _title_evidence(current, previous)
    header, labels = _labels(first_doc), _labels(current.document)
    same_width = len(alignment.columns) == len(header)
    both_headers = same_width and _header_evidence(first_doc, header) and _header_evidence(current.document, labels)
    matched_header = alignment.repeated or (
        both_headers and labels == header and first_doc.grid.row_count > 1 and current.document.grid.row_count > 1
    )
    headerless_continuation = (
        same_width and first_doc.grid.row_count > 1
        and _header_evidence(first_doc, header)
        and not _header_evidence(current.document, labels)
        and (has_cue or _matching_numeric_columns(first_doc, current.document))
    )
    if not (matched_header or headerless_continuation):
        return False
    if ends_with_grand_total(previous.document):
        return False
    previous_titles, _ = _title_evidence(previous, current)
    return not _has_new_table_title(current_titles, previous_titles)


def stack(documents, remove_repeated_headers=False, *, metas=None):
    """只返回一张表。不能安全续接时抛出错误，工作台先用 assess 分表。"""
    first = documents[0]
    width = first.grid.column_count
    cells = list(first.cells)
    merges = list(first.grid.merges)
    page_starts = []
    group_meta = metas[0] if metas is not None else None
    for idx, page in enumerate(documents[1:], 1):
        page_meta = metas[idx] if metas is not None else None
        alignment = assess(first, page, first_meta=group_meta, page_meta=page_meta)
        if alignment.conflict:
            raise ValueError(alignment.conflict)
        if group_meta is not None and page_meta is not None:
            group_meta = merge_amount_meta(group_meta, page_meta)
        columns = alignment.columns
        skip = int(remove_repeated_headers and alignment.repeated)
        page_starts.append((len(cells), bool(skip)))
        offset = len(cells) - skip
        if len(columns) == width:
            cells.extend(page.cells[skip:])
        else:
            for row in page.cells[skip:]:
                output = [TableCell()] * width
                for column, cell in zip(columns, row):
                    output[column] = cell
                cells.append(tuple(output))
        merges.extend(CellMerge(m.top + offset, columns[m.left], m.bottom + offset, columns[m.right - 1] + 1)
                      for m in page.grid.merges if m.top >= skip)
    # 合成表只用于输出，网格线取行列序号即可。
    grid = GridSpec(tuple(range(len(cells) + 1)), tuple(range(width + 1)), tuple(merges))
    return TableDocument(grid, tuple(cells), page_starts=tuple(page_starts))


def last_page_findings(documents):
    """把输出工作表中的验算结果映回当前页，原页表头的识别待核仍保留。"""
    page = documents[-1]
    sheet = stack(documents, remove_repeated_headers=True)
    columns = {dest: src for src, dest in enumerate(assess(documents[0], page).columns)}
    start, skipped = sheet.page_starts[-1]
    local = {pos: items for pos, items in page.findings.items() if pos[0] == 0} if skipped else {}
    for (r, c), items in sheet.findings.items():
        if r >= start and c in columns:
            pos = (r - start + int(skipped), columns[c])
            local[pos] = tuple(replace(item, location=pos) for item in items)
    return dict(sorted(local.items()))
