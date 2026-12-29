import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HARNESS_CHOICES = ("auto", "all", "neutral", "vscode", "copilot", "cursor", "claude")


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _default_shell_path() -> str:
    if os.name == "nt":
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        return pwsh or os.environ.get("COMSPEC", r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    return shutil.which("zsh") or shutil.which("bash") or "/bin/sh"


def _render_template(
    text: str,
    *,
    home: Path,
    harness_home: Path,
    sf_runtime_home: Path,
    sf_gates_py: Path,
    sf_venv_py: Path,
    worktree_root: Path,
    enable_local_glide: bool,
    local_decision_cmd_toml: str,
) -> str:
    venv_py_rel = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    shell_escaped = _default_shell_path().replace("\\", "\\\\")
    replacements = {
        "${USER_HOME}": home.as_posix(),
        "${HARNESS_HOME}": harness_home.as_posix(),
        "${SF_RUNTIME_HOME}": sf_runtime_home.as_posix(),
        "${SF_GATES_PYTHON}": sf_gates_py.as_posix(),
        "${SF_VENV_PYTHON}": sf_venv_py.as_posix(),
        "${WORKTREE_ROOT}": worktree_root.as_posix(),
        "${VENV_PYTHON_REL}": venv_py_rel,
        "${SHELL_PATH}": shell_escaped,
        "${ENABLE_LOCAL_GLIDE}": "true" if enable_local_glide else "false",
        "${LOCAL_DECISION_COMMAND_TOML}": local_decision_cmd_toml,
    }
    out = text
    for key, val in replacements.items():
        out = out.replace(key, val)
    return out


def _copy_dir(src: Path, dst: Path, force: bool) -> None:
    if not src.exists():
        return
    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not force:
            continue
        shutil.copy2(item, target)


def _write_if_allowed(dst: Path, content: str, force: bool) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and not force:
        backup = Path(str(dst) + ".sf-v33-template")
        backup.write_text(content, encoding="utf-8")
        print(f"[preserve] Kept existing {dst} (wrote template -> {backup})")
        return
    dst.write_text(content, encoding="utf-8")


def _run_checked(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    res = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}")


def _create_venv_and_install(
    uv_bin: str | None,
    venv_dir: Path,
    editable_pkg_dir: Path,
    extra_pkgs: list[str],
    extra_editable_dirs: list[Path] | None = None,
) -> Path:
    editable_args: list[str] = ["-e", str(editable_pkg_dir)]
    for extra_dir in extra_editable_dirs or []:
        if extra_dir.is_dir():
            editable_args.extend(["-e", str(extra_dir)])
    if uv_bin:
        _run_checked([uv_bin, "venv", "--allow-existing", str(venv_dir)])
        py_bin = _venv_python(venv_dir)
        _run_checked([uv_bin, "pip", "install", "--python", str(py_bin), *editable_args, *extra_pkgs])
        return py_bin
    _run_checked([sys.executable, "-m", "venv", str(venv_dir)])
    py_bin = _venv_python(venv_dir)
    _run_checked([str(py_bin), "-m", "pip", "install", "--upgrade", "pip"])
    _run_checked([str(py_bin), "-m", "pip", "install", *editable_args, *extra_pkgs])
    return py_bin


def _install_cli_shim(
    local_bin: Path,
    venv_dir: Path,
    cmd_name: str,
    module_entry: str,
    *,
    harness_home: Path,
    sf_runtime_home: Path,
) -> Path:
    local_bin.mkdir(parents=True, exist_ok=True)
    py_bin = _venv_python(venv_dir)
    cfg_path = harness_home / "sf-config.toml"
    if os.name == "nt":
        cmd_shim = local_bin / f"{cmd_name}.cmd"
        cmd_shim.write_text(
            "@echo off\r\n"
            f'if not defined SF_HARNESS_HOME set "SF_HARNESS_HOME={harness_home}"\r\n'
            f'if not defined SF_CONFIG_PATH set "SF_CONFIG_PATH={cfg_path}"\r\n'
            f'if not defined SOFTWARE_FACTORY_HOME set "SOFTWARE_FACTORY_HOME={sf_runtime_home}"\r\n'
            f'"{py_bin}" -m {module_entry} %*\r\n',
            encoding="utf-8",
        )
        return cmd_shim
    shim = local_bin / cmd_name
    shim.write_text(
        "#!/usr/bin/env sh\n"
        f': "${{SF_HARNESS_HOME:={harness_home}}}"\n'
        f': "${{SF_CONFIG_PATH:={cfg_path}}}"\n'
        f': "${{SOFTWARE_FACTORY_HOME:={sf_runtime_home}}}"\n'
        "export SF_HARNESS_HOME SF_CONFIG_PATH SOFTWARE_FACTORY_HOME\n"
        f'exec "{py_bin}" -m {module_entry} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shim


def _install_script_shim(
    local_bin: Path,
    venv_dir: Path,
    cmd_name: str,
    script_path: Path,
    *,
    harness_home: Path,
    sf_runtime_home: Path,
) -> Path:
    local_bin.mkdir(parents=True, exist_ok=True)
    py_bin = _venv_python(venv_dir)
    cfg_path = harness_home / "sf-config.toml"
    if os.name == "nt":
        cmd_shim = local_bin / f"{cmd_name}.cmd"
        cmd_shim.write_text(
            "@echo off\r\n"
            f'if not defined SF_HARNESS_HOME set "SF_HARNESS_HOME={harness_home}"\r\n'
            f'if not defined SF_CONFIG_PATH set "SF_CONFIG_PATH={cfg_path}"\r\n'
            f'if not defined SOFTWARE_FACTORY_HOME set "SOFTWARE_FACTORY_HOME={sf_runtime_home}"\r\n'
            f'"{py_bin}" "{script_path}" %*\r\n',
            encoding="utf-8",
        )
        return cmd_shim
    shim = local_bin / cmd_name
    shim.write_text(
        "#!/usr/bin/env sh\n"
        f': "${{SF_HARNESS_HOME:={harness_home}}}"\n'
        f': "${{SF_CONFIG_PATH:={cfg_path}}}"\n'
        f': "${{SOFTWARE_FACTORY_HOME:={sf_runtime_home}}}"\n'
        "export SF_HARNESS_HOME SF_CONFIG_PATH SOFTWARE_FACTORY_HOME\n"
        f'exec "{py_bin}" "{script_path}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shim


def _select_active_adapters(requested: str, home: Path, workspace: Path | None) -> set[str]:
    if requested == "all":
        return {"neutral", "vscode", "copilot", "cursor", "claude"}
    if requested != "auto":
        return {"neutral", requested}
    detected = {"neutral"}
    if (home / ".cursor").is_dir() or (workspace and (workspace / ".cursor").is_dir()):
        detected.add("cursor")
    if (home / ".claude").is_dir() or shutil.which("claude"):
        detected.add("claude")
    if (home / ".copilot").is_dir() or shutil.which("code"):
        detected.update({"vscode", "copilot"})
    return detected


def main() -> int:
    parser = argparse.ArgumentParser(prog="install_blueprint")
    parser.add_argument("--home", default=str(Path.home()))
    parser.add_argument("--harness", choices=HARNESS_CHOICES, default="auto")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--enable-local-glide", action="store_true")
    parser.add_argument("--prune-bloat", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()

    bundle_root = Path(__file__).resolve().parent
    bp = bundle_root / "01-blueprint"
    core_src = bp / "agent-harness-core"
    adapters_src = bp / "harness-adapters"
    home = Path(args.home).expanduser().resolve()
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    enable_local_glide = bool(args.enable_local_glide or os.environ.get("SF_ENABLE_LOCAL_GLIDE") == "1")

    active_adapters = _select_active_adapters(args.harness, home, workspace)

    harness_home = home / ".software-factory"
    sf_runtime_home = harness_home / "runtime-home"
    local_bin = home / ".local" / "bin"
    worktree_root = Path(tempfile.gettempdir()) / "sf-worktrees"

    for d in [
        harness_home,
        harness_home / "planning",
        harness_home / "dod",
        harness_home / "telemetry",
        harness_home / "hooks",
        harness_home / "models",
        sf_runtime_home,
        local_bin,
        worktree_root,
    ]:
        d.mkdir(parents=True, exist_ok=True)

    _copy_dir(core_src / "sf-gates", harness_home / "sf-gates", force=True)
    _copy_dir(core_src / "machines", harness_home / "machines", force=True)
    _copy_dir(core_src / "templates", harness_home / "templates", force=True)
    _copy_dir(core_src / "skills", harness_home / "skills", force=True)
    _copy_dir(core_src / "local-decision-runner", harness_home / "local-decision-runner", force=True)
    _copy_dir(adapters_src / "turn-hooks", harness_home / "hooks", force=True)
    _copy_dir(bp / "software-factory", sf_runtime_home, force=True)

    sfg_venv_dir = harness_home / "sf-gates" / ".venv"
    sf_venv_dir = sf_runtime_home / ".venv"
    sfg_venv_py = _venv_python(sfg_venv_dir)
    sf_venv_py = _venv_python(sf_venv_dir)
    local_decision_cmd_toml = (
        json.dumps([str(sfg_venv_py), str(harness_home / "local-decision-runner" / "glide_decision_triage.py")])
        if enable_local_glide
        else "[]"
    )

    render_kw = dict(
        home=home,
        harness_home=harness_home,
        sf_runtime_home=sf_runtime_home,
        sf_gates_py=sfg_venv_py,
        sf_venv_py=sf_venv_py,
        worktree_root=worktree_root,
        enable_local_glide=enable_local_glide,
        local_decision_cmd_toml=local_decision_cmd_toml,
    )

    agents_rendered = _render_template((core_src / "AGENTS.template.md").read_text(encoding="utf-8"), **render_kw)
    cfg_rendered = _render_template((core_src / "sf-config.template.toml").read_text(encoding="utf-8"), **render_kw)
    _write_if_allowed(harness_home / "AGENTS.md", agents_rendered, args.force)
    _write_if_allowed(harness_home / "sf-config.toml", cfg_rendered, args.force)

    for cfg_f in (sf_runtime_home / "config").glob("*.json"):
        cfg_f.write_text(_render_template(cfg_f.read_text(encoding="utf-8"), **render_kw), encoding="utf-8")

    if "claude" in active_adapters:
        claude_dir = home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        _write_if_allowed(claude_dir / "CLAUDE.md", agents_rendered, args.force)
        claude_settings = adapters_src / "claude-code" / ".claude" / "settings.template.json"
        if claude_settings.is_file():
            _write_if_allowed(
                claude_dir / "settings.software-factory.json",
                _render_template(claude_settings.read_text(encoding="utf-8"), **render_kw),
                args.force,
            )

    if "cursor" in active_adapters:
        cursor_dir = home / ".cursor"
        cursor_dir.mkdir(parents=True, exist_ok=True)
        cur_hooks = adapters_src / "cursor" / ".cursor" / "hooks.template.json"
        if cur_hooks.is_file():
            _write_if_allowed(
                cursor_dir / "hooks.software-factory.json",
                _render_template(cur_hooks.read_text(encoding="utf-8"), **render_kw),
                args.force,
            )

    if "copilot" in active_adapters or "vscode" in active_adapters:
        cop_dir = home / ".copilot"
        cop_dir.mkdir(parents=True, exist_ok=True)
        _write_if_allowed(cop_dir / "copilot-instructions.md", agents_rendered, args.force)

    if workspace is not None:
        workspace.mkdir(parents=True, exist_ok=True)
        _write_if_allowed(workspace / "AGENTS.md", agents_rendered, args.force)
        if "vscode" in active_adapters or "copilot" in active_adapters:
            _write_if_allowed(workspace / ".github" / "copilot-instructions.md", agents_rendered, args.force)
            vsc_tasks = adapters_src / "vscode-and-copilot" / ".vscode" / "tasks.template.json"
            vsc_settings = adapters_src / "vscode-and-copilot" / ".vscode" / "settings.template.json"
            if vsc_tasks.is_file():
                _write_if_allowed(workspace / ".vscode" / "tasks.json", _render_template(vsc_tasks.read_text(encoding="utf-8"), **render_kw), args.force)
            if vsc_settings.is_file():
                _write_if_allowed(workspace / ".vscode" / "settings.json", vsc_settings.read_text(encoding="utf-8"), args.force)
        if "cursor" in active_adapters:
            cur_rule = adapters_src / "cursor" / ".cursor" / "rules" / "software-factory.mdc"
            cur_hooks = adapters_src / "cursor" / ".cursor" / "hooks.template.json"
            if cur_rule.is_file():
                _write_if_allowed(
                    workspace / ".cursor" / "rules" / "software-factory.mdc",
                    _render_template(cur_rule.read_text(encoding="utf-8"), **render_kw),
                    args.force,
                )
            if cur_hooks.is_file():
                _write_if_allowed(
                    workspace / ".cursor" / "hooks.json",
                    _render_template(cur_hooks.read_text(encoding="utf-8"), **render_kw),
                    args.force,
                )
        if "claude" in active_adapters:
            _write_if_allowed(workspace / "CLAUDE.md", agents_rendered, args.force)
            cl_settings = adapters_src / "claude-code" / ".claude" / "settings.template.json"
            if cl_settings.is_file():
                _write_if_allowed(
                    workspace / ".claude" / "settings.json",
                    _render_template(cl_settings.read_text(encoding="utf-8"), **render_kw),
                    args.force,
                )

    uv_bin = shutil.which("uv") or (
        str(local_bin / ("uv.exe" if os.name == "nt" else "uv"))
        if (local_bin / ("uv.exe" if os.name == "nt" else "uv")).exists()
        else None
    )
    print(f"[1/3] Installing sf-gates + glide-decide virtual environment (uv={uv_bin or 'pip-fallback'})...")
    sfg_py = _create_venv_and_install(
        uv_bin,
        sfg_venv_dir,
        harness_home / "sf-gates",
        ["pytest"],
        extra_editable_dirs=[harness_home / "skills" / "glide-decide"],
    )
    sfg_shim = _install_cli_shim(
        local_bin,
        sfg_venv_dir,
        "sf-gates",
        "sf_gates.cli",
        harness_home=harness_home,
        sf_runtime_home=sf_runtime_home,
    )
    glide_shim = _install_script_shim(
        local_bin,
        sfg_venv_dir,
        "glide-decision-triage",
        harness_home / "local-decision-runner" / "glide_decision_triage.py",
        harness_home=harness_home,
        sf_runtime_home=sf_runtime_home,
    )

    sf_py = None
    sf_shim = None
    if (sf_runtime_home / "runtime" / "pyproject.toml").is_file():
        print("[2/3] Installing software-factory runtime virtual environment...")
        sf_py = _create_venv_and_install(uv_bin, sf_venv_dir, sf_runtime_home / "runtime", ["pytest"])
        sf_shim = _install_cli_shim(
            local_bin,
            sf_venv_dir,
            "software-factory",
            "software_factory.cli",
            harness_home=harness_home,
            sf_runtime_home=sf_runtime_home,
        )
    else:
        print("[2/3] Skipping optional software-factory runtime (not bundled in public clean-room repo).")

    run_env = os.environ.copy()
    run_env["HOME"] = str(home)
    run_env["USERPROFILE"] = str(home)
    run_env["SF_HARNESS_HOME"] = str(harness_home)
    run_env["SF_CONFIG_PATH"] = str(harness_home / "sf-config.toml")
    run_env["SOFTWARE_FACTORY_HOME"] = str(sf_runtime_home)
    run_env["SOFTWARE_FACTORY_TEST_ASSET_HOME"] = str(sf_runtime_home)
    run_env["PYTHONPATH"] = str(harness_home / "sf-gates" / "src")
    run_env["PATH"] = f"{local_bin}{os.pathsep}{run_env.get('PATH', '')}"

    prune_cmd = [str(sfg_py), "-m", "sf_gates.cli", "bootstrap-prune", "--harness-home", str(harness_home)]
    if workspace is not None:
        prune_cmd.extend(["--repo", str(workspace)])
    if args.prune_bloat:
        prune_cmd.append("--apply")
    print(f"[Hygiene] Running one-time bloat/unused-skill audit ({'APPLY' if args.prune_bloat else 'dry-run'})...")
    subprocess.run(prune_cmd, env=run_env, check=False)

    if not args.skip_tests:
        print("[3/3] Running harness-agnostic cross-platform verification suites...")
        _run_checked(
            [
                str(sfg_py),
                "-m",
                "pytest",
                "-q",
                str(harness_home / "sf-gates" / "tests"),
                str(harness_home / "skills" / "glide-decide" / "tests"),
            ],
            env=run_env,
        )
        if sf_py is not None and (sf_runtime_home / "runtime" / "tests").is_dir():
            _run_checked([str(sf_py), "-m", "pytest", "-q", str(sf_runtime_home / "runtime" / "tests")], env=run_env)

    print("\n=== Software Factory v3.3 Installation Complete (Zero MCP Bloat + Local Decision Architecture) ===")
    print(f"Harness Home          : {harness_home}")
    print(f"Software Factory Home : {sf_runtime_home}")
    print(f"Active Adapters       : {', '.join(sorted(active_adapters))}")
    print(f"Local GLiDE Enabled   : {enable_local_glide}")
    launchers = [str(x) for x in (sfg_shim, sf_shim, glide_shim) if x is not None]
    print(f"CLI Launchers         : {', '.join(launchers)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
