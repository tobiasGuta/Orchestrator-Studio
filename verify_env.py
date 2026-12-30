#!/usr/bin/env python3
"""Preflight environment verifier for Antigravity (`agy`) and OpenAI Codex (`codex`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from typing import Any

from backend.config import (
    STRIPPED_ENV_VARS,
    check_antigravity_zero_overage,
    load_config,
    parse_semver,
)
from backend.proc import capture
from backend.quota import probe_antigravity_quota, probe_codex_quota


async def _exec_capture(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        rc, out, err = await capture(cmd, timeout=timeout)
        return (
            rc,
            out.decode("utf-8", errors="replace").strip(),
            err.decode("utf-8", errors="replace").strip(),
        )
    except FileNotFoundError:
        return (127, "", f"Binary not found: {cmd[0]}")
    except TimeoutError:
        return (124, "", f"Command timed out: {' '.join(cmd)}")


async def run_preflight_checks(probe_quota: bool = False) -> dict[str, Any]:
    cfg = load_config()
    agy_bin = cfg.providers.antigravity.binary
    codex_bin = cfg.providers.openai.binary

    report: dict[str, Any] = {
        "git": {"ok": False},
        "env_isolation": {"ok": True, "shell_keys_present": []},
        "antigravity": {
            "ok": False,
            "binary": agy_bin,
            "min_version": cfg.providers.antigravity.min_version,
        },
        "openai": {"ok": False, "binary": codex_bin, "min_version": cfg.providers.openai.min_version},
        "zero_overage": {"ok": False, "issues": []},
    }

    present_keys = [k for k in STRIPPED_ENV_VARS if os.environ.get(k)]
    report["env_isolation"]["shell_keys_present"] = present_keys

    rc, out, err = await _exec_capture(["git", "--version"])
    report["git"] = {"ok": rc == 0, "version": out or err}

    if shutil.which(agy_bin):
        rc_v, out_v, err_v = await _exec_capture([agy_bin, "--version"])
        ver_str = out_v or err_v
        ver_ok = rc_v == 0 and parse_semver(ver_str) >= parse_semver(
            cfg.providers.antigravity.min_version
        )
        rc_a, out_a, err_a = await _exec_capture([agy_bin, "login", "--status"])
        auth_ok = rc_a == 0
        report["antigravity"].update(
            {
                "installed": True,
                "version": ver_str,
                "version_ok": ver_ok,
                "auth_ok": auth_ok,
                "auth_detail": out_a or err_a or ("signed in" if auth_ok else "not signed in"),
                "ok": ver_ok and auth_ok,
            }
        )
    else:
        report["antigravity"].update({"installed": False, "detail": f"'{agy_bin}' not found on PATH"})

    zo_ok, zo_issues = check_antigravity_zero_overage()
    report["zero_overage"] = {"ok": zo_ok, "issues": zo_issues}

    if shutil.which(codex_bin):
        rc_v, out_v, err_v = await _exec_capture([codex_bin, "--version"])
        ver_str = out_v or err_v
        ver_ok = rc_v == 0 and parse_semver(ver_str) >= parse_semver(cfg.providers.openai.min_version)
        rc_a, out_a, err_a = await _exec_capture([codex_bin, "login", "status"])
        auth_ok = rc_a == 0
        report["openai"].update(
            {
                "installed": True,
                "version": ver_str,
                "version_ok": ver_ok,
                "auth_ok": auth_ok,
                "auth_detail": out_a or err_a or ("signed in" if auth_ok else "not signed in"),
                "ok": ver_ok and auth_ok,
            }
        )
    else:
        report["openai"].update({"installed": False, "detail": f"'{codex_bin}' not found on PATH"})

    if probe_quota:
        agy_q, oai_q = await asyncio.gather(
            probe_antigravity_quota(agy_bin),
            probe_codex_quota(codex_bin),
        )
        report["quotas"] = {
            "antigravity": agy_q.to_dict(),
            "openai": oai_q.to_dict(),
        }

    report["openai"]["billing_verified"] = False
    report["ready_for_live_runs"] = bool(
        (not probe_quota or (oai_q.ok and not oai_q.blocked and agy_q.ok))
        and report["git"]["ok"]
        and report["antigravity"]["ok"]
        and report["openai"]["ok"]
        and (report["zero_overage"]["ok"] or not cfg.providers.antigravity.enforce_no_overage_credits)
    )
    return report


def _print_report(rep: dict[str, Any]) -> None:
    def mark(ok: bool) -> str:
        return "PASS" if ok else "WARN"

    print("=== Cross-Subscription Orchestrator Preflight ===")
    print(f"[{mark(rep['git']['ok'])}] Git: {rep['git'].get('version')}")
    keys = rep["env_isolation"]["shell_keys_present"]
    if keys:
        print(f"[INFO] Shell has API key env vars {keys} (automatically stripped from all workers)")
    else:
        print("[PASS] Shell has no pay-as-you-go API keys set")

    agy = rep["antigravity"]
    print(
        f"[{mark(agy['ok'])}] Antigravity ({agy['binary']}): "
        f"version={agy.get('version', 'missing')} (min {agy['min_version']}), "
        f"auth={agy.get('auth_detail', agy.get('detail', 'n/a'))}"
    )

    zo = rep["zero_overage"]
    print(f"[{mark(zo['ok'])}] Antigravity Zero-Overage Config:")
    for issue in zo["issues"]:
        print(f"       - {issue}")

    oai = rep["openai"]
    print(
        f"[{mark(oai['ok'])}] OpenAI Codex ({oai['binary']}): "
        f"version={oai.get('version', 'missing')} (min {oai['min_version']}), "
        f"auth={oai.get('auth_detail', oai.get('detail', 'n/a'))}"
    )

    print("[INFO] Codex extra billing settings are unverified. Studio checks included usage before dispatch.")
    if "quotas" in rep:
        print("\n--- Live Quota Probes ---")
        for prov, q in rep["quotas"].items():
            if not q["ok"]:
                print(f"  {prov}: ERROR ({q.get('error')})")
                continue
            if q.get("blocked"):
                print(f"  {prov}: BLOCKED ({q['blocked']})")
            for b in q["buckets"]:
                dis = " [DISABLED]" if b["disabled"] else ""
                print(
                    f"  {prov} | {b['pool_name']} ({b['window_type']}): "
                    f"{b['remaining_pct']}% left{dis} | resets: {b.get('reset_time') or 'n/a'}"
                )

    print(
        f"\nOverall live-run readiness: {'READY' if rep['ready_for_live_runs'] else 'NEEDS ATTENTION (Dry-Run UI still works)'}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify local Antigravity and Codex orchestrator environment."
    )
    parser.add_argument(
        "--probe-quota",
        action="store_true",
        help="Also execute live agy usage --json & codex app-server quota probes.",
    )
    parser.add_argument("--json", action="store_true", help="Output raw JSON report.")
    args = parser.parse_args()

    rep = asyncio.run(run_preflight_checks(probe_quota=args.probe_quota))
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        _print_report(rep)
    return 0 if rep["ready_for_live_runs"] else 1


if __name__ == "__main__":
    sys.exit(main())
