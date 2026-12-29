from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any

from sf_gates.common import load_config, resolve_tool_bin, run_cmd, run_cmd_bytes
from sf_gates.opal_contract import run_opal_contract
from sf_gates.pii_phi import run_pii_phi
from sf_gates.sql_contract import run_sql_contract
from sf_gates.static_suite import run_static_suite
from sf_gates.zero_comments import run_zero_comments

if os.name == "nt":
    import msvcrt
else:
    import fcntl

DEFAULT_MAX_SLOTS = 4
DEFAULT_ACQUIRE_TIMEOUT_S = 60.0
POLL_INTERVAL_S = 0.025
SKIP_DIRS = {
    ".venv",
    ".git",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    "venv",
    ".pytest_cache",
}


def _normalize_git_rel_path(raw: str) -> str:
    if os.name == "nt":
        return raw.replace("\\", "/")
    return raw


def _strip_leading_dot_slash(rel: str) -> str:
    cleaned = rel
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _resolve_max_slots(max_slots: int | None, config_path: str | Path | None) -> int:
    if max_slots is not None:
        return max(1, int(max_slots))
    try:
        cfg = load_config(config_path)
    except Exception:
        return DEFAULT_MAX_SLOTS
    for section in ("execution", "resource_governor"):
        block = cfg.get(section)
        if isinstance(block, dict) and block.get("max_parallel_local_verifiers") is not None:
            try:
                return max(1, int(block["max_parallel_local_verifiers"]))
            except (TypeError, ValueError):
                pass
    return DEFAULT_MAX_SLOTS


def _try_lock_fd(fd: int) -> bool:
    if os.name == "nt":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (BlockingIOError, OSError):
        return False


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


class VerifierSemaphore:
    def __init__(
        self,
        max_slots: int | None = None,
        *,
        acquire_timeout_s: float = DEFAULT_ACQUIRE_TIMEOUT_S,
        lock_dir: str | Path | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self.max_slots = _resolve_max_slots(max_slots, config_path)
        self.acquire_timeout_s = float(acquire_timeout_s)
        self.lock_dir = (
            Path(lock_dir).expanduser()
            if lock_dir is not None
            else Path(tempfile.gettempdir()) / "sf-gates-verifier-slots"
        )
        self.acquired_slot: int | None = None
        self.semaphore_wait_ms: int = 0
        self._fd: int | None = None
        self._slot: int | None = None

    def acquire(self) -> int:
        if self._fd is not None:
            raise RuntimeError("VerifierSemaphore is already acquired on this instance")
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        deadline = start + self.acquire_timeout_s
        while True:
            for slot in range(self.max_slots):
                slot_path = self.lock_dir / f"slot-{slot}.lock"
                fd = os.open(str(slot_path), os.O_CREAT | os.O_RDWR, 0o600)
                acquired = False
                transferred = False
                try:
                    if os.name == "nt":
                        try:
                            if os.fstat(fd).st_size == 0:
                                os.write(fd, b"0")
                        except OSError:
                            pass
                    acquired = _try_lock_fd(fd)
                    if acquired:
                        wait_ms = max(0, int((time.monotonic() - start) * 1000))
                        self._fd = fd
                        self._slot = slot
                        self.acquired_slot = slot
                        self.semaphore_wait_ms = wait_ms
                        transferred = True
                        return slot
                finally:
                    if not transferred:
                        if acquired:
                            _unlock_fd(fd)
                        os.close(fd)
            if time.monotonic() >= deadline:
                self.semaphore_wait_ms = max(0, int((time.monotonic() - start) * 1000))
                raise TimeoutError(
                    f"Timed out after {self.acquire_timeout_s}s waiting for verifier slot "
                    f"(max_slots={self.max_slots})"
                )
            time.sleep(POLL_INTERVAL_S)

    def release(self) -> None:
        fd = self._fd
        if fd is not None:
            try:
                _unlock_fd(fd)
            finally:
                try:
                    os.close(fd)
                finally:
                    self._fd = None
                    self._slot = None

    def __enter__(self) -> VerifierSemaphore:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _is_within_repo(candidate: Path, repo_root: Path) -> bool:
    resolved_repo = _safe_resolve(repo_root)
    resolved_cand = _safe_resolve(candidate)
    if resolved_repo is None or resolved_cand is None:
        return False
    return resolved_cand == resolved_repo or resolved_repo in resolved_cand.parents


def _logical_rel_within_repo(candidate: Path, repo_root: Path) -> str | None:
    resolved_repo = _safe_resolve(repo_root)
    if resolved_repo is None:
        return None
    norm_str = os.path.normpath(str(candidate))
    norm_path = Path(norm_str)
    try:
        rel_path = norm_path.relative_to(resolved_repo)
    except ValueError:
        return None
    if os.name == "nt":
        return rel_path.as_posix()
    return "/".join(rel_path.parts)


def _iter_python_files(repo_dir: Path) -> list[Path]:
    resolved_repo = _safe_resolve(repo_dir)
    if resolved_repo is None:
        return []
    result: list[Path] = []
    for root, dirs, files in os.walk(resolved_repo, followlinks=False):
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d in SKIP_DIRS:
                continue
            dir_path = Path(root) / d
            if dir_path.is_symlink() and not _is_within_repo(dir_path, resolved_repo):
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            file_path = Path(root) / name
            if not _is_within_repo(file_path, resolved_repo):
                continue
            try:
                is_file = file_path.is_file()
            except (OSError, RuntimeError):
                is_file = False
            if is_file:
                result.append(file_path)
    return result


def _module_candidates(rel_path: Path) -> set[str]:
    parts = list(rel_path.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return set()
    candidates: set[str] = {".".join(parts)}
    if parts[0] == "src" and len(parts) > 1:
        candidates.add(".".join(parts[1:]))
    return candidates


def _resolve_relative_import(file_modules: set[str], is_init: bool, level: int, module: str | None) -> set[str]:
    resolved: set[str] = set()
    for mod in file_modules:
        pkg_parts = mod.split(".") if is_init else mod.split(".")[:-1]
        if level - 1 > len(pkg_parts):
            continue
        base = pkg_parts[: len(pkg_parts) - (level - 1)] if level > 1 else pkg_parts
        if module:
            full = [*base, *module.split(".")]
        else:
            full = base
        if full:
            resolved.add(".".join(full))
    return resolved


def _extract_imports(file_path: Path, file_modules: set[str]) -> set[str]:
    try:
        source = file_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(source, filename=str(file_path))
    except (OSError, RuntimeError, SyntaxError, ValueError):
        return set()
    is_init = file_path.name == "__init__.py"
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                bases = _resolve_relative_import(file_modules, is_init, node.level, node.module)
                imported.update(bases)
                for base in bases:
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            imported.add(f"{base}.{alias.name}")
            elif node.module:
                imported.add(node.module)
                for alias in node.names:
                    if alias.name and alias.name != "*":
                        imported.add(f"{node.module}.{alias.name}")
    return imported


def _is_test_file(rel_posix: str) -> bool:
    name = Path(rel_posix).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _imports_match_targets(imports: set[str], target_modules: set[str]) -> bool:
    for imp in imports:
        if imp in target_modules:
            return True
        for target in target_modules:
            if imp.startswith(target + ".") or target.startswith(imp + "."):
                return True
    return False


def _normalize_deleted_rel(repo: Path, raw: str) -> str | None:
    rel_norm = _strip_leading_dot_slash(_normalize_git_rel_path(raw))
    if not rel_norm:
        return None
    candidate = repo / rel_norm
    if not _is_within_repo(candidate, repo):
        return None
    logical = _logical_rel_within_repo(candidate, repo)
    if logical:
        return logical
    resolved = _safe_resolve(candidate)
    if resolved is None:
        return None
    try:
        return resolved.relative_to(repo).as_posix() if os.name == "nt" else "/".join(resolved.relative_to(repo).parts)
    except ValueError:
        return None


def compute_python_blast_radius(
    repo_dir: Path,
    changed_rel_paths: list[str],
    deleted_rel_paths: list[str] | None = None,
) -> dict[str, list[str]]:
    repo = Path(repo_dir).expanduser().resolve()
    touched_files: list[str] = []
    touched_set: set[str] = set()
    extra_seed_rels: set[str] = set()
    for raw in changed_rel_paths:
        rel_norm = _strip_leading_dot_slash(_normalize_git_rel_path(raw))
        if not rel_norm:
            continue
        candidate = repo / rel_norm
        if not _is_within_repo(candidate, repo):
            continue
        resolved = _safe_resolve(candidate)
        if resolved is None:
            continue
        try:
            is_file = resolved.is_file()
        except (OSError, RuntimeError):
            continue
        if not is_file:
            continue
        logical_rel = _logical_rel_within_repo(candidate, repo)
        try:
            target_rel = (
                resolved.relative_to(repo).as_posix()
                if os.name == "nt"
                else "/".join(resolved.relative_to(repo).parts)
            )
        except ValueError:
            continue
        chosen_rel = logical_rel if logical_rel else target_rel
        if chosen_rel not in touched_set:
            touched_set.add(chosen_rel)
            touched_files.append(chosen_rel)
        if target_rel != chosen_rel:
            extra_seed_rels.add(target_rel)
    touched_files.sort()

    deleted_set: set[str] = set()
    for raw in deleted_rel_paths or []:
        rel_posix = _normalize_deleted_rel(repo, raw)
        if rel_posix and rel_posix not in touched_set:
            deleted_set.add(rel_posix)
    deleted_files = sorted(deleted_set)

    seed_modules: set[str] = set()
    seed_stems: set[str] = set()
    for rel_posix in [*touched_files, *sorted(extra_seed_rels), *deleted_files]:
        rel_path = Path(rel_posix)
        if rel_path.suffix == ".py":
            seed_modules.update(_module_candidates(rel_path))
            if rel_path.stem != "__init__":
                seed_stems.add(rel_path.stem)

    all_py_files = _iter_python_files(repo)
    imports_by_rel: dict[str, set[str]] = {}
    modules_by_rel: dict[str, set[str]] = {}
    for py_file in all_py_files:
        rel_obj = py_file.relative_to(repo)
        rel_posix = rel_obj.as_posix() if os.name == "nt" else "/".join(rel_obj.parts)
        file_modules = _module_candidates(rel_obj)
        modules_by_rel[rel_posix] = file_modules
        imports_by_rel[rel_posix] = _extract_imports(py_file, file_modules)

    reverse_importers_set: set[str] = set()
    mapped_tests_set: set[str] = set()

    for rel_posix in touched_files:
        if _is_test_file(rel_posix):
            mapped_tests_set.add(rel_posix)

    if seed_modules or seed_stems:
        visited_modules: set[str] = set(seed_modules)
        queue: deque[str] = deque(sorted(seed_modules))
        while queue:
            target_mod = queue.popleft()
            target_set = {target_mod}
            for rel_posix, imports in imports_by_rel.items():
                if not _imports_match_targets(imports, target_set):
                    continue
                if rel_posix not in touched_set:
                    reverse_importers_set.add(rel_posix)
                if _is_test_file(rel_posix):
                    mapped_tests_set.add(rel_posix)
                for mod in modules_by_rel.get(rel_posix, set()):
                    if mod not in visited_modules:
                        visited_modules.add(mod)
                        queue.append(mod)

        if seed_stems:
            for rel_posix in imports_by_rel:
                if not _is_test_file(rel_posix):
                    continue
                stem = Path(rel_posix).stem
                if any(stem == f"test_{t_stem}" or stem == f"{t_stem}_test" for t_stem in seed_stems):
                    mapped_tests_set.add(rel_posix)

    reverse_importers = sorted(reverse_importers_set)
    mapped_tests = sorted(mapped_tests_set)
    return {
        "touched_files": touched_files,
        "deleted_files": deleted_files,
        "reverse_importers": reverse_importers,
        "mapped_tests": mapped_tests,
    }


def _path_exists_safe(path: Path) -> bool:
    try:
        return path.exists()
    except (OSError, RuntimeError):
        return False


def _decode_git_path_token(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return _normalize_git_rel_path(raw)
    if os.name == "nt":
        decoded = raw.decode("utf-8", errors="surrogateescape")
    else:
        decoded = os.fsdecode(raw)
    return _normalize_git_rel_path(decoded)


def _decode_git_error_bytes(err: bytes, out: bytes, rc: int) -> str:
    raw = err or out
    text = raw.decode("utf-8", errors="replace").strip()
    return text or f"exit_code={rc}"


def _parse_porcelain_v1_z(repo: Path, stdout: bytes | str) -> tuple[list[str], list[str]]:
    existing: set[str] = set()
    deleted: set[str] = set()
    tokens: list[bytes | str] = stdout.split(b"\x00") if isinstance(stdout, bytes) else stdout.split("\x00")
    i = 0
    n = len(tokens)
    while i < n:
        entry = tokens[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        if isinstance(entry, bytes):
            header = entry[:3].decode("ascii", errors="replace")
            path_a = _decode_git_path_token(entry[3:])
        else:
            header = entry[:3]
            path_a = _decode_git_path_token(entry[3:])
        x = header[0]
        y = header[1]
        if x in ("R", "C") or y in ("R", "C"):
            old_path = ""
            if i < n:
                old_path = _decode_git_path_token(tokens[i])
                i += 1
            if old_path:
                deleted.add(old_path)
            if path_a:
                if y == "D" or not _path_exists_safe(repo / path_a):
                    deleted.add(path_a)
                else:
                    existing.add(path_a)
        elif x == "D" or y == "D":
            if path_a:
                deleted.add(path_a)
        else:
            if path_a:
                if _path_exists_safe(repo / path_a):
                    existing.add(path_a)
                else:
                    deleted.add(path_a)
    deleted.difference_update(existing)
    return sorted(existing), sorted(deleted)


def _parse_diff_name_status_z(repo: Path, stdout: bytes | str) -> tuple[list[str], list[str]]:
    existing: set[str] = set()
    deleted: set[str] = set()
    tokens: list[bytes | str] = stdout.split(b"\x00") if isinstance(stdout, bytes) else stdout.split("\x00")
    i = 0
    n = len(tokens)
    while i < n:
        status_tok = tokens[i]
        i += 1
        if not status_tok:
            continue
        status = status_tok.decode("ascii", errors="replace") if isinstance(status_tok, bytes) else status_tok
        if not status:
            continue
        code = status[0]
        if code in ("R", "C"):
            if i + 1 >= n:
                break
            old_path = _decode_git_path_token(tokens[i])
            new_path = _decode_git_path_token(tokens[i + 1])
            i += 2
            if old_path:
                deleted.add(old_path)
            if new_path:
                if _path_exists_safe(repo / new_path):
                    existing.add(new_path)
                else:
                    deleted.add(new_path)
        else:
            if i >= n:
                break
            path_a = _decode_git_path_token(tokens[i])
            i += 1
            if not path_a:
                continue
            if code == "D" or not _path_exists_safe(repo / path_a):
                deleted.add(path_a)
            else:
                existing.add(path_a)
    deleted.difference_update(existing)
    return sorted(existing), sorted(deleted)


def _resolve_commit_ref(git_bin: str, repo: Path, base_ref: str) -> tuple[str | None, str | None]:
    ref_clean = base_ref.strip()
    if not ref_clean or ref_clean.startswith("-"):
        return None, f"invalid_base_ref: '{base_ref}' is not a valid commit ref"
    rc_rev, out_rev, err_rev = run_cmd(
        [git_bin, "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref_clean}^{{commit}}"],
        cwd=repo,
        timeout=15,
    )
    resolved_sha = out_rev.strip()
    if rc_rev != 0 or not resolved_sha:
        detail = (err_rev or out_rev).strip() or f"exit_code={rc_rev}"
        return None, f"invalid_base_ref: '{base_ref}' does not resolve to a commit ({detail})"
    return resolved_sha, None


def _collect_git_changed_files(
    repo: Path,
    base_ref: str | None,
) -> tuple[list[str], list[str], str | None]:
    git_bin = resolve_tool_bin("git")

    if base_ref is not None:
        resolved_sha, ref_error = _resolve_commit_ref(git_bin, repo, base_ref)
        if ref_error is not None or resolved_sha is None:
            return [], [], ref_error or f"invalid_base_ref: '{base_ref}'"
        rc_diff, out_diff, err_diff = run_cmd_bytes(
            [git_bin, "-C", str(repo), "diff", "--name-status", "-z", resolved_sha, "--"],
            cwd=repo,
            timeout=15,
        )
        if rc_diff != 0:
            detail = _decode_git_error_bytes(err_diff, out_diff, rc_diff)
            return [], [], f"git diff failed for base_ref {base_ref}: {detail}"
        existing_diff, deleted_diff = _parse_diff_name_status_z(repo, out_diff)
        existing_set = set(existing_diff)
        deleted_set = set(deleted_diff)

        rc_untracked, out_untracked, err_untracked = run_cmd_bytes(
            [git_bin, "-C", str(repo), "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=repo,
            timeout=15,
        )
        if rc_untracked != 0:
            detail = _decode_git_error_bytes(err_untracked, out_untracked, rc_untracked)
            return [], [], f"git ls-files failed: {detail}"
        for raw in out_untracked.split(b"\x00"):
            if raw:
                norm = _decode_git_path_token(raw)
                if _path_exists_safe(repo / norm):
                    existing_set.add(norm)
        deleted_set.difference_update(existing_set)
        return sorted(existing_set), sorted(deleted_set), None

    rc_status, out_status, err_status = run_cmd_bytes(
        [git_bin, "-C", str(repo), "status", "--porcelain=v1", "-z", "-uall"],
        cwd=repo,
        timeout=15,
    )
    if rc_status != 0:
        detail = _decode_git_error_bytes(err_status, out_status, rc_status)
        return [], [], f"git status failed: {detail}"
    existing_status, deleted_status = _parse_porcelain_v1_z(repo, out_status)
    return existing_status, deleted_status, None


def _is_git_deleted_or_tracked(repo: Path, rel_posix: str) -> bool:
    git_bin = resolve_tool_bin("git")
    rc_ls, out_ls, _ = run_cmd(
        [git_bin, "-C", str(repo), "ls-files", "--error-unmatch", "--", rel_posix],
        cwd=repo,
        timeout=10,
    )
    if rc_ls == 0 and out_ls.strip():
        return True
    rc_head, _, _ = run_cmd(
        [git_bin, "-C", str(repo), "cat-file", "-e", f"HEAD:{rel_posix}"],
        cwd=repo,
        timeout=10,
    )
    return rc_head == 0


def _validate_and_normalize_explicit_paths(
    repo: Path,
    paths: list[str | Path],
) -> tuple[list[str], list[str], list[str]]:
    existing: set[str] = set()
    deleted: set[str] = set()
    errors: list[str] = []
    resolved_repo = _safe_resolve(repo)
    if resolved_repo is None:
        return [], [], [f"unresolvable_or_cyclic_path: repo root could not be resolved: {repo}"]
    for raw in paths:
        p = Path(raw).expanduser()
        candidate = p if p.is_absolute() else (resolved_repo / p)
        resolved = _safe_resolve(candidate)
        if resolved is None:
            errors.append(f"unresolvable_or_cyclic_path: {raw}")
            continue
        if resolved != resolved_repo and resolved_repo not in resolved.parents:
            errors.append(f"Explicit path escapes repo root: {raw}")
            continue
        logical_rel = _logical_rel_within_repo(candidate, resolved_repo)
        if logical_rel is None:
            errors.append(f"Explicit path escapes repo root: {raw}")
            continue
        try:
            is_symlink = candidate.is_symlink()
        except (OSError, RuntimeError):
            errors.append(f"unresolvable_or_cyclic_path: {raw}")
            continue
        try:
            is_file = resolved.is_file()
            exists = resolved.exists()
        except (OSError, RuntimeError):
            errors.append(f"unresolvable_or_cyclic_path: {raw}")
            continue
        if is_symlink and not exists:
            errors.append(f"unresolvable_or_cyclic_path: broken symlink {raw}")
            continue
        if is_file:
            existing.add(logical_rel)
        elif exists:
            errors.append(f"Explicit path is not a file: {raw}")
        elif _is_git_deleted_or_tracked(resolved_repo, logical_rel):
            deleted.add(logical_rel)
        else:
            errors.append(f"Explicit path does not exist and is not tracked in git: {raw}")
    deleted.difference_update(existing)
    return sorted(existing), sorted(deleted), errors


def _resolve_pytest_cmd(repo: Path) -> list[str]:
    if os.name == "nt":
        venv_pytest = repo / ".venv" / "Scripts" / "pytest.exe"
    else:
        venv_pytest = repo / ".venv" / "bin" / "pytest"
    if venv_pytest.is_file():
        return [str(venv_pytest)]
    return [sys.executable, "-m", "pytest"]


def _check_deleted_module_importers(
    repo: Path,
    deleted_py_files: list[str],
    reverse_importers: list[str],
) -> list[str]:
    deleted_modules: set[str] = set()
    for rel in deleted_py_files:
        deleted_modules.update(_module_candidates(Path(rel)))
    if not deleted_modules:
        return []
    broken: list[str] = []
    for rel in reverse_importers:
        file_path = repo / rel
        if not _is_within_repo(file_path, repo):
            continue
        try:
            is_file = file_path.is_file()
        except (OSError, RuntimeError):
            continue
        if not is_file:
            continue
        file_modules = _module_candidates(Path(rel))
        imports = _extract_imports(file_path, file_modules)
        if _imports_match_targets(imports, deleted_modules):
            broken.append(rel)
    return sorted(broken)


def _gate_summary(name: str, result: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {"name": name, "ok": bool(result.get("ok"))}
    if "violations" in result and isinstance(result["violations"], list):
        summary["violations_count"] = len(result["violations"])
    if "findings" in result and isinstance(result["findings"], list):
        summary["findings_count"] = len(result["findings"])
    if "failures" in result and isinstance(result["failures"], list):
        summary["failures_count"] = len(result["failures"])
    if "errors" in result and isinstance(result["errors"], list) and result["errors"]:
        summary["errors"] = result["errors"][:5]
    return summary


def run_verify_diff(
    *,
    repo_dir: str | Path | None = None,
    base_ref: str | None = None,
    paths: list[str | Path] | None = None,
    run_pytest: bool = True,
    pytest_timeout: int = 45,
    max_slots: int | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    repo = Path(repo_dir).expanduser().resolve() if repo_dir else Path.cwd().resolve()
    resolved_max_slots = _resolve_max_slots(max_slots, config_path)

    if paths is not None:
        existing_rel_paths, deleted_rel_paths, path_errors = _validate_and_normalize_explicit_paths(repo, paths)
        if path_errors:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "repo_dir": str(repo),
                "changed_count": 0,
                "changed_files": [],
                "deleted_files": [],
                "reverse_importers": [],
                "mapped_tests": [],
                "semaphore": {"slot": None, "max_slots": resolved_max_slots, "wait_ms": 0},
                "gates": [],
                "duration_ms": elapsed_ms,
                "error": path_errors[0],
                "errors": path_errors,
            }
    else:
        existing_rel_paths, deleted_rel_paths, git_error = _collect_git_changed_files(repo, base_ref)
        if git_error is not None:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "repo_dir": str(repo),
                "changed_count": 0,
                "changed_files": [],
                "deleted_files": [],
                "reverse_importers": [],
                "mapped_tests": [],
                "semaphore": {"slot": None, "max_slots": resolved_max_slots, "wait_ms": 0},
                "gates": [],
                "duration_ms": elapsed_ms,
                "error": git_error,
                "errors": [git_error],
            }

    if not existing_rel_paths and not deleted_rel_paths:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": True,
            "repo_dir": str(repo),
            "changed_count": 0,
            "changed_files": [],
            "deleted_files": [],
            "reverse_importers": [],
            "mapped_tests": [],
            "semaphore": {"slot": None, "max_slots": resolved_max_slots, "wait_ms": 0},
            "gates": [],
            "duration_ms": elapsed_ms,
            "errors": [],
        }

    blast = compute_python_blast_radius(repo, existing_rel_paths, deleted_rel_paths)
    touched_files = blast["touched_files"]
    deleted_files = blast["deleted_files"]
    reverse_importers = blast["reverse_importers"]
    mapped_tests = [
        rel
        for rel in blast["mapped_tests"]
        if _is_within_repo(repo / rel, repo) and _path_exists_safe(repo / rel) and (repo / rel).is_file()
    ]

    if not touched_files and not deleted_files:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": True,
            "repo_dir": str(repo),
            "changed_count": 0,
            "changed_files": [],
            "deleted_files": [],
            "reverse_importers": [],
            "mapped_tests": [],
            "semaphore": {"slot": None, "max_slots": resolved_max_slots, "wait_ms": 0},
            "gates": [],
            "duration_ms": elapsed_ms,
            "errors": [],
        }

    blast_rel = sorted(set(touched_files) | set(reverse_importers))
    blast_paths: list[str | Path] = [
        repo / rel
        for rel in blast_rel
        if _is_within_repo(repo / rel, repo) and _path_exists_safe(repo / rel) and (repo / rel).is_file()
    ]

    gate_summaries: list[dict[str, Any]] = []
    errors: list[str] = []
    all_ok = True

    with VerifierSemaphore(max_slots=max_slots, config_path=config_path) as sem:
        if blast_paths:
            zc_res = run_zero_comments(blast_paths)
            gate_summaries.append(_gate_summary("zero_comments", zc_res))
            if not zc_res.get("ok"):
                all_ok = False
                errors.append(
                    f"zero_comments failed ({zc_res.get('violation_count', len(zc_res.get('violations', [])))} violations)"
                )

            pii_res = run_pii_phi(blast_paths)
            gate_summaries.append(_gate_summary("pii_phi", pii_res))
            if not pii_res.get("ok"):
                all_ok = False
                errors.append(f"pii_phi failed ({len(pii_res.get('findings', []))} findings)")

            static_res = run_static_suite(repo_dir=repo, paths=blast_paths)
            gate_summaries.append(_gate_summary("static_suite", static_res))
            if not static_res.get("ok"):
                all_ok = False
                errors.append(f"static_suite failed ({len(static_res.get('failures', []))} failures)")

            try:
                from sf_gates.arch_boundaries import run_arch_boundaries

                arch_res = run_arch_boundaries(repo_dir=repo, paths=blast_paths, config_path=config_path)
                gate_summaries.append(_gate_summary("arch_boundaries", arch_res))
                if not arch_res.get("ok"):
                    all_ok = False
                    errors.append("arch_boundaries failed")
            except (ImportError, SyntaxError):
                pass

            try:
                from sf_gates.dune_contracts import run_ui_contract, scan_suppressions_and_unticketed_todos

                try:
                    _vd_cfg = load_config(config_path)
                except Exception:
                    _vd_cfg = {}
                _dune_cfg = _vd_cfg.get("dune_contracts", {}) if isinstance(_vd_cfg, dict) else {}
                _allow = _dune_cfg.get("allowlist") if isinstance(_dune_cfg, dict) else None
                sup_res = scan_suppressions_and_unticketed_todos(blast_paths, repo_dir=repo, allowlist=_allow)
                gate_summaries.append(_gate_summary("dune_suppressions", sup_res))
                if not sup_res.get("ok"):
                    all_ok = False
                    errors.append(
                        f"dune_suppressions failed ({sup_res.get('violation_count', len(sup_res.get('violations', [])))} violations)"
                    )
                _ui_exts = {".css", ".scss", ".tsx", ".jsx", ".html"}
                _ui_blast = [p for p in blast_paths if Path(p).suffix.lower() in _ui_exts]
                if _ui_blast and _dune_cfg.get("include_ui", True):
                    ui_res = run_ui_contract(_ui_blast, repo_dir=repo)
                    gate_summaries.append(_gate_summary("ui_contract", ui_res))
                    if not ui_res.get("ok"):
                        all_ok = False
                        errors.append(f"ui_contract failed ({ui_res.get('violation_count', 0)} violations)")
            except (ImportError, SyntaxError):
                pass

        try:
            from sf_gates.doc_sprawl import run_doc_sprawl

            doc_res = run_doc_sprawl(
                repo_dir=repo,
                base_ref=base_ref,
                config_path=config_path,
                check_cli_parity=False,
            )
            gate_summaries.append(_gate_summary("doc_sprawl", doc_res))
            if not doc_res.get("ok"):
                all_ok = False
                errors.append("doc_sprawl failed")
        except (ImportError, SyntaxError):
            pass

        sql_files = [rel for rel in touched_files if rel.lower().endswith(".sql")]
        for sql_rel in sql_files:
            sql_res = run_sql_contract(file_path=repo / sql_rel)
            gate_summaries.append(_gate_summary(f"sql_contract:{sql_rel}", sql_res))
            if not sql_res.get("ok"):
                all_ok = False
                errors.append(f"sql_contract failed for {sql_rel}")

        opal_files = [rel for rel in touched_files if rel.lower().endswith(".opal")]
        for opal_rel in opal_files:
            opal_res = run_opal_contract(file_path=repo / opal_rel)
            gate_summaries.append(_gate_summary(f"opal_contract:{opal_rel}", opal_res))
            if not opal_res.get("ok"):
                all_ok = False
                errors.append(f"opal_contract failed for {opal_rel}")

        deleted_py_files = [rel for rel in deleted_files if rel.endswith(".py")]
        if deleted_py_files:
            broken_importers = _check_deleted_module_importers(repo, deleted_py_files, reverse_importers)
            gate_summaries.append(
                {
                    "name": "deleted_module_imports",
                    "ok": len(broken_importers) == 0,
                    "deleted_modules": deleted_py_files,
                    "broken_importers": broken_importers,
                }
            )
            if broken_importers:
                all_ok = False
                errors.append(
                    f"deleted_module_imports failed: {', '.join(broken_importers)} still import deleted module(s)"
                )

        if run_pytest and mapped_tests:
            pytest_cmd = [*_resolve_pytest_cmd(repo), "-q", *mapped_tests]
            try:
                rc, out, err = run_cmd(pytest_cmd, cwd=repo, timeout=pytest_timeout)
                pytest_ok = rc == 0
                gate_summaries.append(
                    {
                        "name": "pytest",
                        "ok": pytest_ok,
                        "tests": mapped_tests,
                        "exit_code": rc,
                    }
                )
                if not pytest_ok:
                    all_ok = False
                    snippet = (out or err).strip().splitlines()
                    tail = snippet[-1] if snippet else f"exit_code={rc}"
                    errors.append(f"pytest failed: {tail[:200]}")
            except subprocess.TimeoutExpired:
                all_ok = False
                gate_summaries.append(
                    {
                        "name": "pytest",
                        "ok": False,
                        "tests": mapped_tests,
                        "timeout_s": pytest_timeout,
                    }
                )
                errors.append(f"pytest timed out after {pytest_timeout}s")

        slot_id = sem.acquired_slot
        slots = sem.max_slots
        wait_ms = sem.semaphore_wait_ms

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": all_ok,
        "repo_dir": str(repo),
        "changed_count": len(touched_files) + len(deleted_files),
        "changed_files": touched_files,
        "deleted_files": deleted_files,
        "reverse_importers": reverse_importers,
        "mapped_tests": mapped_tests,
        "semaphore": {"slot": slot_id, "max_slots": slots, "wait_ms": wait_ms},
        "gates": gate_summaries,
        "duration_ms": elapsed_ms,
        "errors": errors,
    }
