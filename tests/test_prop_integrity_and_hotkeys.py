"""离线翻译只读核验、升级迁移的业务不变量。"""

from datetime import date
from pathlib import Path
from string import ascii_uppercase, digits
from tempfile import TemporaryDirectory
import unicodedata

from hypothesis import example, given, strategies as st
from PySide6.QtCore import QSettings
import pytest

from settings import stored_hotkeys
from translation.integrity import integrity_warning, skip_reason
from tray import HOTKEY_DEFAULTS, parse_hotkey


@given(st.text())
@example("２０２６－０２－３０  编号 ＡＢ－０１  −＄１２．５０")
@example("not approved 10 - 20 vs 100 -50")
def test_reflexive_and_width_equivalent(text):
    assert integrity_warning(text, text) == ""
    assert integrity_warning(text, unicodedata.normalize("NFKC", text).replace("−", "-")) == ""


MONTHS = (
    "January February March April May June July August September October November December".split()
)


@given(st.dates(date(1900, 1, 1), date(2099, 12, 31)))
@example(date(2000, 2, 29))
def test_calendar_equivalence(day):
    y, m, d = day.year, day.month, day.day
    month = MONTHS[m - 1]
    formats = (
        f"{y}年{m}月{d}日",
        day.isoformat(),
        f"{y}/{m}/{d}",
        f"{month} {d}, {y}",
        f"{d} {month[:3]}. {y}",
    )
    for value in formats:
        assert integrity_warning(value, day.isoformat()) == ""
        assert integrity_warning(day.isoformat(), value) == ""


@given(st.integers(1900, 2099))
@example(2026)
def test_invalid_date_and_date_like_ids_are_literal(year):
    assert integrity_warning(f"{year}-02-30", f"{year}/2/30")
    assert integrity_warning(f"{year}-01-01-001", f"{year}/1/1-001")
    assert not integrity_warning(f"编号 {year}-02-30", f"ID {year}-02-30")


@given(st.integers(1, 10**10), st.integers(0, 99))
@example(1234, 56)
def test_single_field_mutation(units, cents):
    amount = f"{units:,}.{cents:02}"
    for original, changed in (
        (amount, amount[:-1] + str((cents + 1) % 10)),
        ("$" + amount, "€" + amount),
        ("−" + amount, amount),
        ("+" + amount, amount),
        (f"({amount})", amount),
        (amount + "%", amount),
        (amount + "‰", amount + "%"),
        (f"{units} / {units + 1}", f"{units + 1} / {units}"),
        (f"AB-{units}", f"AC-{units}"),
        ("ID ABC", "ID ABD"),
        (f"编号 {units}-x", f"编号 {units}-y"),
    ):
        assert integrity_warning(f"余额 {original} 合计", f"余额 {changed} 合计"), original
    assert not integrity_warning(f"未支付 {amount}", f"not paid {amount}")


short_code = st.text(ascii_uppercase, min_size=2, max_size=3)


@given(short_code, st.text(max_size=20))
@example("AB", "Balance due")
def test_financial_cells_are_skipped(code, text):
    for sign in "=+-@":
        assert skip_reason("  " + sign + text)
    for sign in "%‰$￥€":
        assert skip_reason("余额" + sign + text)
    if code in {"ID", "REF", "SKU", "BIC"}:
        assert skip_reason(code) is None
    else:
        assert skip_reason(code)
    for cell in ("人民币（大写）壹万零贰元整", "二〇二六年十一月三日"):
        assert skip_reason(cell)
    assert not skip_reason("Balance due")


@given(short_code, short_code, st.sampled_from("-_/"), st.text(digits, min_size=1, max_size=16))
def test_codes_must_fill_the_cell(left, right, separator, number):
    code = left + separator + right
    assert skip_reason(code)
    assert skip_reason(left + number + right)
    assert skip_reason(code + separator + number)
    assert not skip_reason(code + " EXPORT LINE")


@given(st.text(ascii_uppercase, min_size=4, max_size=40))
def test_long_uppercase_words_are_translatable(word):
    assert not skip_reason(word)
    assert not skip_reason(word.title())
    for separator in (" ", "-", "/", "_"):
        assert not skip_reason("RATE" + separator + word)


def migrate(saved):
    with TemporaryDirectory() as tmp:
        ini = QSettings(str(Path(tmp) / "legacy.ini"), QSettings.IniFormat)
        for name, text in saved.items():
            ini.setValue("hotkey/" + name, text)
        result = stored_hotkeys(ini)
        ini.sync()
        del ini
        return result


valid = st.one_of(
    st.sampled_from(["", "alt+1", "ALT+t", "Alt+Num+2", "Alt+2", "F5", "Ctrl+Shift+F7"]),
    st.builds(
        str.__add__,
        st.sampled_from(["Alt+", "Ctrl+", "Ctrl+Alt+"]),
        st.sampled_from(list(digits + ascii_uppercase)),
    ),
)
invalid = st.sampled_from(["?", "Shift+A", "Ctrl+", "F25", "Ctrl+A, Ctrl+B", "损坏"])


@given(st.dictionaries(st.sampled_from(list(HOTKEY_DEFAULTS)), valid))
@example({"selection": "Alt+Num+2"})
@example({"document": "alt+t", "screenshot": "Alt+2", "selection": ""})
def test_saved_bindings_have_priority(saved):
    actual = migrate(saved)
    assert actual.keys() == HOTKEY_DEFAULTS.keys()
    assert all(actual[name] == text for name, text in saved.items())
    used = {parse_hotkey(text) for text in saved.values() if text}
    for name in actual.keys() - saved.keys():
        default = HOTKEY_DEFAULTS[name]
        if default and parse_hotkey(default) not in used:
            assert actual[name] == default
            used.add(parse_hotkey(actual[name]))
        else:
            assert actual[name] == ""


@given(
    st.dictionaries(st.sampled_from(list(HOTKEY_DEFAULTS)), invalid, min_size=1),
    st.sampled_from(["Ctrl+Shift+X", "F9", ""]),
)
@example({"selection": "Ctrl+", "document": "F25"}, "F9")
def test_corrupt_bindings_fall_back(saved, custom):
    assert migrate(saved) == HOTKEY_DEFAULTS
    saved["document"] = custom
    assert migrate(saved) == dict(HOTKEY_DEFAULTS, document=custom)


@pytest.mark.parametrize("name", ["pin", "screenshot", "selection"])
def test_corrupt_binding_yields_to_custom_key(name):
    actual = migrate({"document": HOTKEY_DEFAULTS[name], name: "?"})
    assert actual[name] == ""
    assert actual["document"] == HOTKEY_DEFAULTS[name]
