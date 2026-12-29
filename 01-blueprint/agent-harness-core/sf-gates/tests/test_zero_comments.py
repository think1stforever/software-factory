from __future__ import annotations

from pathlib import Path

from sf_gates.zero_comments import run_zero_comments


def test_python_comments_and_docstrings_rejected_shebang_allowed(tmp_path: Path) -> None:
    clean_py = tmp_path / "clean.py"
    clean_py.write_text("#!/usr/bin/env python3\nx = 'not # a comment'\n", encoding="utf-8")
    res_clean = run_zero_comments([clean_py])
    assert res_clean["ok"] is True

    bad_comment = tmp_path / "bad_comment.py"
    bad_comment.write_text("x = 1  # inline comment\n", encoding="utf-8")
    res_bad = run_zero_comments([bad_comment])
    assert res_bad["ok"] is False
    assert res_bad["violation_count"] == 1

    bad_doc = tmp_path / "bad_doc.py"
    bad_doc.write_text('def foo():\n    "docstring not allowed"\n    return 1\n', encoding="utf-8")
    res_doc = run_zero_comments([bad_doc])
    assert res_doc["ok"] is False
    assert "docstring" in res_doc["violations"][0]["preview"]


def test_sql_string_literal_safety_and_comment_detection(tmp_path: Path) -> None:
    safe_sql = tmp_path / "safe.sql"
    safe_sql.write_text(
        "SELECT '2026-09-15 -- outage', '/* not a comment */', $$body -- literal$$ FROM tbl;\n",
        encoding="utf-8",
    )
    assert run_zero_comments([safe_sql])["ok"] is True

    bad_sql = tmp_path / "bad.sql"
    bad_sql.write_text("SELECT 1 -- real comment\nFROM tbl /* block */;\n", encoding="utf-8")
    res = run_zero_comments([bad_sql])
    assert res["ok"] is False
    assert res["violation_count"] == 2


def test_go_directives_raw_strings_and_urls_safe(tmp_path: Path) -> None:
    go_file = tmp_path / "main.go"
    go_file.write_text(
        '//go:build linux\n//go:embed assets/*\npackage main\nvar u = "https://example.com//path"\n',
        encoding="utf-8",
    )
    assert run_zero_comments([go_file])["ok"] is True

    bad_go = tmp_path / "bad.go"
    bad_go.write_text("package main\n// regular comment\nvar x = 1\n", encoding="utf-8")
    assert run_zero_comments([bad_go])["ok"] is False

    go_raw_escape = tmp_path / "raw_escape.go"
    go_raw_escape.write_text("package main\nvar s = `foo\\` // trailing comment\n", encoding="utf-8")
    res_raw = run_zero_comments([go_raw_escape])
    assert res_raw["ok"] is False
    assert res_raw["violation_count"] == 1


def test_js_template_interpolation_and_shell_param_expansion(tmp_path: Path) -> None:
    js_bad_tpl = tmp_path / "tpl_bad.js"
    js_bad_tpl.write_text("const s = `hi ${x // inline comment\n}`;\n", encoding="utf-8")
    assert run_zero_comments([js_bad_tpl])["ok"] is False

    js_safe_tpl = tmp_path / "tpl_safe.js"
    js_safe_tpl.write_text('const s = `url ${"https://example.com//a"}`;\n', encoding="utf-8")
    assert run_zero_comments([js_safe_tpl])["ok"] is True

    sh_safe = tmp_path / "safe.sh"
    sh_safe.write_text(
        "#!/usr/bin/env bash\nvar=${foo#prefix}\nurl=http://example.com#frag\necho ${#arr[@]}\n",
        encoding="utf-8",
    )
    assert run_zero_comments([sh_safe])["ok"] is True

    sh_bad = tmp_path / "bad.sh"
    sh_bad.write_text("#!/usr/bin/env bash\necho ok # real shell comment\n", encoding="utf-8")
    assert run_zero_comments([sh_bad])["ok"] is False


def test_yaml_schema_header_html_hcl_and_js_regex(tmp_path: Path) -> None:
    yml = tmp_path / "cfg.yaml"
    yml.write_text("# yaml-language-server: $schema=https://example.com/s.json\nurl: 'https://a.b#frag'\n", encoding="utf-8")
    assert run_zero_comments([yml])["ok"] is True

    bad_yml = tmp_path / "bad.yaml"
    bad_yml.write_text("key: value # trailing comment\n", encoding="utf-8")
    assert run_zero_comments([bad_yml])["ok"] is False

    js_file = tmp_path / "app.js"
    js_file.write_text("const re = /https:\\/\\/example.com/;\nconst url = 'https://a.b';\n", encoding="utf-8")
    assert run_zero_comments([js_file])["ok"] is True

    tf_file = tmp_path / "main.tf"
    tf_file.write_text('resource "null_resource" "a" {\n  # bad hcl comment\n}\n', encoding="utf-8")
    assert run_zero_comments([tf_file])["ok"] is False

    html_file = tmp_path / "index.html"
    html_file.write_text("<div><!-- hidden --></div>\n", encoding="utf-8")
    assert run_zero_comments([html_file])["ok"] is False
