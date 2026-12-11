"""口径表已存在时，错误类型不能悄悄改变 D-045 的判断。"""

import pytest

from semantic_layer.basis_choice import DEFAULT_BASIS_CHOICE_FILENAME, load_basis_choices
from semantic_layer.resolve import Registry


@pytest.mark.parametrize(
    "document",
    [
        "",
        "null",
        "false",
        "[]",
        "[quick_ratio]",
        "{}",
        "definitions: null",
        "definitions: []",
        "definitions: false",
        "definitions: {null: {basis_is_a_choice: true}}",
        "definitions: {12: {basis_is_a_choice: true}}",
        "definitions: {' ': {basis_is_a_choice: true}}",
        "definitions: {quick_ratio: null}",
        "definitions: {quick_ratio: []}",
        "version: true\ndefinitions: {}",
        "version: null\ndefinitions: {}",
        "definitions: {}\ndefinitions: {}",
    ],
)
def test_损坏的口径表不会退化成空表或默认判断(tmp_path, document):
    path = tmp_path / DEFAULT_BASIS_CHOICE_FILENAME
    path.write_text(document, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_basis_choices(path)
    assert path.name in str(error.value)


@pytest.mark.parametrize("flag", ["'false'", "'true'", "null", "0", "1", "[]", "{}"])
def test_注册表拒绝用非布尔值判定口径(tmp_path, flag):
    path = tmp_path / DEFAULT_BASIS_CHOICE_FILENAME
    path.write_text(
        f"definitions:\n  quick_ratio: {{basis_is_a_choice: {flag}, why: 理由, quote: 引文}}",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="quick_ratio.*basis_is_a_choice"):
        Registry.load(tmp_path)


@pytest.mark.parametrize(
    "body,field",
    [
        ("{why: 理由}", "basis_is_a_choice"),
        ("{basis_is_a_choice: true, quote: 365}", "quote"),
        ("{basis_is_a_choice: true, quote: '  '}", "quote"),
        ("{basis_is_a_choice: false, quote: null, why: 理由}", "quote"),
        ("{basis_is_a_choice: false, why: [理由]}", "why"),
        ("{basis_is_a_choice: false, why: ''}", "why"),
        ("{basis_is_a_choice: true, quote: 引文, why: null}", "why"),
    ],
)
def test_显式坏值不能作为引文或解释(tmp_path, body, field):
    path = tmp_path / DEFAULT_BASIS_CHOICE_FILENAME
    path.write_text(f"definitions:\n  quick_ratio: {body}", encoding="utf-8")
    with pytest.raises(ValueError, match=f"quick_ratio.*{field}"):
        load_basis_choices(path)


def test_布尔值与可选文本按原值加载(tmp_path):
    path = tmp_path / DEFAULT_BASIS_CHOICE_FILENAME
    path.write_text(
        "definitions:\n"
        "  quick_ratio: {basis_is_a_choice: true, quote: ' 逐字引用 '}\n"
        "  current_ratio: {basis_is_a_choice: false, why: 理由}\n",
        encoding="utf-8",
    )
    table = load_basis_choices(path)
    assert table.is_a_choice("quick_ratio") is True
    assert table.quote_for("quick_ratio") == " 逐字引用 "
    assert table.entries["quick_ratio"].why is None
    assert table.is_a_choice("current_ratio") is False
    assert table.entries["current_ratio"].why == "理由"
    assert table.quote_for("current_ratio") is None
