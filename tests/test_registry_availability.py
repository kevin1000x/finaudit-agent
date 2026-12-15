"""词表故障是部署错误，不能伪装成指标未定义或定义不合规。"""

import json
from pathlib import Path

import pytest
import yaml

from semantic_layer.__main__ import main
from semantic_layer.resolve import RefusalCode, resolve_metric
from semantic_layer.vocabulary import load_vocabulary
from service import api


ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "metrics"
QUERY = "600519 2023 年毛利率"
BROKEN = [
    None, "", "flags: []", "flags: null", "flags: 3", "flags: [",
    "flags: !!bool foo", 'flags: !!int ""', "flags: !!timestamp foo", "flags: " + "[" * 800,
]


@pytest.fixture
def directory(tmp_path, monkeypatch):
    folder = tmp_path / "metrics"
    folder.mkdir()
    definition = METRICS / "gross_profit_margin.yaml"
    (folder / definition.name).write_bytes(definition.read_bytes())
    monkeypatch.setattr(api, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(api, "_provider", lambda: None)
    monkeypatch.setattr(api.cov, "SOURCE_DIRS", (("real", ROOT / "data/extracted"),))
    api._registry.cache_clear()
    try:
        yield folder
    finally:
        api._registry.cache_clear()


@pytest.mark.parametrize("contents", BROKEN)
def test_bad_vocabulary_preserves_coverage_without_advertising_metrics(directory, contents):
    if contents is not None:
        (directory / "_flags.yaml").write_text(contents, encoding="utf-8")
    status, body = api.coverage_endpoint()
    assert status == 200 and body["rows"] and body["metrics"] == []
    assert "暂不可用" in body["notice"]
    for status, result in (
        api.answer_endpoint({"question": QUERY}), api.verify_endpoint({"text": QUERY}),
    ):
        assert status == 503 and "暂不可用" in result["detail"]
        assert str(directory) not in result["detail"]


@pytest.mark.parametrize("contents", BROKEN)
def test_cli_and_resolver_distinguish_vocabulary_errors_from_business_refusal(directory, contents, capsys):
    if contents is not None:
        (directory / "_flags.yaml").write_text(contents, encoding="utf-8")
    for command in (["validate"], ["resolve", "毛利率"]):
        assert main(command + ["--metrics-dir", str(directory), "--json"]) == 2
        output = capsys.readouterr()
        assert "词表" in output.err and not output.out
    assert resolve_metric("毛利率", directory).code == RefusalCode.UNAVAILABLE
    # explain 只展示定义，词表读不到时仍应提供原始标记名。
    assert main(["explain", "gross_profit_margin", "--metrics-dir", str(directory)]) == 0
    assert "restated" in capsys.readouterr().out


def test_validate_honors_explicit_vocabulary(directory):
    assert main(["validate", "--metrics-dir", str(directory),
                 "--vocabulary", str(METRICS / "_flags.yaml")]) == 0


def test_nonconformant_definition_with_valid_vocabulary_is_a_business_refusal(directory, capsys):
    (directory / "_flags.yaml").write_bytes((METRICS / "_flags.yaml").read_bytes())
    (directory / "bad.yaml").write_text("metric_id: bad\nversion: 2\n", encoding="utf-8")
    assert main(["resolve", "bad", "--metrics-dir", str(directory), "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "DEFINITION_NONCONFORMANT"
    assert resolve_metric("bad", directory).code == RefusalCode.DEFINITION_NONCONFORMANT


def test_alias_conflicts_remain_distinct_from_vocabulary_errors(directory):
    (directory / "_flags.yaml").write_bytes((METRICS / "_flags.yaml").read_bytes())
    (directory / "other.yaml").write_text("metric_id: other\naliases: [毛利率]\n", encoding="utf-8")
    assert resolve_metric("毛利率", directory).code == RefusalCode.ALIAS_AMBIGUOUS


def test_explain_file_uses_its_sibling_vocabulary_by_default(directory, capsys):
    content = yaml.safe_load((METRICS / "_flags.yaml").read_bytes())
    restated = next(f for f in content["flags"] if f["name"] == "restated")
    restated["description"] = "与指定定义文件配套的释义"
    (directory / "_flags.yaml").write_text(yaml.safe_dump(content), encoding="utf-8")
    target = str(directory / "gross_profit_margin.yaml")
    assert main(["explain", target]) == 0
    assert "与指定定义文件配套的释义" in capsys.readouterr().out
    assert main(["explain", target, "--metrics-dir", str(METRICS)]) == 0
    assert "与指定定义文件配套的释义" not in capsys.readouterr().out


def test_evidence_uses_the_registry_snapshot_even_if_the_vocabulary_changes(directory):
    path = directory / "_flags.yaml"
    content = yaml.safe_load((METRICS / "_flags.yaml").read_bytes())
    restated = next(f for f in content["flags"] if f["name"] == "restated")
    restated["description"] = "本次登记的重述说明"
    path.write_text(yaml.safe_dump(content, allow_unicode=True), encoding="utf-8")
    assert api.coverage_endpoint()[1]["metrics"]
    # 先读注册表，再更换磁盘上的释义，不能将两个版本拼进同一份证据。
    path.write_bytes((METRICS / "_flags.yaml").read_bytes())
    for status, result in (
        api.answer_endpoint({"question": QUERY}), api.verify_endpoint({"text": QUERY + "91.96%"}),
    ):
        assert status == 200 and "本次登记的重述说明" in result["page"]
    api._registry.cache_clear()
    assert "本次登记的重述说明" not in api.answer_endpoint({"question": QUERY})[1]["page"]


@pytest.mark.parametrize(("key", "bad"), [
    ("name", []), ("scope", {}), ("description", True), ("description", " "),
    ("introduced_by", None), ("vocabulary_version", None), ("vocabulary_version", True),
])
def test_ill_typed_vocabulary_fails_at_load_time(tmp_path, key, bad):
    doc = yaml.safe_load((METRICS / "_flags.yaml").read_bytes())
    target = doc if key == "vocabulary_version" else doc["flags"][0]
    target[key] = bad
    path = tmp_path / "_flags.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        load_vocabulary(path)


def test_two_entries_cannot_supply_different_meanings_for_one_flag(tmp_path):
    doc = yaml.safe_load((METRICS / "_flags.yaml").read_bytes())
    doc["flags"].append(dict(doc["flags"][0], affects_comparability=False))
    path = tmp_path / "_flags.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="重复"):
        load_vocabulary(path)


def test_repeated_key_cannot_silently_disable_a_comparability_warning(tmp_path):
    path = tmp_path / "_flags.yaml"
    path.write_text(
        "flags:\n  - name: restated\n    scope: definition\n    description: 重述\n"
        "    introduced_by: test\n    affects_comparability: true\n    affects_comparability: false\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复"):
        load_vocabulary(path)


@pytest.mark.parametrize("row", ["version: !!timestamp test", "version: !!bool 42", "version: 1\nversion: 2"])
def test_invalid_definition_cannot_replace_a_value_or_abort_validation(tmp_path, row):
    from semantic_layer.definition import load_definition

    path = tmp_path / "bad.yaml"
    path.write_text("metric_id: sample\n" + row, encoding="utf-8")
    assert load_definition(path).parse_error


def test_empty_metric_directory_is_not_a_business_refusal(tmp_path, capsys):
    (tmp_path / "_flags.yaml").write_bytes((METRICS / "_flags.yaml").read_bytes())
    assert resolve_metric("毛利率", tmp_path).code is RefusalCode.UNAVAILABLE
    assert main(["resolve", "毛利率", "--metrics-dir", str(tmp_path)]) == 2
    assert "定义" in capsys.readouterr().err


def test_aliases_follow_the_snapshot_after_a_cache_refresh(directory):
    (directory / "_flags.yaml").write_bytes((METRICS / "_flags.yaml").read_bytes())
    original = api._registry()
    assert "毛利润率" in api._aliases()
    target = directory / "gross_profit_margin.yaml"
    target.write_text(target.read_text(encoding="utf-8").replace("毛利润率", "新别名"), encoding="utf-8")
    api._flags.cache_clear()
    assert "新别名" in api._aliases() and "毛利润率" not in api._aliases()
    assert "毛利润率" in api._aliases(original)
    assert "新别名" not in api._aliases(original)


@pytest.mark.parametrize("bad_id", ["[]", "[name]", "{a: true}", "3"])
def test_invalid_metric_ids_do_not_hide_behind_a_valid_alias(directory, bad_id, capsys):
    (directory / "_flags.yaml").write_bytes((METRICS / "_flags.yaml").read_bytes())
    (directory / "invalid.yaml").write_text(f"metric_id: {bad_id}\naliases: [错误]\n", encoding="utf-8")
    assert api.answer_endpoint({"question": QUERY})[0] == 503
    assert main(["resolve", "毛利率", "--metrics-dir", str(directory)]) == 2
    assert "定义" in capsys.readouterr().err
