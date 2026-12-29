from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from sf_gates.common import resolve_tool_bin, run_cmd
from sf_gates.verify_diff import VerifierSemaphore, compute_python_blast_radius, run_verify_diff


def _git(repo: Path, *args: str) -> None:
    git_bin = resolve_tool_bin("git")
    rc, out, err = run_cmd([git_bin, *args], cwd=repo, timeout=15)
    assert rc == 0, f"git {' '.join(args)} failed: {out} {err}"


def _init_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "core.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "service.py").write_text(
        "from pkg.core import add\n\ndef double_add(x: int, y: int) -> int:\n    return add(x, y) * 2\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "other.py").write_text(
        "def negate(x: int) -> int:\n    return -x\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_core.py").write_text(
        "from pkg.core import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_other.py").write_text(
        "from pkg.other import negate\n\ndef test_negate() -> None:\n    assert negate(4) == -4\n",
        encoding="utf-8",
    )

    _git(repo, "init")
    _git(repo, "config", "user.email", "local-test-user")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def test_verifier_semaphore_acquisition_contention_and_release(tmp_path: Path) -> None:
    lock_dir = tmp_path / "slots"
    sem1 = VerifierSemaphore(max_slots=2, acquire_timeout_s=2.0, lock_dir=lock_dir)
    sem2 = VerifierSemaphore(max_slots=2, acquire_timeout_s=2.0, lock_dir=lock_dir)
    sem3 = VerifierSemaphore(max_slots=2, acquire_timeout_s=0.15, lock_dir=lock_dir)

    with sem1:
        assert sem1.acquired_slot in (0, 1)
        with sem2:
            assert sem2.acquired_slot in (0, 1)
            assert sem1.acquired_slot != sem2.acquired_slot
            with pytest.raises(TimeoutError):
                with sem3:
                    pass

            delayed = VerifierSemaphore(max_slots=2, acquire_timeout_s=2.0, lock_dir=lock_dir)
            acquired_holder: list[int | None] = []

            def _release_later() -> None:
                time.sleep(0.08)
                sem2.release()

            t = threading.Thread(target=_release_later, daemon=True)
            t.start()
            with delayed:
                acquired_holder.append(delayed.acquired_slot)
                assert delayed.semaphore_wait_ms >= 30
            t.join(timeout=2.0)
            assert acquired_holder == [sem2.acquired_slot]

    sem_after = VerifierSemaphore(max_slots=2, acquire_timeout_s=1.0, lock_dir=lock_dir)
    with sem_after:
        assert sem_after.acquired_slot == 0


def test_compute_python_blast_radius_and_fast_verify_diff(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / "pkg" / "core.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b + 0\n",
        encoding="utf-8",
    )

    blast = compute_python_blast_radius(repo, ["pkg/core.py"])
    assert blast["touched_files"] == ["pkg/core.py"]
    assert "pkg/service.py" in blast["reverse_importers"]
    assert "tests/test_core.py" in blast["mapped_tests"]
    assert "tests/test_other.py" not in blast["mapped_tests"]

    result = run_verify_diff(repo_dir=repo, run_pytest=True, max_slots=2)
    assert result["ok"] is True, result
    assert result["changed_files"] == ["pkg/core.py"]
    assert "pkg/service.py" in result["reverse_importers"]
    assert result["mapped_tests"] == ["tests/test_core.py"]
    assert result["duration_ms"] < 2000
    assert result["semaphore"]["max_slots"] == 2
    assert result["semaphore"]["slot"] in (0, 1)
    pytest_gates = [g for g in result["gates"] if g["name"] == "pytest"]
    assert len(pytest_gates) == 1
    assert pytest_gates[0]["ok"] is True
    assert pytest_gates[0]["tests"] == ["tests/test_core.py"]


def test_verify_diff_clean_no_diff_fast_path(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    result = run_verify_diff(repo_dir=repo, run_pytest=True)
    assert result["ok"] is True
    assert result["changed_count"] == 0
    assert result["changed_files"] == []
    assert result["gates"] == []
    assert result["duration_ms"] < 2000


def test_verify_diff_detects_zero_comment_failure(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / "pkg" / "core.py").write_text(
        "# forbidden comment\ndef add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    result = run_verify_diff(repo_dir=repo, run_pytest=False)
    assert result["ok"] is False
    zc_gates = [g for g in result["gates"] if g["name"] == "zero_comments"]
    assert len(zc_gates) == 1
    assert zc_gates[0]["ok"] is False
    assert any("zero_comments" in err for err in result["errors"])


def test_verify_diff_auto_triggers_sql_contract(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    sql_file = repo / "query.sql"
    sql_file.write_text(
        "USE ROLE ACCOUNTADMIN;\nSELECT 1;\n",
        encoding="utf-8",
    )
    result = run_verify_diff(repo_dir=repo, run_pytest=False)
    assert result["ok"] is False
    sql_gates = [g for g in result["gates"] if g["name"] == "sql_contract:query.sql"]
    assert len(sql_gates) == 1
    assert sql_gates[0]["ok"] is False
    assert any("sql_contract" in err for err in result["errors"])

def test_verify_diff_deleted_module_transitive_two_hop_fails(tmp_path: Path) -> None:
    repo = tmp_path / "transitive_repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "helper.py").write_text(
        "def compute(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "service.py").write_text(
        "from pkg.helper import compute\n\ndef run_service(x: int) -> int:\n    return compute(x) * 2\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_service.py").write_text(
        "from pkg.service import run_service\n\ndef test_run_service() -> None:\n    assert run_service(3) == 8\n",
        encoding="utf-8",
    )

    _git(repo, "init")
    _git(repo, "config", "user.email", "local-test-user")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    (repo / "pkg" / "helper.py").unlink()

    result = run_verify_diff(repo_dir=repo, run_pytest=True, max_slots=2)
    assert result["ok"] is False, result
    assert "pkg/helper.py" in result["deleted_files"]
    assert "pkg/service.py" in result["reverse_importers"]
    assert "tests/test_service.py" in result["mapped_tests"]
    assert any("deleted_module_imports" in err or "pytest" in err for err in result["errors"])


def test_verify_diff_untracked_nested_directory_syntax_error_caught(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    nested = repo / "new_pkg" / "sub"
    nested.mkdir(parents=True)
    (nested / "mod.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

    result = run_verify_diff(repo_dir=repo, run_pytest=False, max_slots=2)
    assert result["ok"] is False, result
    assert "new_pkg/sub/mod.py" in result["changed_files"]
    static_gates = [g for g in result["gates"] if g["name"] == "static_suite"]
    assert len(static_gates) == 1
    assert static_gates[0]["ok"] is False


def test_verify_diff_invalid_base_ref_fails_closed(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    result = run_verify_diff(repo_dir=repo, base_ref="nonexistent-ref-xyz-999", run_pytest=False)
    assert result["ok"] is False, result
    assert "error" in result
    assert "nonexistent-ref-xyz-999" in result["error"]
    assert any("nonexistent-ref-xyz-999" in err for err in result["errors"])


def test_verify_diff_rejects_out_of_repo_symlink_and_explicit_escape_paths(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_test = outside_dir / "test_escape.py"
    outside_test.write_text(
        "from pkg.core import add\n\ndef test_escape() -> None:\n    assert False\n",
        encoding="utf-8",
    )
    escape_link = repo / "tests" / "test_escape.py"
    escape_link.symlink_to(outside_test)

    (repo / "pkg" / "core.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b + 0\n",
        encoding="utf-8",
    )

    blast = compute_python_blast_radius(repo, ["pkg/core.py"])
    assert "tests/test_escape.py" not in blast["mapped_tests"]

    result = run_verify_diff(repo_dir=repo, run_pytest=True, max_slots=2)
    assert result["ok"] is True, result
    assert "tests/test_escape.py" not in result["mapped_tests"]

    outside_file = outside_dir / "outside.py"
    outside_file.write_text("x = 1\n", encoding="utf-8")
    escape_result = run_verify_diff(repo_dir=repo, paths=["../outside/outside.py"], run_pytest=False)
    assert escape_result["ok"] is False
    assert any("escapes repo root" in err for err in escape_result["errors"])

    missing_result = run_verify_diff(repo_dir=repo, paths=["pkg/does_not_exist.py"], run_pytest=False)
    assert missing_result["ok"] is False
    assert any("does not exist" in err for err in missing_result["errors"])


def test_verifier_semaphore_exception_closes_fd_and_double_acquire_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from sf_gates import verify_diff as vd

    lock_dir = tmp_path / "slots"
    opened_fds: list[int] = []
    closed_fds: list[int] = []
    real_open = os.open
    real_close = os.close

    def _tracking_open(path: str, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        opened_fds.append(fd)
        return fd

    def _tracking_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    def _boom(_fd: int) -> bool:
        raise OSError("simulated lock backend failure")

    monkeypatch.setattr(vd.os, "open", _tracking_open)
    monkeypatch.setattr(vd.os, "close", _tracking_close)
    monkeypatch.setattr(vd, "_try_lock_fd", _boom)

    sem_fail = VerifierSemaphore(max_slots=1, acquire_timeout_s=1.0, lock_dir=lock_dir)
    with pytest.raises(OSError, match="simulated lock backend failure"):
        sem_fail.acquire()

    assert len(opened_fds) == 1
    assert closed_fds == opened_fds
    assert sem_fail._fd is None

    monkeypatch.undo()

    sem = VerifierSemaphore(max_slots=2, acquire_timeout_s=1.0, lock_dir=lock_dir)
    sem.acquire()
    try:
        with pytest.raises(RuntimeError, match="already acquired"):
            sem.acquire()
    finally:
        sem.release()
def test_verify_diff_base_ref_matching_tracked_file_and_leading_dash_fails_closed(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    tracked_as_ref = run_verify_diff(repo_dir=repo, base_ref="pkg/core.py", run_pytest=False)
    assert tracked_as_ref["ok"] is False, tracked_as_ref
    assert "invalid_base_ref" in tracked_as_ref.get("error", "")
    assert any("invalid_base_ref" in err for err in tracked_as_ref["errors"])

    dash_ref = run_verify_diff(repo_dir=repo, base_ref="--stat", run_pytest=False)
    assert dash_ref["ok"] is False, dash_ref
    assert "invalid_base_ref" in dash_ref.get("error", "")


def test_verify_diff_posix_backslash_filename_syntax_error_caught(tmp_path: Path) -> None:
    import os

    if os.name == "nt":
        pytest.skip("Backslash is a path separator on Windows")

    repo = _init_sample_repo(tmp_path)
    bad_file = repo / "bad\\name.py"
    bad_file.write_text("def broken(:\n    pass\n", encoding="utf-8")

    rc_sha, base_sha_out, _ = run_cmd([resolve_tool_bin("git"), "rev-parse", "HEAD"], cwd=repo, timeout=15)
    assert rc_sha == 0
    base_sha = base_sha_out.strip()

    res_status = run_verify_diff(repo_dir=repo, run_pytest=False, max_slots=2)
    assert res_status["ok"] is False, res_status
    assert "bad\\name.py" in res_status["changed_files"]
    static_gates = [g for g in res_status["gates"] if g["name"] == "static_suite"]
    assert len(static_gates) == 1
    assert static_gates[0]["ok"] is False

    res_base = run_verify_diff(repo_dir=repo, base_ref=base_sha, run_pytest=False, max_slots=2)
    assert res_base["ok"] is False, res_base
    assert "bad\\name.py" in res_base["changed_files"]


def test_verify_diff_explicit_in_repo_symlink_preserves_logical_path_and_handles_cycle(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    alias_link = repo / "pkg" / "alias.py"
    alias_link.symlink_to(repo / "pkg" / "core.py")

    res_alias = run_verify_diff(repo_dir=repo, paths=["pkg/alias.py"], run_pytest=True, max_slots=2)
    assert res_alias["ok"] is True, res_alias
    assert res_alias["changed_files"] == ["pkg/alias.py"]
    assert "pkg/service.py" in res_alias["reverse_importers"]
    assert "tests/test_core.py" in res_alias["mapped_tests"]

    loop_a = repo / "pkg" / "loop_a.py"
    loop_b = repo / "pkg" / "loop_b.py"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    res_loop = run_verify_diff(repo_dir=repo, paths=["pkg/loop_a.py"], run_pytest=False)
    assert res_loop["ok"] is False, res_loop
    assert any("unresolvable_or_cyclic_path" in err for err in res_loop["errors"])

    broken_link = repo / "pkg" / "dangling.py"
    broken_link.symlink_to(repo / "pkg" / "missing_target.py")
    res_dangling = run_verify_diff(repo_dir=repo, paths=["pkg/dangling.py"], run_pytest=False)
    assert res_dangling["ok"] is False, res_dangling
    assert any("unresolvable_or_cyclic_path" in err for err in res_dangling["errors"])


def test_verifier_semaphore_post_lock_clock_failure_cleans_up_fd_and_unlocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from sf_gates import verify_diff as vd

    lock_dir = tmp_path / "slots"
    opened_fds: list[int] = []
    closed_fds: list[int] = []
    unlocked_fds: list[int] = []
    real_open = os.open
    real_close = os.close
    real_unlock = vd._unlock_fd
    real_monotonic = vd.time.monotonic
    calls = {"count": 0}

    def _tracking_open(path: str, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        opened_fds.append(fd)
        return fd

    def _tracking_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    def _tracking_unlock(fd: int) -> None:
        unlocked_fds.append(fd)
        real_unlock(fd)

    def _flaky_monotonic() -> float:
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("simulated post-lock clock failure")
        return real_monotonic()

    monkeypatch.setattr(vd.os, "open", _tracking_open)
    monkeypatch.setattr(vd.os, "close", _tracking_close)
    monkeypatch.setattr(vd, "_unlock_fd", _tracking_unlock)
    monkeypatch.setattr(vd.time, "monotonic", _flaky_monotonic)

    sem_fail = VerifierSemaphore(max_slots=1, acquire_timeout_s=1.0, lock_dir=lock_dir)
    with pytest.raises(RuntimeError, match="simulated post-lock clock failure"):
        with sem_fail:
            pass

    assert len(opened_fds) == 1
    assert unlocked_fds == opened_fds
    assert closed_fds == opened_fds
    assert sem_fail._fd is None
    assert sem_fail._slot is None

    monkeypatch.undo()

    sem_after = VerifierSemaphore(max_slots=1, acquire_timeout_s=0.5, lock_dir=lock_dir)
    with sem_after:
        assert sem_after.acquired_slot == 0


def test_verify_diff_preserves_cr_in_filename_for_base_ref_and_status(tmp_path: Path) -> None:
    import os
    if os.name == "nt":
        pytest.skip("CR in filenames is not supported on Windows")
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@local")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "ok.py")
    _git(tmp_path, "commit", "-m", "init")

    cr_py = "weird\rfile.py"
    (tmp_path / cr_py).write_text("def broken(:\n    pass\n", encoding="utf-8")

    res_status = run_verify_diff(
        repo_dir=tmp_path,
        run_pytest=False,
        max_slots=1,
    )
    assert not res_status["ok"], res_status
    assert res_status["changed_count"] == 1
    assert cr_py in res_status["changed_files"]

    res_base = run_verify_diff(
        repo_dir=tmp_path,
        base_ref="HEAD",
        run_pytest=False,
        max_slots=1,
    )
    assert not res_base["ok"], res_base
    assert res_base["changed_count"] == 1
    assert cr_py in res_base["changed_files"]
