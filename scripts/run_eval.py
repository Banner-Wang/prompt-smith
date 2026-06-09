#!/usr/bin/env python3
"""prompt-smith eval engine.

Renders a prompt template across a suite of cases, runs each through a
pluggable model runner, scores the output with deterministic assertions
and (optionally) an LLM judge, then aggregates and reports.

The runner and judge are *external commands* so this engine stays model
agnostic. See references/test-cases.md and assets/suite.template.yaml.

Contracts
---------
runner: receives JSON on stdin -> {"prompt": str, "case": str, "vars": {...}}
        prints the model completion as raw text on stdout.
judge:  receives JSON on stdin -> {"prompt","output","rubric","case","vars"}
        prints JSON on stdout -> {"score": 0..1, "reasons": str}

Exit code is 0 when the suite's aggregate score >= threshold, else 1, so
the loop can branch on pass/fail without parsing output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


# --------------------------------------------------------------------------
# suite loading (json natively, yaml if available)
# --------------------------------------------------------------------------
def load_suite(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError:
            sys.exit(
                "ERROR: suite is YAML but PyYAML is not installed.\n"
                "Run `pip install pyyaml`, or convert the suite to .json."
            )
        return yaml.safe_load(text)
    return json.loads(text)


def suite_fingerprint(suite: dict) -> str:
    """Hash the parts of the suite that, if changed, invalidate prior scores.

    Covers cases (vars/asserts/rubric), runner, judge command+rubric, weights,
    and threshold — everything that affects a score. Excludes prompt_file,
    since the whole point is to swap that across versions against a frozen
    suite. A changed fingerprint means cross-version comparison is unsafe.
    """
    material = {
        "cases": suite.get("cases", []),
        "runner": suite.get("runner"),
        "judge": suite.get("judge"),
        "weight_judge": suite.get("weight_judge"),
        "weight_asserts": suite.get("weight_asserts"),
        "threshold": suite.get("threshold"),
    }
    blob = json.dumps(material, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------------
# template rendering: {{var}} and #var# placeholders
# --------------------------------------------------------------------------
def render(template: str, variables: dict) -> str:
    out = template
    for key, val in (variables or {}).items():
        out = out.replace("{{" + key + "}}", str(val))
        out = out.replace("#" + key + "#", str(val))
    return out


# --------------------------------------------------------------------------
# deterministic assertions
# --------------------------------------------------------------------------
def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def run_assert(spec: dict, output: str) -> tuple[bool, str]:
    kind = spec.get("type")
    val = spec.get("value")
    o = output if spec.get("case_sensitive") else output.lower()
    needle = str(val) if spec.get("case_sensitive") else str(val).lower()

    if kind == "contains":
        return (needle in o, f"contains {val!r}")
    if kind == "not_contains":
        return (needle not in o, f"not_contains {val!r}")
    if kind == "regex":
        flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
        return (re.search(str(val), output, flags) is not None, f"regex {val!r}")
    if kind == "not_regex":
        flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
        return (re.search(str(val), output, flags) is None, f"not_regex {val!r}")
    if kind == "max_words":
        wc = word_count(output)
        return (wc <= int(val), f"max_words {val} (got {wc})")
    if kind == "min_words":
        wc = word_count(output)
        return (wc >= int(val), f"min_words {val} (got {wc})")
    if kind == "max_chars":
        return (len(output) <= int(val), f"max_chars {val} (got {len(output)})")
    if kind == "json_valid":
        try:
            json.loads(output)
            return (True, "json_valid")
        except Exception as exc:  # noqa: BLE001
            return (False, f"json_valid failed: {exc}")
    if kind == "line_count_max":
        n = len([ln for ln in output.splitlines() if ln.strip()])
        return (n <= int(val), f"line_count_max {val} (got {n})")
    return (False, f"unknown assert type {kind!r}")


# --------------------------------------------------------------------------
# external command helpers
# --------------------------------------------------------------------------
def call_cmd(command: str, payload: dict, timeout: int) -> str:
    proc = subprocess.run(
        command,
        shell=True,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {command}\n{proc.stderr.strip()}"
        )
    return proc.stdout


def run_judge(command: str, payload: dict, timeout: int) -> tuple[float, str]:
    raw = call_cmd(command, payload, timeout)
    try:
        data = json.loads(raw)
        return float(data["score"]), str(data.get("reasons", ""))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"judge returned unparseable output: {raw!r} ({exc})")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="prompt-smith eval engine")
    ap.add_argument("suite", help="path to suite .yaml/.json")
    ap.add_argument("--prompt", help="override prompt_file from the suite")
    ap.add_argument("--out", help="write full JSON results here")
    ap.add_argument("--timeout", type=int, default=120, help="per-command timeout (s)")
    ap.add_argument("--quiet", action="store_true", help="only print the summary line")
    args = ap.parse_args()

    suite_path = Path(args.suite)
    suite = load_suite(suite_path)
    base = suite_path.parent

    prompt_file = args.prompt or suite["prompt_file"]
    prompt_path = (base / prompt_file) if not Path(prompt_file).is_absolute() else Path(prompt_file)
    template = prompt_path.read_text(encoding="utf-8")

    runner = suite["runner"]
    judge_cfg = suite.get("judge") or {}
    judge_cmd = judge_cfg.get("command")
    rubric = judge_cfg.get("rubric", "")

    w_judge = float(suite.get("weight_judge", 0.5 if judge_cmd else 0.0))
    w_assert = float(suite.get("weight_asserts", 1.0 - w_judge))
    if w_judge + w_assert == 0:
        w_assert = 1.0
    threshold = float(suite.get("threshold", 0.8))

    results = []
    for case in suite["cases"]:
        name = case.get("name", "case")
        variables = case.get("vars", {})
        rendered = render(template, variables)

        try:
            output = call_cmd(runner, {"prompt": rendered, "case": name, "vars": variables}, args.timeout)
        except Exception as exc:  # noqa: BLE001
            results.append({"case": name, "error": str(exc), "score": 0.0})
            if not args.quiet:
                print(f"  ✗ {name}: RUNNER ERROR — {exc}")
            continue

        # assertions
        assert_specs = case.get("asserts", [])
        assert_details = [(*run_assert(s, output), s) for s in assert_specs]
        passed = sum(1 for ok, _, _ in assert_details if ok)
        assert_score = (passed / len(assert_specs)) if assert_specs else None

        # judge
        judge_score = None
        judge_reasons = ""
        case_rubric = case.get("rubric", rubric)
        if judge_cmd and case_rubric:
            judge_score, judge_reasons = run_judge(
                judge_cmd,
                {"prompt": rendered, "output": output, "rubric": case_rubric,
                 "case": name, "vars": variables},
                args.timeout,
            )

        # combine present components by weight
        parts, weights = [], []
        if assert_score is not None:
            parts.append(assert_score); weights.append(w_assert)
        if judge_score is not None:
            parts.append(judge_score); weights.append(w_judge)
        score = sum(p * w for p, w in zip(parts, weights)) / sum(weights) if weights else 0.0

        results.append({
            "case": name,
            "score": round(score, 4),
            "assert_score": assert_score,
            "judge_score": judge_score,
            "judge_reasons": judge_reasons,
            "failed_asserts": [d for ok, d, _ in assert_details if not ok],
            "output": output,
        })

        if not args.quiet:
            mark = "✓" if score >= threshold else "✗"
            bits = []
            if assert_score is not None:
                bits.append(f"asserts {passed}/{len(assert_specs)}")
            if judge_score is not None:
                bits.append(f"judge {judge_score:.2f}")
            print(f"  {mark} {name}: {score:.2f} ({', '.join(bits)})")
            for d in (d for ok, d, _ in assert_details if not ok):
                print(f"      ✗ {d}")
            if judge_reasons and judge_score is not None and judge_score < threshold:
                print(f"      judge: {judge_reasons.strip()[:300]}")

    scored = [r for r in results if "score" in r]
    agg = sum(r["score"] for r in scored) / len(scored) if scored else 0.0
    passed_cases = sum(1 for r in scored if r["score"] >= threshold)

    summary = {
        "prompt_file": str(prompt_path),
        "suite_hash": suite_fingerprint(suite),
        "aggregate_score": round(agg, 4),
        "threshold": threshold,
        "passed_cases": passed_cases,
        "total_cases": len(scored),
        "pass": agg >= threshold,
        "results": results,
    }

    if args.out:
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    verdict = "PASS" if summary["pass"] else "FAIL"
    print(f"\n{verdict}  aggregate={agg:.3f}  threshold={threshold}  "
          f"cases={passed_cases}/{len(scored)}  prompt={prompt_path.name}")
    return 0 if summary["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
