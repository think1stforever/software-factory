import json
import os
import re
import subprocess
import sys
from pathlib import Path

SECRET_PASTE_RE = re.compile(
    r"(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:live|test|proj)?-?[A-Za-z0-9_-]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{16,}|-----BEGIN (?:RSA |EC |OPENSSH |PRIVATE )?KEY-----)"
)
DESTRUCTIVE_SHELL_RE = re.compile(
    r"(?:\bgit\s+push\b[^\n]*(?:--force(?!-with-lease)|\s-f\b)|"
    r"\bgit\s+reset\s+--hard\b|"
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)|"
    r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sh|bash|zsh|pwsh|powershell|iex)\b)",
    re.IGNORECASE,
)


def _sf_gates_python_cmd() -> list[str]:
    return [sys.executable, "-m", "sf_gates.cli"]


def _headless_hooks_disabled() -> bool:
    return any(
        os.environ.get(var, "").strip() == "1"
        for var in (
            "SF_DISABLE_HOOKS",
            "PRIME_RLM_DISABLE_HOOKS",
            "PRIME_RLM_HEADLESS",
            "PRIME_RLM_IN_REFINER",
        )
    )


def _read_stdin_json() -> dict:
    try:
        raw = sys.stdin.read().strip()
        if raw.startswith("{"):
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
    except Exception:
        pass
    return {}


def main() -> int:
    try:
        event = sys.argv[1] if len(sys.argv) > 1 else "prompt"
        payload = _read_stdin_json()
        base_cmd = _sf_gates_python_cmd()
        headless_disabled = _headless_hooks_disabled()

        if event == "prompt":
            prompt_txt = str(payload.get("prompt") or payload.get("user_message") or "")
            if prompt_txt and SECRET_PASTE_RE.search(prompt_txt):
                print(
                    json.dumps(
                        {
                            "decision": "block",
                            "permission": "deny",
                            "reason": "Blocked raw API token / private key paste in prompt. Store credentials in local env/files instead.",
                        }
                    )
                )
                return 0
            if headless_disabled:
                return 0
            if prompt_txt:
                proc = subprocess.run(
                    [*base_cmd, "gauge-effort", "--prompt", prompt_txt[:4000]],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    info = json.loads(proc.stdout)
                    banner = info.get("banner_tag", "")
                    reminder = (
                        f"{banner} Use `sf-gates rlm-exec --session-id <task>` (`read_file`, `slice_lines`, "
                        "`grep_text`, `save_var`, `checkpoint`) instead of dumping full files into context."
                    )
                    print(json.dumps({"additionalContext": reminder}))
            return 0

        if event == "shell":
            cmd_txt = str(
                payload.get("command")
                or (payload.get("tool_input") or {}).get("command")
                or ""
            )
            if cmd_txt and DESTRUCTIVE_SHELL_RE.search(cmd_txt):
                print(
                    json.dumps(
                        {
                            "decision": "block",
                            "permission": "deny",
                            "reason": f"Blocked destructive shell command ({cmd_txt[:80]}). Ask explicit human confirmation first.",
                        }
                    )
                )
            return 0

        if headless_disabled:
            return 0

        if event == "post-edit":
            proc = subprocess.run(
                [*base_cmd, "verify-diff", "--no-pytest"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0 and proc.stdout.strip():
                try:
                    vd = json.loads(proc.stdout)
                    errs = vd.get("errors") or []
                    if errs:
                        print(
                            json.dumps(
                                {
                                    "additionalContext": f"[sf-gates verify-diff FAILED]: {'; '.join(str(e) for e in errs[:3])}"
                                }
                            )
                        )
                except Exception:
                    pass
            return 0

        if event == "stop":
            loop_cnt = int(payload.get("loop_count") or 0)
            if loop_cnt < 1 and not payload.get("aborted"):
                proc = subprocess.run(
                    [*base_cmd, "smell-ledger", "status"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    st = json.loads(proc.stdout)
                    if int(st.get("open_repeat_count") or 0) > 0:
                        names = [r.get("smell", "unknown") for r in (st.get("open_repeats") or [])[:3]]
                        print(
                            json.dumps(
                                {
                                    "followup_message": (
                                        f"Open repeat smell(s) (n >= 2) detected: {', '.join(names)}. "
                                        "Answer 'How do I make this a lint rule?' and 'How do I make the codebase make this impossible?', "
                                        "prove and encode the structural check (`sf-gates smell-ledger encode`)."
                                    )
                                }
                            )
                        )
            return 0
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
