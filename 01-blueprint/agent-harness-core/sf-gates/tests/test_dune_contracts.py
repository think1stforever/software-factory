from __future__ import annotations

import os
import stat
from datetime import date, timedelta
from pathlib import Path

from sf_gates.common import resolve_tool_bin, run_cmd
from sf_gates.dune_contracts import (
    check_dune_structural_rules,
    check_mojibake_and_exec_bits,
    run_dune_check,
    run_ui_contract,
    scan_suppressions_and_unticketed_todos,
    validate_ticketed_allowlist,
)

HASH = chr(35)


def test_validate_ticketed_allowlist_valid_invalid_wildcard_and_expired() -> None:
    future_date = (date.today() + timedelta(days=30)).isoformat()
    past_date = (date.today() - timedelta(days=2)).isoformat()
    valid, errors = validate_ticketed_allowlist(
        [
            {
                "path": "src/legacy.py",
                "ticket": f"AB{HASH}12345",
                "reason": "Legacy adapter scheduled for removal",
                "expires_on": future_date,
            },
            {
                "path": "src/bridge.ts",
                "ticket": "PROJ-42",
                "reason": "Temporary migration shim",
            },
            {
                "path": "src/*.py",
                "ticket": "GH-99",
                "reason": "Wildcard should fail",
            },
            {
                "path": "src/unticketed.py",
                "ticket": "none",
                "reason": "Missing valid ticket",
            },
            {
                "path": "src/expired.py",
                "ticket": "GH-77",
                "reason": "Expired exemption",
                "expires_on": past_date,
            },
            {
                "path": "src/no_reason.py",
                "ticket": "GH-78",
                "reason": "",
            },
        ]
    )
    assert set(valid.keys()) == {"src/legacy.py", "src/bridge.ts"}
    assert len(errors) == 4
    assert any("wildcard" in e for e in errors)
    assert any("invalid or missing ticket" in e for e in errors)
    assert any("expired on" in e for e in errors)
    assert any("missing non-empty 'reason'" in e for e in errors)


def test_scan_suppressions_and_unticketed_todos(tmp_path: Path) -> None:
    py_file = tmp_path / "src" / "service.py"
    py_file.parent.mkdir(parents=True)
    py_file.write_text(
        "def compute_total(val):\n"
        f"    return val + 1  {HASH} type: ignore\n"
        f"{HASH} TODO refactor loop\n"
        f"{HASH} FIXME(AB{HASH}5512) bounded retry\n",
        encoding="utf-8",
    )
    ts_file = tmp_path / "src" / "view.ts"
    ts_file.write_text(
        "export function renderItem(x: any) {\n"
        "  // @ts-ignore\n"
        "  return x.label;\n"
        "}\n"
        "// HACK(GH-404) workaround\n"
        "// XXX cleanup later\n",
        encoding="utf-8",
    )
    res = scan_suppressions_and_unticketed_todos([tmp_path], repo_dir=tmp_path)
    assert not res["ok"]
    assert res["violation_count"] == 4
    rules = [v["rule"] for v in res["violations"]]
    assert rules.count("suppression_ban") == 2
    assert rules.count("unticketed_todo") == 2
    sup_violations = [v for v in res["violations"] if v["rule"] == "suppression_ban"]
    assert all(v["severity"] == "MUST_REFACTOR" for v in sup_violations)
    assert any(v["symbol"] == "compute_total" and "compute_total" in v["remediation"] for v in sup_violations)
    assert any(v["symbol"] == "renderItem" and "renderItem" in v["remediation"] for v in sup_violations)

    exempt_res = scan_suppressions_and_unticketed_todos(
        [tmp_path],
        repo_dir=tmp_path,
        allowlist=[
            {"path": "src/service.py", "ticket": f"AB{HASH}9001", "reason": "Scheduled cleanup"},
            {"path": "src/view.ts", "ticket": "GH-101", "reason": "Scheduled cleanup"},
        ],
    )
    assert exempt_res["ok"]
    assert exempt_res["violation_count"] == 0


def test_rule3_multi_writer_state_collision(tmp_path: Path) -> None:
    mod_a = tmp_path / "pkg" / "writer_a.py"
    mod_b = tmp_path / "pkg" / "writer_b.py"
    mod_a.parent.mkdir(parents=True)
    mod_a.write_text('import os\nos.environ["SHARED_MODE"] = "fast"\n', encoding="utf-8")
    mod_b.write_text('import os\nos.environ["SHARED_MODE"] = "safe"\n', encoding="utf-8")
    ts_a = tmp_path / "web" / "a.ts"
    ts_b = tmp_path / "web" / "b.ts"
    ts_a.parent.mkdir(parents=True)
    ts_a.write_text('localStorage.setItem("auth_token", "1");\n', encoding="utf-8")
    ts_b.write_text('localStorage.setItem("auth_token", "2");\n', encoding="utf-8")

    res = check_dune_structural_rules(tmp_path)
    assert not res["ok"]
    collisions = [v for v in res["violations"] if v["kind"] == "multi_writer_state_collision"]
    assert len(collisions) == 2
    keys = {(c["store"], c["key"]) for c in collisions}
    assert ("env", "SHARED_MODE") in keys
    assert ("localStorage", "auth_token") in keys
    for c in collisions:
        assert "single owner module" in c["remediation"]

    exempt = check_dune_structural_rules(
        tmp_path,
        allowlist=[
            {"path": "pkg/writer_b.py", "ticket": "ENG-12", "reason": "Legacy writer"},
            {"path": "web/b.ts", "ticket": "ENG-13", "reason": "Legacy writer"},
        ],
    )
    assert not any(v["kind"] == "multi_writer_state_collision" for v in exempt["violations"])


def test_rule4_barrel_god_file_switch_sprawl_and_duplicates(tmp_path: Path) -> None:
    barrel = tmp_path / "src" / "index.ts"
    barrel.parent.mkdir(parents=True)
    barrel.write_text('export * from "./featureA";\n', encoding="utf-8")

    dts = tmp_path / "src" / "index.d.ts"
    dts.write_text('export * from "./types";\n', encoding="utf-8")

    router = tmp_path / "src" / "router.py"
    branches = ["def dispatch(cmd):\n", "    if cmd == '0':\n", "        return 0\n"]
    for i in range(1, 17):
        branches.append(f"    elif cmd == '{i}':\n")
        branches.append(f"        return {i}\n")
    router.write_text("".join(branches), encoding="utf-8")

    god = tmp_path / "src" / "monolith.py"
    god.write_text("\n".join(f"x_{i} = {i}" for i in range(60)) + "\n", encoding="utf-8")

    shared_block = "\n".join(
        [
            "def process_record(item):",
            "    total = 0",
            "    for part in item:",
            "        value = int(part) * 2",
            "        if value > 10:",
            "            total += value - 3",
            "        else:",
            "            total += value + 1",
            "    normalized = total / 4",
            "    return normalized",
        ]
    )
    dup_a = tmp_path / "src" / "alpha.py"
    dup_b = tmp_path / "src" / "beta.py"
    dup_a.write_text(shared_block + "\n", encoding="utf-8")
    dup_b.write_text(shared_block + "\n", encoding="utf-8")

    res = check_dune_structural_rules(tmp_path, duplicate_window_lines=10, god_file_max_lines=50)
    assert not res["ok"]
    kinds = {v["kind"] for v in res["violations"]}
    assert "barrel_reexport" in kinds
    assert "switch_sprawl" in kinds
    assert "god_file" in kinds
    assert "duplicate_code_block" in kinds
    barrel_files = [v["file"] for v in res["violations"] if v["kind"] == "barrel_reexport"]
    assert barrel_files == ["src/index.ts"]


def test_mojibake_bom_fix_and_git_exec_bits(tmp_path: Path) -> None:
    git_bin = resolve_tool_bin("git")
    rc, _, _ = run_cmd([git_bin, "init"], cwd=tmp_path)
    assert rc == 0
    run_cmd([git_bin, "config", "user.name", "CI Runner"], cwd=tmp_path)
    run_cmd([git_bin, "config", "user.email", "ci" + "@" + "local"], cwd=tmp_path)

    bom_file = tmp_path / "config.json"
    bom_file.write_bytes(b"\xef\xbb\xbf" + b'{"ok": true}\n')

    broken_text = "Smart dash \u2014 fixed".encode("utf-8").decode("cp1252")
    moji_file = tmp_path / "notes.md"
    moji_file.write_text(broken_text, encoding="utf-8")

    sh_file = tmp_path / "run.sh"
    sh_file.write_text(f"{HASH}!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    run_cmd([git_bin, "add", "run.sh"], cwd=tmp_path)
    run_cmd([git_bin, "update-index", "--chmod=-x", "run.sh"], cwd=tmp_path)

    before = check_mojibake_and_exec_bits(tmp_path, fix_mojibake=False)
    assert not before["ok"]
    kinds = {v["kind"] for v in before["violations"]}
    assert {"utf8_bom", "mojibake", "non_executable_shell_script"} <= kinds

    fixed = check_mojibake_and_exec_bits(tmp_path, fix_mojibake=True)
    assert "config.json" in fixed["fixed_files"]
    assert "notes.md" in fixed["fixed_files"]
    assert not bom_file.read_bytes().startswith(b"\xef\xbb\xbf")
    assert moji_file.read_text(encoding="utf-8") == "Smart dash \u2014 fixed"
    assert any(v["kind"] == "non_executable_shell_script" for v in fixed["violations"])

    run_cmd([git_bin, "update-index", "--chmod=+x", "run.sh"], cwd=tmp_path)
    clean = check_mojibake_and_exec_bits(tmp_path, fix_mojibake=False)
    assert clean["ok"]
    assert clean["violation_count"] == 0


def test_run_ui_contract_flags_slop_and_unlabeled_interactive(tmp_path: Path) -> None:
    css_file = tmp_path / "app.css"
    css_file.write_text(
        ".hero {\n"
        f"  background-color: {HASH}F4F1EA;\n"
        f"  background-image: linear-gradient(135deg, {HASH}6366f1, {HASH}8b5cf6);\n"
        "}\n",
        encoding="utf-8",
    )
    tsx_file = tmp_path / "App.tsx"
    tsx_file.write_text(
        "export function App() {\n"
        "  return (\n"
        "    <div>\n"
        '      <svg><filter id="n"><feTurbulence type="fractalNoise" /></filter></svg>\n'
        "      <button onClick={() => {}}><svg /></button>\n"
        '      <input type="text" />\n'
        '      <input type="hidden" value="tok" />\n'
        '      <button data-action-id="save">Save</button>\n'
        '      <a href="/home">Home</a>\n'
        "    </div>\n"
        "  );\n"
        "}\n",
        encoding="utf-8",
    )
    res = run_ui_contract([tmp_path], repo_dir=tmp_path)
    assert not res["ok"]
    kinds = [v["kind"] for v in res["violations"]]
    assert "near_cream_background" in kinds
    assert "generic_purple_indigo_gradient" in kinds
    assert "nightglass_noise" in kinds
    assert kinds.count("unlabeled_interactive_element") == 2


def test_run_dune_check_unified_runner(tmp_path: Path) -> None:
    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text(
        "[dune_contracts]\n"
        "duplicate_window_lines = 10\n"
        "god_file_max_lines = 1200\n"
        "include_ui = true\n",
        encoding="utf-8",
    )
    clean_py = tmp_path / "src" / "clean.py"
    clean_py.parent.mkdir(parents=True)
    clean_py.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    clean_html = tmp_path / "src" / "index.html"
    clean_html.write_text(
        '<button data-action-id="go">Go</button>\n',
        encoding="utf-8",
    )
    res = run_dune_check(repo_dir=tmp_path, config_path=cfg_path)
    assert res["ok"]
    assert res["violation_count"] == 0
    assert res["mojibake"]["ok"]
    assert res["structural"]["ok"]
    assert res["suppressions"]["ok"]
    assert res["ui"]["ok"]


def test_fix_mojibake_skips_symlinks_and_preserves_exec_mode(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()

    external_target = outside / "external.md"
    broken_text = "Smart dash \u2014 fixed".encode("utf-8").decode("cp1252")
    external_bytes = b"\xef\xbb\xbf" + broken_text.encode("utf-8")
    external_target.write_bytes(external_bytes)

    link_path = repo / "linked.md"
    os.symlink(external_target, link_path)

    exec_script = repo / "tool.sh"
    exec_script.write_bytes(b"\xef\xbb\xbf" + f"{HASH}!/usr/bin/env bash\necho ok\n".encode("utf-8"))
    if os.name == "posix":
        os.chmod(exec_script, 0o755)

    res = check_mojibake_and_exec_bits(repo, fix_mojibake=True)
    assert "linked.md" not in res["fixed_files"]
    assert external_target.read_bytes() == external_bytes
    assert "tool.sh" in res["fixed_files"]
    assert not exec_script.read_bytes().startswith(b"\xef\xbb\xbf")
    if os.name == "posix":
        assert stat.S_IMODE(exec_script.stat().st_mode) == 0o755


def test_run_ui_contract_empty_paths_defaults_to_repo_dir_and_dune_check_defaults_ui_on(tmp_path: Path) -> None:
    css_file = tmp_path / "styles.css"
    css_file.write_text(
        ".banner {\n"
        f"  background-color: {HASH}F4F1EA;\n"
        "}\n",
        encoding="utf-8",
    )
    ui_res = run_ui_contract([], repo_dir=tmp_path)
    assert ui_res["files_scanned"] == 1
    assert not ui_res["ok"]
    assert any(v["kind"] == "near_cream_background" for v in ui_res["violations"])

    cfg_path = tmp_path / "sf-config.toml"
    cfg_path.write_text("[dune_contracts]\nduplicate_window_lines = 10\n", encoding="utf-8")
    dune_res = run_dune_check(repo_dir=tmp_path, config_path=cfg_path)
    assert dune_res["ui"]["files_scanned"] == 1
    assert not dune_res["ui"]["ok"]
    assert not dune_res["ok"]
