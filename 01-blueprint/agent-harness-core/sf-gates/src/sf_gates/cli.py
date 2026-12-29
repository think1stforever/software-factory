from __future__ import annotations

import argparse
import sys
from typing import Sequence

from sf_gates.common import DEFAULT_CONFIG_PATH, emit_result
from sf_gates.dod import resolve_or_persist_dod
from sf_gates.effort_budget import run_gauge_effort
from sf_gates.gh_pr_audit import run_gh_pr_audit
from sf_gates.harness_audit import run_harness_audit
from sf_gates.intake import resolve_model_tier, route_intake
from sf_gates.ontology import run_ontology_schema, run_ontology_validate
from sf_gates.opal_contract import run_opal_contract
from sf_gates.pii_phi import run_pii_phi
from sf_gates.preflight import run_preflight
from sf_gates.reviewer import resolve_reviewer
from sf_gates.sql_contract import run_sql_contract
from sf_gates.static_suite import run_static_suite
from sf_gates.arch_boundaries import run_arch_boundaries
from sf_gates.doc_sprawl import run_doc_sprawl
from sf_gates.resource_governor import run_memory_governor
from sf_gates.state_laws import run_state_laws
from sf_gates.trajectories import run_index_trajectories, run_query_trajectories
from sf_gates.verify_diff import run_verify_diff
from sf_gates.wiki_lint import run_wiki_lint
from sf_gates.continual_learning import (
    encode_smell,
    list_open_repeats,
    prove_check_on_samples,
    record_smell,
    run_analyze_trajectories,
    run_bootstrap_prune,
    run_continual_learn,
    run_deviation_audit,
)
from sf_gates.decision_model import run_decision_triage
from sf_gates.dune_contracts import run_dune_check, run_ui_contract
from sf_gates.rlm_exec import run_rlm_exec
from sf_gates.unified_graph import UnifiedGraphIndex
from sf_gates.worktree_ops import run_needs_you_sweep, run_worktree_audit
from sf_gates.zero_comments import run_zero_comments


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sf-gates")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--artifact-dir", default=None)

    sub = parser.add_subparsers(dest="command", required=True)

    p_rev = sub.add_parser("resolve-reviewer")
    p_rev.add_argument("--scope", default="local", choices=["local", "story", "wave", "pre_merge_pr"])
    p_rev.add_argument("--domain", default="general")
    p_rev.add_argument("--author-agent", default=None)
    p_rev.add_argument("--author-model", default=None)
    p_rev.add_argument("--config", dest="sub_config", default=None)
    p_rev.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_model = sub.add_parser("resolve-model")
    p_model.add_argument("--tier", default=None)
    p_model.add_argument("--prompt", default="")
    p_model.add_argument("--config", dest="sub_config", default=None)
    p_model.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_route = sub.add_parser("route-intake")
    p_route.add_argument("--prompt", required=True)
    p_route.add_argument("--override", default="auto", choices=["auto", "bmad", "gsd", "direct"])
    p_route.add_argument("--dod", default=None)
    p_route.add_argument("--config", dest="sub_config", default=None)
    p_route.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_dod = sub.add_parser("resolve-dod")
    p_dod.add_argument("--prompt", default="")
    p_dod.add_argument("--dod", default=None)
    p_dod.add_argument("--criterion", action="append", dest="criteria", default=None)
    p_dod.add_argument("--verify-cmd", action="append", dest="verify_cmds", default=None)
    p_dod.add_argument("--task-id", default=None)
    p_dod.add_argument("--readonly", action="store_true")
    p_dod.add_argument("--lock", action="store_true")
    p_dod.add_argument("--config", dest="sub_config", default=None)
    p_dod.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_pre.add_argument("--check-worktree", action="store_true")
    p_pre.add_argument("--dod-file", default=None)
    p_pre.add_argument("--require-locked-dod", action="store_true")
    p_pre.add_argument("--config", dest="sub_config", default=None)
    p_pre.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_zc = sub.add_parser("zero-comments")
    p_zc.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_zc.add_argument("paths", nargs="*")
    p_zc.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_pii = sub.add_parser("pii-phi")
    p_pii.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_pii.add_argument("--scrub", action="store_true")
    p_pii.add_argument("paths", nargs="*")
    p_pii.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_stat = sub.add_parser("static-suite")
    p_stat.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_stat.add_argument("paths", nargs="*")
    p_stat.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_sql = sub.add_parser("sql-contract")
    p_sql.add_argument("--file", required=True)
    p_sql.add_argument("--allow-accountadmin", action="store_true")
    p_sql.add_argument("--baseline-json", default=None)
    p_sql.add_argument("--candidate-json", default=None)
    p_sql.add_argument("--max-null-rate-delta", type=float, default=0.02)
    p_sql.add_argument("--max-row-pct-delta", type=float, default=0.05)
    p_sql.add_argument("--grain-key", action="append", dest="grain_keys", default=None)
    p_sql.add_argument("--max-join-fanout-ratio", type=float, default=1.0)
    p_sql.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_opal = sub.add_parser("opal-contract")
    p_opal.add_argument("--file", required=True)
    p_opal.add_argument("--min-rows", type=int, default=1)
    p_opal.add_argument("--max-latency-ms", type=float, default=None)
    p_opal.add_argument("--grain-key", action="append", dest="grain_keys", default=None)
    p_opal.add_argument("--max-fanout-ratio", type=float, default=None)
    p_opal.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_wiki = sub.add_parser("wiki-lint")
    p_wiki.add_argument("--wiki-dir", default=None)
    p_wiki.add_argument("--require-ab-link", default=None)
    p_wiki.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_pr = sub.add_parser("gh-pr-audit")
    p_pr.add_argument("--repo", required=True)
    p_pr.add_argument("--pr", type=int, required=True)
    p_pr.add_argument("--offline-fixture", default=None)
    p_pr.add_argument("--require-copilot-head", action="store_true")
    p_pr.add_argument("--allow-fork-prs", action="store_true")
    p_pr.add_argument("--verify-merged", action="store_true")
    p_pr.add_argument("--repo-dir", default=None)
    p_pr.add_argument("--head-sha", default=None)
    p_pr.add_argument("--merge-sha", default=None)
    p_pr.add_argument("--base-sha", default=None)
    p_pr.add_argument("--remote-head-sha", default=None)
    p_pr.add_argument("--triage-comments", action="store_true")
    p_pr.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ha = sub.add_parser("harness-audit")
    p_ha.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_ha.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_ha.add_argument("--strict-overfitting", action="store_true")
    p_ha.add_argument("--config", dest="sub_config", default=None)
    p_ha.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ov = sub.add_parser("ontology-validate")
    p_ov.add_argument("--file", required=True)
    p_ov.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_os = sub.add_parser("ontology-schema")
    p_os.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_it = sub.add_parser("index-trajectories")
    p_it.add_argument("--db-path", default=None)
    p_it.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_it.add_argument("--antigravity-db", default=None)
    p_it.add_argument("--cortex-home", default=None)
    p_it.add_argument("--copilot-sf-runs", default=None)
    p_it.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_qt = sub.add_parser("query-trajectories")
    p_qt.add_argument("--db-path", default=None)
    p_qt.add_argument("--query", default=None)
    p_qt.add_argument("--harness", default=None)
    p_qt.add_argument("--limit", type=int, default=20)
    p_qt.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ab = sub.add_parser("arch-boundaries")
    p_ab.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_ab.add_argument("paths", nargs="*")
    p_ab.add_argument("--config", dest="sub_config", default=None)
    p_ab.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ds = sub.add_parser("doc-sprawl")
    p_ds.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_ds.add_argument("--base-ref", default=None)
    p_ds.add_argument("--allow-md", action="append", default=None)
    p_ds.add_argument("--no-cli-parity", action="store_true")
    p_ds.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_ds.add_argument("--config", dest="sub_config", default=None)
    p_ds.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_sl = sub.add_parser("state-laws")
    p_sl.add_argument("--machine", action="append", dest="machines", default=None)
    p_sl.add_argument("--max-depth", type=int, default=14)
    p_sl.add_argument("--random-traces", type=int, default=250)
    p_sl.add_argument("--seed", type=int, default=42)
    p_sl.add_argument("--verify-sync-manifest", default=None)
    p_sl.add_argument("--write-sync-manifest", default=None)
    p_sl.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_vd = sub.add_parser("verify-diff")
    p_vd.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_vd.add_argument("--base-ref", default=None)
    p_vd.add_argument("--no-pytest", action="store_true")
    p_vd.add_argument("--pytest-timeout", type=int, default=45)
    p_vd.add_argument("--max-slots", type=int, default=None)
    p_vd.add_argument("paths", nargs="*")
    p_vd.add_argument("--config", dest="sub_config", default=None)
    p_vd.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_mg = sub.add_parser("memory-governor")
    p_mg.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_mg.add_argument("--dry-run", action="store_true")
    p_mg.add_argument("--no-cleanup", action="store_true")
    p_mg.add_argument("--idle-ttl-minutes", type=float, default=None)
    p_mg.add_argument("--trim-apps", action="store_true")
    p_mg.add_argument("--config", dest="sub_config", default=None)
    p_mg.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ge = sub.add_parser("gauge-effort")
    p_ge.add_argument("--prompt", default="")
    p_ge.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_ge.add_argument("--base-ref", default=None)
    p_ge.add_argument("--changed-files", type=int, default=None)
    p_ge.add_argument("--changed-loc", type=int, default=None)
    p_ge.add_argument("--task-id", default=None)
    p_ge.add_argument("--record-spawn", default=None)
    p_ge.add_argument("--check-spawn", default=None)
    p_ge.add_argument("--escalate-override", action="store_true")
    p_ge.add_argument("--decision-tiebreaker", action="store_true")
    p_ge.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_ge.add_argument("--config", dest="sub_config", default=None)
    p_ge.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_at = sub.add_parser("analyze-trajectories")
    p_at.add_argument("--db-path", default=None)
    p_at.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_at.add_argument("--claude-dir", default=None)
    p_at.add_argument("--cursor-dir", default=None)
    p_at.add_argument("--copilot-dir", default=None)
    p_at.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_bp = sub.add_parser("bootstrap-prune")
    p_bp.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_bp.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_bp.add_argument("--apply", action="store_true")
    p_bp.add_argument("--force", action="store_true")
    p_bp.add_argument("--stale-days", type=float, default=30.0)
    p_bp.add_argument("--config", dest="sub_config", default=None)
    p_bp.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_cl = sub.add_parser("continual-learn")
    p_cl.add_argument("action", choices=["overview", "search", "record", "delete", "sync", "enforce-rule", "hygiene"])
    p_cl.add_argument("--title", default="")
    p_cl.add_argument("--content", default="")
    p_cl.add_argument("--id", dest="entry_id", default=None)
    p_cl.add_argument("--query", default="")
    p_cl.add_argument("--occurrences", type=int, default=2)
    p_cl.add_argument("--distinct-sessions", type=int, default=2)
    p_cl.add_argument("--force-turn0", action="store_true")
    p_cl.add_argument("--enforcing-check", default=None)
    p_cl.add_argument("--bad-sample-file", default=None)
    p_cl.add_argument("--good-sample-file", default=None)
    p_cl.add_argument("--check-cmd", action="append", default=None)
    p_cl.add_argument("--apply-hygiene", action="store_true")
    p_cl.add_argument("--workspace", default=None)
    p_cl.add_argument("--harness", action="append", dest="harnesses", default=None)
    p_cl.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_cl.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_rlm = sub.add_parser("rlm-exec")
    p_rlm.add_argument("--code", default=None)
    p_rlm.add_argument("--reset", action="store_true")
    p_rlm.add_argument("--session-id", default="default")
    p_rlm.add_argument("--cwd", default=None)
    p_rlm.add_argument("--max-output-chars", type=int, default=2400)
    p_rlm.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_rlm.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_dc = sub.add_parser("dune-check")
    p_dc.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_dc.add_argument("--fix-mojibake", action="store_true")
    p_dc.add_argument("--include-ui", action="store_true")
    p_dc.add_argument("paths", nargs="*")
    p_dc.add_argument("--config", dest="sub_config", default=None)
    p_dc.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_uc = sub.add_parser("ui-contract")
    p_uc.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_uc.add_argument("paths", nargs="*")
    p_uc.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_da = sub.add_parser("deviation-audit")
    p_da.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_da.add_argument("--claude-dir", default=None)
    p_da.add_argument("--cursor-dir", default=None)
    p_da.add_argument("--copilot-dir", default=None)
    p_da.add_argument("--decision-tiebreaker", action="store_true")
    p_da.add_argument("--no-stage-buffer", action="store_true")
    p_da.add_argument("--config", dest="sub_config", default=None)
    p_da.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_sm = sub.add_parser("smell-ledger")
    p_sm.add_argument("action", choices=["status", "record", "encode"])
    p_sm.add_argument("--workspace", default="default")
    p_sm.add_argument("--smell", default="")
    p_sm.add_argument("--evidence", default="")
    p_sm.add_argument("--source", default="local")
    p_sm.add_argument("--encoded-check", default="")
    p_sm.add_argument("--bad-sample-file", default=None)
    p_sm.add_argument("--good-sample-file", default=None)
    p_sm.add_argument("--check-cmd", action="append", default=None)
    p_sm.add_argument("--harness-home", "--harness-home", dest="harness_home", default=None)
    p_sm.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_dt = sub.add_parser("decision-triage")
    p_dt.add_argument(
        "mode",
        choices=[
            "ambiguous_intent",
            "deviation_cluster",
            "review_comment_triage",
            "model_tier_routing",
        ],
    )
    p_dt.add_argument("--prompt", default="")
    p_dt.add_argument("--payload-json", default=None)
    p_dt.add_argument("--force-escalate", action="store_true")
    p_dt.add_argument("--config", dest="sub_config", default=None)
    p_dt.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_wa = sub.add_parser("worktree-audit")
    p_wa.add_argument("--repo", "--repo-dir", dest="repo", default=None)
    p_wa.add_argument("--worktree-root", default=None)
    p_wa.add_argument("--base-ref", default="main")
    p_wa.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_ny = sub.add_parser("needs-you")
    p_ny.add_argument("--repo", action="append", dest="repos", default=None)
    p_ny.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    p_gr = sub.add_parser("graph-query")
    p_gr.add_argument("action", choices=["status", "resolve", "blast-radius", "cross-links", "epistemic"])
    p_gr.add_argument("--query", default="")
    p_gr.add_argument("--entity", default="")
    p_gr.add_argument("--environment", default="")
    p_gr.add_argument("--depth", type=int, default=2)
    p_gr.add_argument("--limit", type=int, default=20)
    p_gr.add_argument("--artifact-dir", dest="sub_artifact_dir", default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path = getattr(args, "sub_config", None) or args.config
    artifact_dir = getattr(args, "sub_artifact_dir", None) or args.artifact_dir

    if args.command == "resolve-reviewer":
        result = resolve_reviewer(
            scope=args.scope,
            domain=args.domain,
            author_agent=args.author_agent,
            author_model=args.author_model,
            config_path=config_path,
        )
    elif args.command == "resolve-model":
        result = resolve_model_tier(tier=args.tier, prompt=args.prompt, config_path=config_path)
    elif args.command == "route-intake":
        result = route_intake(
            prompt=args.prompt,
            override=args.override,
            dod=args.dod,
            config_path=config_path,
        )
    elif args.command == "resolve-dod":
        result = resolve_or_persist_dod(
            prompt=args.prompt,
            dod_text=args.dod,
            criteria=args.criteria,
            verification_commands=args.verify_cmds,
            task_id=args.task_id,
            is_readonly=args.readonly,
            lock=args.lock,
            config_path=config_path,
        )
    elif args.command == "preflight":
        result = run_preflight(
            repo_dir=args.repo,
            check_worktree=args.check_worktree,
            dod_file=args.dod_file,
            require_locked_dod=args.require_locked_dod,
            config_path=config_path,
        )
    elif args.command == "zero-comments":
        targets = list(args.paths) if args.paths else ([args.repo] if args.repo else [])
        if not targets:
            result = {"ok": False, "error": "Provide paths or --repo-dir"}
        else:
            result = run_zero_comments(targets)
    elif args.command == "pii-phi":
        targets = list(args.paths) if args.paths else ([args.repo] if args.repo else [])
        result = run_pii_phi(targets, scrub=args.scrub)
    elif args.command == "static-suite":
        result = run_static_suite(repo_dir=args.repo, paths=args.paths)
    elif args.command == "sql-contract":
        result = run_sql_contract(
            file_path=args.file,
            allow_accountadmin=args.allow_accountadmin,
            baseline_json=args.baseline_json,
            candidate_json=args.candidate_json,
            max_null_rate_delta=args.max_null_rate_delta,
            max_row_pct_delta=args.max_row_pct_delta,
            grain_keys=args.grain_keys,
            max_join_fanout_ratio=args.max_join_fanout_ratio,
        )
    elif args.command == "opal-contract":
        result = run_opal_contract(
            file_path=args.file,
            min_rows=args.min_rows,
            max_latency_ms=args.max_latency_ms,
            grain_keys=args.grain_keys,
            max_fanout_ratio=args.max_fanout_ratio,
        )
    elif args.command == "wiki-lint":
        result = run_wiki_lint(
            wiki_dir=args.wiki_dir,
            require_ab_link=args.require_ab_link,
        )
    elif args.command == "gh-pr-audit":
        result = run_gh_pr_audit(
            repo=args.repo,
            pr_number=args.pr,
            offline_fixture=args.offline_fixture,
            require_copilot_head=args.require_copilot_head,
            allow_fork_prs=args.allow_fork_prs,
            verify_merged=args.verify_merged,
            repo_dir=args.repo_dir,
            head_sha=args.head_sha,
            merge_sha=args.merge_sha,
            base_sha=args.base_sha,
            remote_head_sha=args.remote_head_sha,
            triage_comments=args.triage_comments,
        )
    elif args.command == "harness-audit":
        result = run_harness_audit(
            harness_home=args.harness_home,
            config_path=config_path,
            repo_dir=args.repo,
            strict_overfitting=args.strict_overfitting,
        )
    elif args.command == "ontology-validate":
        result = run_ontology_validate(file_path=args.file)
    elif args.command == "ontology-schema":
        result = run_ontology_schema()
    elif args.command == "index-trajectories":
        result = run_index_trajectories(
            db_path=args.db_path,
            harness_home=args.harness_home,
            antigravity_db=args.antigravity_db,
            cortex_home=args.cortex_home,
            copilot_sf_runs=args.copilot_sf_runs,
        )
    elif args.command == "query-trajectories":
        result = run_query_trajectories(
            db_path=args.db_path,
            query=args.query,
            harness=args.harness,
            limit=args.limit,
        )
    elif args.command == "arch-boundaries":
        result = run_arch_boundaries(
            repo_dir=args.repo,
            paths=args.paths if args.paths else None,
            config_path=config_path,
        )
    elif args.command == "doc-sprawl":
        result = run_doc_sprawl(
            repo_dir=args.repo,
            base_ref=args.base_ref,
            allow_md=args.allow_md,
            check_cli_parity=not args.no_cli_parity,
            harness_home=args.harness_home,
            config_path=config_path,
        )
    elif args.command == "state-laws":
        result = run_state_laws(
            machines=args.machines,
            max_depth=args.max_depth,
            random_traces=args.random_traces,
            seed=args.seed,
            verify_sync_manifest=args.verify_sync_manifest,
            write_sync_manifest=args.write_sync_manifest,
        )
    elif args.command == "verify-diff":
        result = run_verify_diff(
            repo_dir=args.repo,
            base_ref=args.base_ref,
            paths=args.paths if args.paths else None,
            run_pytest=not args.no_pytest,
            pytest_timeout=args.pytest_timeout,
            max_slots=args.max_slots,
            config_path=config_path,
        )
    elif args.command == "memory-governor":
        result = run_memory_governor(
            config_path=config_path,
            harness_home=args.harness_home,
            auto_cleanup=not args.no_cleanup,
            dry_run=args.dry_run,
            idle_ttl_minutes=args.idle_ttl_minutes,
            trim_apps=args.trim_apps,
        )
    elif args.command == "gauge-effort":
        result = run_gauge_effort(
            prompt=args.prompt,
            repo_dir=args.repo,
            base_ref=args.base_ref,
            changed_files=args.changed_files,
            changed_loc=args.changed_loc,
            task_id=args.task_id,
            record_spawn=args.record_spawn,
            check_spawn=args.check_spawn,
            escalate_override=args.escalate_override,
            use_decision_tiebreaker=args.decision_tiebreaker,
            harness_home=args.harness_home,
            config_path=config_path,
        )
    elif args.command == "analyze-trajectories":
        result = run_analyze_trajectories(
            db_path=args.db_path,
            harness_home=args.harness_home,
            claude_dir=args.claude_dir,
            cursor_dir=args.cursor_dir,
            copilot_dir=args.copilot_dir,
        )
    elif args.command == "bootstrap-prune":
        result = run_bootstrap_prune(
            harness_home=args.harness_home,
            repo_dir=args.repo,
            apply=args.apply,
            force=args.force,
            stale_days=args.stale_days,
            config_path=config_path,
        )
    elif args.command == "continual-learn":
        from pathlib import Path as _P

        _cl_bad = _P(args.bad_sample_file).read_text(encoding="utf-8") if args.bad_sample_file else None
        _cl_good = _P(args.good_sample_file).read_text(encoding="utf-8") if args.good_sample_file else None
        result = run_continual_learn(
            args.action,
            title=args.title,
            content=args.content,
            entry_id=args.entry_id,
            query=args.query,
            occurrences=args.occurrences,
            distinct_sessions=args.distinct_sessions,
            force_turn0=args.force_turn0,
            harness_home=args.harness_home,
            workspace=args.workspace,
            harnesses=args.harnesses,
            enforcing_check=args.enforcing_check or "",
            apply_hygiene=args.apply_hygiene,
            bad_sample=_cl_bad,
            good_sample=_cl_good,
            check_cmd=args.check_cmd,
        )
    elif args.command == "rlm-exec":
        result = run_rlm_exec(
            code=args.code,
            reset=args.reset,
            session_id=args.session_id,
            cwd=args.cwd,
            max_output_chars=args.max_output_chars,
            harness_home=args.harness_home,
        )
    elif args.command == "dune-check":
        result = run_dune_check(
            repo_dir=args.repo,
            paths=args.paths if args.paths else None,
            fix_mojibake=args.fix_mojibake,
            include_ui=args.include_ui,
            config_path=config_path,
        )
    elif args.command == "ui-contract":
        result = run_ui_contract(
            args.paths if args.paths else [],
            repo_dir=args.repo,
        )
    elif args.command == "deviation-audit":
        _cluster_cb = None
        if args.decision_tiebreaker:
            def _cluster_cb(grey_events: list[dict]) -> dict[str, str]:
                mapped: dict[str, str] = {}
                for ev_item in grey_events[:10]:
                    if not isinstance(ev_item, dict):
                        continue
                    ev_id = str(ev_item.get("id") or "")
                    if not ev_id:
                        continue
                    res_dt = run_decision_triage(
                        "deviation_cluster",
                        {"snippet": str(ev_item.get("text") or ""), "kind": str(ev_item.get("kind") or "")},
                        config_path=config_path,
                    )
                    if isinstance(res_dt, dict) and res_dt.get("meets_confidence_threshold"):
                        dec = res_dt.get("decision") or {}
                        m_cls = str(dec.get("mistake_class") or "").strip()
                        if m_cls and m_cls != "general_process_deviation":
                            mapped[ev_id] = m_cls
                return mapped

        result = run_deviation_audit(
            harness_home=args.harness_home,
            claude_dir=args.claude_dir,
            cursor_dir=args.cursor_dir,
            copilot_dir=args.copilot_dir,
            decision_cluster_fn=_cluster_cb,
            stage_buffer=not args.no_stage_buffer,
        )
    elif args.command == "smell-ledger":
        if args.action == "status":
            result = list_open_repeats(
                workspace=args.workspace if args.workspace != "default" else None,
                harness_home=args.harness_home,
            )
        elif args.action == "record":
            result = record_smell(
                args.workspace,
                args.smell,
                args.evidence,
                source=args.source,
                harness_home=args.harness_home,
            )
        else:
            from pathlib import Path as _P

            bad_s = _P(args.bad_sample_file).read_text(encoding="utf-8") if args.bad_sample_file else None
            good_s = _P(args.good_sample_file).read_text(encoding="utf-8") if args.good_sample_file else None
            result = encode_smell(
                args.workspace,
                args.smell,
                encoded_check=args.encoded_check,
                bad_sample=bad_s,
                good_sample=good_s,
                check_cmd=args.check_cmd,
                harness_home=args.harness_home,
            )
    elif args.command == "decision-triage":
        import json as _json

        if args.payload_json:
            pl = _json.loads(args.payload_json)
        else:
            pl = {"prompt": args.prompt}
        result = run_decision_triage(
            args.mode,
            pl,
            config_path=config_path,
            force_escalate=args.force_escalate,
        )
    elif args.command == "worktree-audit":
        result = run_worktree_audit(
            repo_dir=args.repo,
            worktree_root=args.worktree_root,
            base_ref=args.base_ref,
        )
    elif args.command == "needs-you":
        result = run_needs_you_sweep(repos=args.repos)
    elif args.command == "graph-query":
        idx = UnifiedGraphIndex()
        if args.action == "status":
            result = idx.status()
        elif args.action == "resolve":
            result = idx.resolve_entity(query=args.query, limit=args.limit)
        elif args.action == "blast-radius":
            result = idx.blast_radius(entity=args.entity or args.query, depth=args.depth, max_nodes=max(20, args.limit))
        elif args.action == "cross-links":
            result = idx.cross_links(repo_or_service=args.entity or args.query)
        else:
            result = idx.epistemic_context(query=args.query or args.entity, environment=args.environment)
    else:
        result = {"ok": False, "error": f"Unknown command: {args.command}"}

    return emit_result(result, args.command, artifact_dir=artifact_dir)


if __name__ == "__main__":
    sys.exit(main())
