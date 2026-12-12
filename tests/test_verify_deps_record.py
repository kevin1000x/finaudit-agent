"""仅用内存 wheel 与临时安装目录检查 RECORD 比对覆盖率。"""

import base64
import csv
import hashlib
import io
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_deps as vd  # noqa: E402

INFO = "pytest-0.0.dist-info"
MODULE = "pytest/__init__.py"
FILES = {
    MODULE: b"version = '0.0'\n",
    "pytest/example,1.txt": b"sample",
    f"{INFO}/METADATA": b"Metadata-Version: 2.1\nName: pytest\nVersion: 0.0\n",
    f"{INFO}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}


def make_wheel(defect=None):
    data = io.BytesIO()
    rows = io.StringIO()
    writer = csv.writer(rows)
    with zipfile.ZipFile(data, "w") as wheel:
        for name, contents in FILES.items():
            payload = b"other content" if defect == "wrong_bytes" and name == MODULE else contents
            wheel.writestr(name, payload)
            digest = base64.urlsafe_b64encode(hashlib.sha256(contents).digest()).decode().rstrip("=")
            row = [name, "sha256=" + digest, len(contents)]
            if name == MODULE:
                if defect == "missing":
                    continue
                if defect == "duplicate":
                    writer.writerow(row)
                if defect == "blank":
                    row[1] = ""
            writer.writerow(row)
        if defect == "extra_row":
            writer.writerow(["pytest/not-in-wheel.py", "sha256=unused", 0])
        if defect != "missing_self":
            digest = "sha256=unused" if defect == "hashed_self" else ""
            writer.writerow([f"{INFO}/RECORD", digest, ""])
        if defect == "duplicate_self":
            writer.writerow([f"{INFO}/RECORD", "", ""])
        if defect != "missing_record":
            wheel.writestr(f"{INFO}/RECORD", rows.getvalue())
        if defect == "second_record":
            wheel.writestr("example-0.0.dist-info/RECORD", rows.getvalue())
    return data.getvalue()


@pytest.fixture
def check(tmp_path, monkeypatch):
    for name, contents in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    dist = SimpleNamespace(version="0.0", files=[*FILES, f"{INFO}/INSTALLER"], locate_file=tmp_path.joinpath)
    monkeypatch.setattr(vd, "distribution", lambda name: dist)
    monkeypatch.setattr(vd, "check_download_floor", lambda name: True)

    def run(defect=None):
        blob = make_wheel(defect)
        info = {
            "name": "pytest", "version": "0.0", "license": "MIT",
            "project_urls": {"Source": "https://github.com/pytest-dev/pytest"},
        }
        wheel = {
            "filename": "pytest-0.0-py3-none-any.whl", "packagetype": "bdist_wheel",
            "upload_time_iso_8601": "2020-01-01T00:00:00Z", "url": "https://example.invalid/package.whl",
            "digests": {"sha256": hashlib.sha256(blob).hexdigest()},
        }
        monkeypatch.setattr(vd, "_get_json", lambda url: {"info": info, "urls": [wheel]})
        monkeypatch.setattr(vd.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(blob))
        return vd.check_package("pytest", "cp311-cp311-", ["linux"])

    return run, dist


def test_all_published_files_verified_even_with_installer_extras(check, capsys):
    run, _ = check
    assert run()
    out = capsys.readouterr().out
    assert "全部一致" in out and "[FAIL]" not in out


@pytest.mark.parametrize("error", ["unlisted", "missing", "unreadable", "changed"])
def test_one_unverified_file_fails_the_package(check, error, capsys):
    run, dist = check
    file = dist.locate_file(MODULE)
    if error == "unlisted":
        dist.files.remove(MODULE)
    elif error == "missing":
        file.unlink()
    elif error == "unreadable":
        file.unlink()
        file.mkdir()
    else:
        file.write_bytes(b"changed")
    assert not run()
    out = capsys.readouterr().out
    assert MODULE in out and "[FAIL]" in out and "全部一致" not in out
    assert "3/4" in out


def test_unsupported_relocated_installation_is_disclosed(check, capsys):
    run, dist = check
    dist.files.remove(MODULE)
    dist.files.append("relocated/" + MODULE)
    assert not run()
    out = capsys.readouterr().out
    assert "同路径" in out and MODULE in out


def test_unreadable_installed_file_list_is_disclosed(check, monkeypatch, capsys):
    run, dist = check

    class Unreadable:
        version = dist.version

        @property
        def files(self):
            raise PermissionError()

    monkeypatch.setattr(vd, "distribution", lambda name: Unreadable())
    assert not run()
    out = capsys.readouterr().out
    assert "安装清单" in out and "PermissionError" in out


@pytest.mark.parametrize("defect", [
    "missing", "duplicate", "blank", "wrong_bytes", "missing_self", "duplicate_self",
    "missing_record", "second_record", "extra_row", "hashed_self",
])
def test_incomplete_or_ambiguous_wheel_record_fails_the_package(check, defect, capsys):
    run, _ = check
    assert not run(defect)
    out = capsys.readouterr().out
    assert "RECORD" in out and "[FAIL]" in out and "全部一致" not in out
