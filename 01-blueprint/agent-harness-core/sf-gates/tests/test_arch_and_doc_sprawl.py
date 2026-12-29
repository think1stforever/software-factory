from __future__ import annotations

from pathlib import Path

from sf_gates.arch_boundaries import run_arch_boundaries
from sf_gates.common import resolve_tool_bin, run_cmd
from sf_gates.doc_sprawl import run_doc_sprawl


def _init_git_repo(repo_dir: Path) -> None:
    git_bin = resolve_tool_bin("git")
    rc, _, err = run_cmd([git_bin, "init"], cwd=repo_dir)
    assert rc == 0, err
    run_cmd([git_bin, "config", "user.email", "ci-bot"], cwd=repo_dir)
    run_cmd([git_bin, "config", "user.name", "CI Bot"], cwd=repo_dir)


def test_arch_pure_role_blocks_subprocess_network_and_os_mutation(tmp_path: Path) -> None:
    bad_pure_py = tmp_path / "calc_pure.py"
    bad_pure_py.write_text(
        "import subprocess\n"
        "import shutil\n"
        "import os\n"
        "def run_bad():\n"
        "    shutil.rmtree('/tmp/nope')\n"
        "    os.system('echo hi')\n"
        "    return subprocess.run(['echo', 'ok'])\n",
        encoding="utf-8",
    )
    bad_pure_go = tmp_path / "domain" / "worker.go"
    bad_pure_go.parent.mkdir(parents=True)
    bad_pure_go.write_text(
        'package domain\n'
        'import (\n'
        '    "net/http"\n'
        '    "os/exec"\n'
        ')\n',
        encoding="utf-8",
    )
    clean_pure = tmp_path / "pure" / "math_ops.py"
    clean_pure.parent.mkdir(parents=True)
    clean_pure.write_text(
        "import math\n"
        "def hypotenuse(a: float, b: float) -> float:\n"
        "    return math.hypot(a, b)\n",
        encoding="utf-8",
    )

    result = run_arch_boundaries(repo_dir=tmp_path)
    assert not result["ok"]
    assert result["files_scanned"] == 3
    assert result["role_summary"]["pure"] == 3

    rules = {v["rule"] for v in result["violations"]}
    assert "pure_role_forbidden_import" in rules
    assert "pure_role_forbidden_call" in rules
    violated_files = {Path(v["file"]).name for v in result["violations"]}
    assert "calc_pure.py" in violated_files
    assert "worker.go" in violated_files
    assert "math_ops.py" not in violated_files


def test_arch_readonly_role_blocks_destructive_commands_and_imports(tmp_path: Path) -> None:
    cfg_file = tmp_path / ".sf-arch.toml"
    cfg_file.write_text(
        'forbidden_readonly_imports = ["app.mutator", "db.write"]\n',
        encoding="utf-8",
    )
    ro_file = tmp_path / "pr_audit.py"
    ro_file.write_text(
        "import shutil\n"
        "import subprocess\n"
        "import app.mutator\n"
        "def bad_audit():\n"
        "    shutil.rmtree('x')\n"
        "    subprocess.run(['gh', 'pr', 'merge', '12'])\n"
        "    exec_sql('DROP TABLE users')\n",
        encoding="utf-8",
    )
    clean_ro = tmp_path / "readonly" / "inspect_ro.py"
    clean_ro.parent.mkdir(parents=True)
    clean_ro.write_text(
        "import json\n"
        "def summarize(raw: str) -> int:\n"
        "    return len(json.loads(raw))\n",
        encoding="utf-8",
    )

    result = run_arch_boundaries(repo_dir=tmp_path)
    assert not result["ok"]
    assert result["role_summary"]["readonly"] == 2
    rules = {v["rule"] for v in result["violations"]}
    assert "readonly_role_forbidden_call" in rules
    assert "readonly_role_forbidden_command" in rules
    assert "readonly_role_forbidden_import" in rules
    violated_files = {Path(v["file"]).name for v in result["violations"]}
    assert "pr_audit.py" in violated_files
    assert "inspect_ro.py" not in violated_files


def test_arch_renderer_role_blocks_server_and_node_imports(tmp_path: Path) -> None:
    bad_renderer = tmp_path / "panel.renderer.ts"
    bad_renderer.write_text(
        "import fs from 'fs';\n"
        "import { exec } from 'child_process';\n"
        "import { secret } from './db.server.ts';\n"
        "import { ipcMain } from 'electron';\n",
        encoding="utf-8",
    )
    clean_client = tmp_path / "view.client.ts"
    clean_client.write_text(
        "import { formatDate } from './date.pure.ts';\n"
        "export const label = formatDate('2026-01-01');\n",
        encoding="utf-8",
    )

    result = run_arch_boundaries(repo_dir=tmp_path)
    assert not result["ok"]
    assert result["role_summary"]["renderer"] == 2
    renderer_violations = [v for v in result["violations"] if v["rule"] == "renderer_role_forbidden_import"]
    assert len(renderer_violations) == 4
    assert all(Path(v["file"]).name == "panel.renderer.ts" for v in renderer_violations)


def test_arch_custom_rules_and_sf_gates_live_scan(tmp_path: Path) -> None:
    cfg = tmp_path / "custom.toml"
    cfg.write_text(
        "[architecture_boundaries]\n"
        "[[architecture_boundaries.rules]]\n"
        'name = "no_ui_in_core"\n'
        'from_glob = "core/*.py"\n'
        'forbid_imports = ["ui", "flask"]\n',
        encoding="utf-8",
    )
    core_dir = tmp_path / "core"
    core_dir.mkdir()
    bad_core = core_dir / "engine.py"
    bad_core.write_text("import ui.widgets\n", encoding="utf-8")
    good_core = core_dir / "models.py"
    good_core.write_text("import dataclasses\n", encoding="utf-8")

    custom_res = run_arch_boundaries(repo_dir=tmp_path, config_path=cfg)
    assert not custom_res["ok"]
    assert custom_res["violation_count"] == 1
    assert custom_res["violations"][0]["rule"] == "no_ui_in_core"

    sf_gates_src = Path(__file__).resolve().parents[1] / "src" / "sf_gates"
    live_res = run_arch_boundaries(paths=[sf_gates_src])
    assert live_res["ok"], f"Live sf_gates scan failed: {live_res['violations']}"
    assert live_res["files_scanned"] >= 15


def test_doc_sprawl_detects_unsolicited_markdown_and_allows_expected_docs(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    git_bin = resolve_tool_bin("git")

    (tmp_path / "README.md").write_text("# Project\n", encoding="utf-8")
    run_cmd([git_bin, "add", "README.md"], cwd=tmp_path)
    rc, _, err = run_cmd([git_bin, "commit", "-m", "initial"], cwd=tmp_path)
    assert rc == 0, err

    skill_md = tmp_path / "skills" / "demo" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("# Demo Skill\n", encoding="utf-8")
    (tmp_path / "NOTES.md").write_text("# Scratch\n", encoding="utf-8")
    (tmp_path / "SUMMARY.md").write_text("# Unsolicited Summary\n", encoding="utf-8")

    res = run_doc_sprawl(repo_dir=tmp_path, check_cli_parity=False)
    assert not res["ok"]
    flagged = {v["file"] for v in res["violations"] if v["rule"] == "unsolicited_markdown"}
    assert "NOTES.md" in flagged
    assert "SUMMARY.md" in flagged
    assert "skills/demo/SKILL.md" not in flagged

    res_allowed = run_doc_sprawl(
        repo_dir=tmp_path,
        allow_md=["NOTES.md", "SUMMARY.md"],
        check_cli_parity=False,
    )
    assert res_allowed["ok"]


def test_doc_sprawl_cli_and_config_section_parity(tmp_path: Path) -> None:
    cfg_file = tmp_path / "sf-config.toml"
    cfg_file.write_text(
        "[model_routing]\n"
        'default = "fast"\n'
        "[code_review]\n"
        "enabled = true\n",
        encoding="utf-8",
    )
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text(
        "Run `sf-gates preflight --repo .` and `sf-gates arch-boundaries --repo .`.\n"
        "Broken command: `sf-gates nonexistent-cmd --flag`.\n"
        "Config refs: `sf-config.toml` `[model_routing]` and `[missing_section]`.\n",
        encoding="utf-8",
    )

    res = run_doc_sprawl(
        harness_home=tmp_path,
        config_path=cfg_file,
        check_cli_parity=True,
    )
    assert not res["ok"]
    cli_violations = [v for v in res["violations"] if v["rule"] == "stale_cli_reference"]
    cfg_violations = [v for v in res["violations"] if v["rule"] == "stale_config_section"]
    assert len(cli_violations) == 1
    assert "nonexistent-cmd" in cli_violations[0]["detail"]
    assert len(cfg_violations) == 1
    assert "missing_section" in cfg_violations[0]["detail"]

    agents_md.write_text(
        "Run `sf-gates preflight --repo .` and `sf-gates doc-sprawl --repo .`.\n"
        "Config refs: `sf-config.toml` `[model_routing]` and `[code_review]`.\n",
        encoding="utf-8",
    )
    clean_res = run_doc_sprawl(
        harness_home=tmp_path,
        config_path=cfg_file,
        check_cli_parity=True,
    )
    assert clean_res["ok"]


def test_arch_readonly_blocks_file_mutations_and_malformed_config(tmp_path: Path) -> None:
    ro_file = tmp_path / "inspector_ro.py"
    ro_file.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "def bad_writes(p: Path):\n"
        "    p.write_text('mutated')\n"
        "    with open('out.txt', 'w') as fh:\n"
        "        fh.write('x')\n"
        "    os.unlink('temp.txt')\n"
        "    with open('in.txt', 'r') as rfh:\n"
        "        return rfh.read()\n",
        encoding="utf-8",
    )

    res = run_arch_boundaries(repo_dir=tmp_path)
    assert not res["ok"]
    assert res["analysis_mode"] == "static_ast"
    ro_violations = [v for v in res["violations"] if v["rule"] == "readonly_role_forbidden_call"]
    assert len(ro_violations) == 3
    details = "\n".join(v["detail"] for v in ro_violations)
    assert "write_text" in details
    assert "open" in details
    assert "os.unlink" in details

    bad_cfg = tmp_path / ".sf-arch.toml"
    bad_cfg.write_text("rules = [not valid toml\n", encoding="utf-8")
    malformed_res = run_arch_boundaries(repo_dir=tmp_path)
    assert not malformed_res["ok"]
    assert any(v["rule"] == "invalid_arch_config" for v in malformed_res["violations"])


def test_doc_sprawl_real_cli_discovery_and_base_ref_enforcement(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    git_bin = resolve_tool_bin("git")

    (tmp_path / "README.md").write_text("# Base\n", encoding="utf-8")
    run_cmd([git_bin, "add", "README.md"], cwd=tmp_path)
    rc, _, err = run_cmd([git_bin, "commit", "-m", "base"], cwd=tmp_path)
    assert rc == 0, err
    rc_sha, base_sha_out, _ = run_cmd([git_bin, "rev-parse", "HEAD"], cwd=tmp_path)
    assert rc_sha == 0
    base_sha = base_sha_out.strip()

    (tmp_path / "NOTES_RANDOM.md").write_text("# Committed scratch\n", encoding="utf-8")
    run_cmd([git_bin, "add", "NOTES_RANDOM.md"], cwd=tmp_path)
    rc2, _, err2 = run_cmd([git_bin, "commit", "-m", "add unsolicited md"], cwd=tmp_path)
    assert rc2 == 0, err2

    committed_res = run_doc_sprawl(
        repo_dir=tmp_path,
        base_ref=base_sha,
        check_cli_parity=False,
    )
    assert not committed_res["ok"]
    assert any(
        v["rule"] == "unsolicited_markdown" and v["file"] == "NOTES_RANDOM.md"
        for v in committed_res["violations"]
    )
    assert "arch-boundaries" in committed_res["known_subcommands"]
    assert "preflight" in committed_res["known_subcommands"]

    invalid_ref_res = run_doc_sprawl(
        repo_dir=tmp_path,
        base_ref="nonexistent-sha-deadbeef",
        check_cli_parity=False,
    )
    assert not invalid_ref_res["ok"]
    assert any(v["rule"] == "git_diff_failed" for v in invalid_ref_res["violations"])

    empty_cmds_res = run_doc_sprawl(
        harness_home=tmp_path,
        check_cli_parity=True,
        known_subcommands=[],
    )
    assert not empty_cmds_res["ok"]
    assert any(v["rule"] == "cli_parser_load_failed" for v in empty_cmds_res["violations"])


def test_doc_sprawl_quoted_unicode_markdown_and_fail_closed_git_status_and_parser(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from sf_gates import doc_sprawl as ds

    _init_git_repo(tmp_path)
    git_bin = resolve_tool_bin("git")

    (tmp_path / "README.md").write_text("# Base\n", encoding="utf-8")
    run_cmd([git_bin, "add", "README.md"], cwd=tmp_path)
    rc, _, err = run_cmd([git_bin, "commit", "-m", "base"], cwd=tmp_path)
    assert rc == 0, err
    rc_sha, base_sha_out, _ = run_cmd([git_bin, "rev-parse", "HEAD"], cwd=tmp_path)
    assert rc_sha == 0
    base_sha = base_sha_out.strip()

    unicode_md = tmp_path / "r\u00e9sum\u00e9.md"
    unicode_md.write_text("# Committed Unicode Doc\n", encoding="utf-8")
    run_cmd([git_bin, "add", "r\u00e9sum\u00e9.md"], cwd=tmp_path)
    rc2, _, err2 = run_cmd([git_bin, "commit", "-m", "add unicode md"], cwd=tmp_path)
    assert rc2 == 0, err2

    res_unicode = run_doc_sprawl(
        repo_dir=tmp_path,
        base_ref=base_sha,
        check_cli_parity=False,
    )
    assert not res_unicode["ok"], res_unicode
    assert any(
        v["rule"] == "unsolicited_markdown" and v["file"] == "r\u00e9sum\u00e9.md"
        for v in res_unicode["violations"]
    )

    real_run_cmd_bytes = ds.run_cmd_bytes

    def _fail_status(cmd, **kwargs):
        if len(cmd) >= 2 and cmd[1] == "status":
            return 128, b"", b"fatal: simulated status failure"
        return real_run_cmd_bytes(cmd, **kwargs)

    monkeypatch.setattr(ds, "run_cmd_bytes", _fail_status)
    res_status_fail = run_doc_sprawl(repo_dir=tmp_path, check_cli_parity=False)
    assert not res_status_fail["ok"], res_status_fail
    assert any(v["rule"] == "git_status_failed" for v in res_status_fail["violations"])
    monkeypatch.undo()

    def _broken_import(name: str):
        if name == "sf_gates.cli":
            raise ImportError("simulated cli import failure")
        raise AssertionError(f"unexpected import {name}")

    monkeypatch.setattr(ds.importlib, "import_module", _broken_import)
    res_parser_fail = run_doc_sprawl(harness_home=tmp_path, check_cli_parity=True)
    assert not res_parser_fail["ok"], res_parser_fail
    assert any(v["rule"] == "cli_parser_load_failed" for v in res_parser_fail["violations"])
    assert res_parser_fail["known_subcommands"] == []


def test_arch_io_open_caught_str_replace_allowed_and_unknown_toml_keys_rejected(tmp_path: Path) -> None:
    ro_bad = tmp_path / "reviewer.py"
    ro_bad.write_text(
        "import io\n"
        "from pathlib import Path\n"
        "def inspect_text(raw: str, target: Path) -> str:\n"
        "    cleaned = raw.replace('a', 'b')\n"
        "    with io.open('out.txt', 'w') as fh:\n"
        "        fh.write(cleaned)\n"
        "    target.replace(Path('dest.txt'))\n"
        "    return cleaned\n",
        encoding="utf-8",
    )
    ro_clean = tmp_path / "clean_ro.py"
    ro_clean.write_text(
        "def normalize_label(text: str) -> str:\n"
        "    return text.replace('foo', 'bar')\n",
        encoding="utf-8",
    )

    res = run_arch_boundaries(repo_dir=tmp_path)
    assert not res["ok"], res
    violated_files = {Path(v["file"]).name for v in res["violations"]}
    assert "reviewer.py" in violated_files
    assert "clean_ro.py" not in violated_files
    ro_details = [v["detail"] for v in res["violations"] if Path(v["file"]).name == "reviewer.py"]
    assert any("io.open" in d for d in ro_details), ro_details
    assert any("Path.replace" in d for d in ro_details), ro_details
    assert len(ro_details) == 2, ro_details

    typo_cfg = tmp_path / ".sf-arch.toml"
    typo_cfg.write_text(
        "[[rulez]]\n"
        'from_glob = "core/*.py"\n'
        'forbid_imports = ["ui"]\n',
        encoding="utf-8",
    )
    res_typo = run_arch_boundaries(repo_dir=tmp_path)
    assert not res_typo["ok"], res_typo
    assert any(v["rule"] == "invalid_arch_config" and "rulez" in v["detail"] for v in res_typo["violations"])

    nested_typo_cfg = tmp_path / ".sf-arch.toml"
    nested_typo_cfg.write_text(
        "extra_root = true\n"
        "[architecture_boundaries]\n"
        "enabled = true\n"
        "unknown_opt = 1\n",
        encoding="utf-8",
    )
    res_nested_typo = run_arch_boundaries(repo_dir=tmp_path)
    assert not res_nested_typo["ok"], res_nested_typo
    invalid_details = [v["detail"] for v in res_nested_typo["violations"] if v["rule"] == "invalid_arch_config"]
    assert any("extra_root" in d for d in invalid_details), invalid_details
    assert any("unknown_opt" in d for d in invalid_details), invalid_details


def test_doc_sprawl_preserves_cr_in_markdown_filename_against_lf_allowlist(tmp_path: Path) -> None:
    import os
    if os.name == "nt":
        pytest.skip("CR in filenames is not supported on Windows")
    _init_git_repo(tmp_path)
    git_bin = resolve_tool_bin("git")

    (tmp_path / "README.md").write_text("# Base\n", encoding="utf-8")
    run_cmd([git_bin, "add", "README.md"], cwd=tmp_path)
    rc, _, err = run_cmd([git_bin, "commit", "-m", "base"], cwd=tmp_path)
    assert rc == 0, err

    cr_name = "weird\rfile.md"
    lf_name = "weird\nfile.md"
    (tmp_path / cr_name).write_text("# CR Named Doc\n", encoding="utf-8")

    cfg = tmp_path / "sf-config.toml"
    cfg.write_text(
        "[doc_sprawl]\n"
        f'allowed_markdown_globs = ["README.md", "weird\\nfile.md"]\n',
        encoding="utf-8",
    )

    res_untracked = run_doc_sprawl(
        repo_dir=tmp_path,
        config_path=cfg,
        check_cli_parity=False,
    )
    assert not res_untracked["ok"], res_untracked
    assert any(
        v["rule"] == "unsolicited_markdown" and v["file"] == cr_name
        for v in res_untracked["violations"]
    ), res_untracked
    assert not any(v["file"] == lf_name for v in res_untracked["violations"])

    run_cmd([git_bin, "add", "--", cr_name], cwd=tmp_path)
    rc_c, _, err_c = run_cmd([git_bin, "commit", "-m", "add cr md"], cwd=tmp_path)
    assert rc_c == 0, err_c

    res_diff = run_doc_sprawl(
        repo_dir=tmp_path,
        base_ref="HEAD~1",
        config_path=cfg,
        check_cli_parity=False,
    )
    assert not res_diff["ok"], res_diff
    assert any(
        v["rule"] == "unsolicited_markdown" and v["file"] == cr_name
        for v in res_diff["violations"]
    ), res_diff
