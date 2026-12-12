"""用离线响应验证供应链读数来自目标包、目标版本和指定项目。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_deps as vd  # noqa: E402


@pytest.fixture(autouse=True)
def separate_runs(monkeypatch):
    monkeypatch.setattr(vd, "SKIPPED_CHECKS", [])


def recent(**changes):
    return {"type": "recent_downloads", "package": "akshare", "data": {"last_month": 3_000_000}, **changes}


@pytest.mark.parametrize("reply", [
    recent(package="pytest"), recent(package=None), recent(type="overall_downloads"), recent(type=None),
    {"data": {"last_month": 999_999_999}}, {}, None,
    *(recent(data={"last_month": value}) for value in (
        None, "999999999", [], False, True, -1, 4_000_000.0, float("nan"), float("inf"),
    )),
])
def test_a_non_reading_is_never_reported_as_meeting_the_floor(reply, capsys):
    passed = vd.check_download_floor("akshare", fetch=lambda *args: reply)
    verdict, status, notes = vd.summarize([passed], vd.SKIPPED_CHECKS)
    assert verdict == "未生效" and status == 0
    assert vd.SKIPPED_CHECKS == ["akshare:下载量"]
    assert "D-030" in "".join(notes) and "[ OK ]" not in capsys.readouterr().out


@pytest.mark.parametrize("monthly,passes", [(0, False), (2_999_999, False), (3_000_000, True)])
def test_real_measurement_and_package_name_are_visible(monthly, passes, capsys):
    reply = recent(package="AKShare", data={"last_month": monthly})
    assert vd.check_download_floor("akshare", fetch=lambda *args: reply) is passes
    assert vd.SKIPPED_CHECKS == []
    out = capsys.readouterr().out
    assert f"{monthly:,}" in out
    if not passes:
        assert "akshare" in out and "3,000,000" in out


@pytest.mark.parametrize("url", [
    "https://github.com/yaml/pyyaml", "https://github.com/yaml/pyyaml.git/",
    "https://GitHub.com/YAML/PyYAML/issues", "https://github.com/yaml/pyyaml?tab=readme",
])
def test_upstream_matches_repository_and_its_own_pages(url):
    assert vd.matches_upstream(url, "github.com/yaml/pyyaml")


@pytest.mark.parametrize("url", [
    None, False, {}, "github.com/yaml/pyyaml", "https://example.org/github.com/yaml/pyyaml",
    "https://example.org/?source=https://github.com/yaml/pyyaml", "https://github.com/yaml/pyyaml-next",
    "https://github.com/yaml/pyyaml/../different", "https://other.github.com/yaml/pyyaml",
    "https://@github.com/yaml/pyyaml", "https://github.com/yaml/pyyaml.git-test",
    "http://github.com/yaml/pyyaml", "https://[bad", "https://github.com/yaml/pyyaml\n",
])
def test_unrelated_urls_and_free_text_cannot_confirm_repository_identity(url):
    assert not vd.matches_upstream(url, "github.com/yaml/pyyaml")


@pytest.mark.parametrize("identity", [
    {"name": "other", "version": "1.2"}, {"name": "pytest", "version": "1.1"},
    {}, {"name": 123, "version": "1.2"}, {"name": "pytest", "version": None},
])
def test_incorrect_release_identity_stops_before_reading_wheel_metadata(identity, monkeypatch, capsys):
    monkeypatch.setattr(vd, "installed_version", lambda name: "1.2")
    monkeypatch.setattr(vd, "_get_json", lambda url: {"info": identity})
    assert not vd.check_package("pytest", "cp311-cp311-", ["linux"])
    out = capsys.readouterr().out
    assert "[FAIL]" in out and "pytest" in out and "1.2" in out


def test_running_twice_does_not_carry_over_a_skip(monkeypatch, capsys):
    monkeypatch.setattr(vd, "declared_package_names", lambda: ["akshare"])
    monkeypatch.setattr(vd, "scan_installed_licenses", lambda: True)
    incoming = iter(({}, recent()))
    monkeypatch.setattr(vd, "check_package", lambda name, *args:
                        vd.check_download_floor(name, fetch=lambda *a: next(incoming)))
    assert vd.main() == 0
    assert "未生效" in capsys.readouterr().out
    assert vd.main() == 0
    assert capsys.readouterr().out.strip().endswith("供应链门禁：通过")


@pytest.mark.parametrize("url", [
    "https://github.com/yaml%2Fpyyaml", "https://github.com/yaml/pyyaml%2Fissues",
    "https://github.com/yaml/pyyaml/%2E%2E/different", "https://github.com/yaml/pyyaml/%5Cfoo",
])
def test_encoded_separators_do_not_establish_an_upstream(url):
    assert not vd.matches_upstream(url, "github.com/yaml/pyyaml")


def test_watched_skips_remain_visible_with_package_name_casing():
    assert vd.check_download_floor("AkShare", fetch=lambda *a: {})
    assert "D-030" in "".join(vd.summarize([True], vd.SKIPPED_CHECKS)[2])


@pytest.mark.parametrize("reply,status,notice", [
    ({}, 0, "::warning"), (recent(data={"last_month": 1_300_225}), 1, "::error"),
    (recent(), 0, None),
])
def test_actions_mentions_skips_and_failures_without_changing_verdict(reply, status, notice, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(vd, "declared_package_names", lambda: ["akshare"])
    monkeypatch.setattr(vd, "scan_installed_licenses", lambda: True)
    monkeypatch.setattr(vd, "check_package", lambda name, *args:
                        vd.check_download_floor(name, fetch=lambda *a: reply))
    assert vd.main() == status
    lines = capsys.readouterr().out.splitlines()
    messages = [line for line in lines if line.startswith("::")]
    if notice:
        assert len(messages) == 1 and messages[0].startswith(notice)
        assert "akshare" in messages[0] and "下载量" in messages[0]
        if status:
            assert "1,300,225" in messages[0] and "3,000,000" in messages[0]
        else:
            assert "未生效" in messages[0]
    else:
        assert not messages


def test_local_skips_keep_plain_text_output(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    vd.check_download_floor("akshare", fetch=lambda *a: {})
    assert "::warning" not in capsys.readouterr().out
