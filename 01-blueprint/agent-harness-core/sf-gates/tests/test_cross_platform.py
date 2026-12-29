from __future__ import annotations

import sqlite3
from pathlib import Path, PureWindowsPath

import pytest

from sf_gates import common


def test_sqlite_ro_uri_opens_real_db_and_formats_file_uri(tmp_path: Path) -> None:
    db_file = tmp_path / "sample.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('ok')")
        conn.commit()
    finally:
        conn.close()

    uri = common.sqlite_ro_uri(db_file)
    assert uri.startswith("file:///")
    assert uri.endswith("?mode=ro")

    ro_conn = sqlite3.connect(uri, uri=True)
    try:
        row = ro_conn.execute("SELECT name FROM items").fetchone()
        assert row == ("ok",)
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("INSERT INTO items (name) VALUES ('blocked')")
    finally:
        ro_conn.close()


def test_pure_windows_path_uri_format() -> None:
    win_uri = f"{PureWindowsPath('C:/Users/tester/.software-factory/trajectories.db').as_uri()}?mode=ro"
    assert win_uri == "file:///C:/Users/tester/.software-factory/trajectories.db?mode=ro"


def test_resolve_tool_bin_prefers_local_bin_and_supports_nt_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    tool_exe = local_bin / "gh.exe"
    tool_exe.write_text("stub", encoding="utf-8")

    monkeypatch.setattr(common, "HOME_DIR", tmp_path)
    monkeypatch.setattr(common.os, "name", "nt")
    monkeypatch.setattr(common.shutil, "which", lambda _name: "C:\\Program Files\\gh\\gh.exe")

    assert common.resolve_tool_bin("gh") == str(tool_exe)


def test_resolve_tool_bin_falls_back_to_which_on_nt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "HOME_DIR", tmp_path)
    monkeypatch.setattr(common.os, "name", "nt")
    monkeypatch.setattr(common.shutil, "which", lambda _name: "C:\\Tools\\git.exe")

    assert common.resolve_tool_bin("git") == "C:\\Tools\\git.exe"


def test_resolve_tool_bin_avoids_apple_clt_stub_on_darwin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)

    monkeypatch.setattr(common, "HOME_DIR", tmp_path)
    monkeypatch.setattr(common.os, "name", "posix")
    monkeypatch.setattr(common.sys, "platform", "darwin")
    monkeypatch.setattr(common.shutil, "which", lambda _name: "/usr/bin/git")

    assert common.resolve_tool_bin("git") == str(local_bin / "git")


def test_harness_agnostic_home_and_config_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "HOME_DIR", tmp_path)
    monkeypatch.delenv("SF_HARNESS_HOME", raising=False)
    monkeypatch.delenv("SF_HARNESS_HOME", raising=False)
    monkeypatch.delenv("SF_CONFIG_PATH", raising=False)
    monkeypatch.delenv("SF_CONFIG_PATH", raising=False)

    neutral = tmp_path / ".software-factory"
    neutral.mkdir(parents=True)
    cfg = neutral / "sf-config.toml"
    cfg.write_text('schema_version = 1\n', encoding="utf-8")

    assert common.resolve_harness_home() == neutral
    assert common.resolve_config_path() == cfg
    assert common.load_config()["schema_version"] == 1

    custom_home = tmp_path / "cursor-or-vscode-harness"
    custom_home.mkdir(parents=True)
    monkeypatch.setenv("SF_HARNESS_HOME", str(custom_home))
    assert common.resolve_harness_home() == custom_home
