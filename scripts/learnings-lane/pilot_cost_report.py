#!/usr/bin/env python3
"""pilot_cost_report.py: pilot cost per step and per model, compared with the to-seed pilot.

What: reads the lane cost log (lane_cost.py: one {"usd", "model"} line per call) and the case_runner usage log
  (bench_runner run.log.jsonl lines: model, usage tokens, cost_usd, duration_ms) and groups cost, tokens and minutes
  per step (lane, gate) and per model. A line without a model is kept under "unknown model", never dropped.
  Compares the totals with the to-seed pilot figures and notes that agents and models differ. No cost cap.
Usage: pilot_cost_report.py --skill NAME [--lane-log FILE] [--usage-log FILE] [--out FILE]
  Default --out: claude-code-shared/skills/improve-skill-benchmarks/runs/<skill>/pilot-cost.md
Who: run by hand after a pilot; nothing automated calls it.
"""
import argparse
import json
import sys
from pathlib import Path

UNKNOWN_MODEL = "unknown model"
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
RUNS_DIR = Path(__file__).resolve().parents[2] / "skills" / "improve-skill-benchmarks" / "runs"

# to-seed pilot figures
TO_SEED = {"minutes": 62, "usd": 75.0, "lane_calls": 123, "lane_usd": 24.51,
           "gate_runs": 44, "gate_usd": 50.89, "gate_tokens_per_run": 282_000, "gate_usd_per_run": 1.16}
DIFFER_NOTE = "Note: agents and models differ between the to-seed pilot and this one, so the figures are context, not a pass/fail bar."


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _lines(path):
    if not path:
        return
    try:
        text = Path(path).read_text()
    except OSError:
        return
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            yield rec


def _model(rec):
    model = rec.get("model")
    return model if isinstance(model, str) and model else UNKNOWN_MODEL


def _blank():
    return {"calls": 0, "usd": 0.0, "tokens": 0, "seconds": 0.0}


def collect(lane_log=None, usage_log=None):
    """{(step, model): {calls, usd, tokens, seconds}} from both logs."""
    rows = {}
    for rec in _lines(lane_log):
        usd = _num(rec.get("usd"))
        if usd is None:
            continue
        row = rows.setdefault(("lane", _model(rec)), _blank())
        row["calls"] += 1
        row["usd"] += usd
    for rec in _lines(usage_log):
        row = rows.setdefault(("gate", _model(rec)), _blank())
        row["calls"] += 1
        row["usd"] += _num(rec.get("cost_usd")) or 0.0
        usage = rec.get("usage") if isinstance(rec.get("usage"), dict) else {}
        row["tokens"] += sum(int(_num(usage.get(k)) or 0) for k in TOKEN_KEYS)
        row["seconds"] += (_num(rec.get("duration_ms")) or 0) / 1000.0
    return rows


def _sum(rows, step=None):
    tot = _blank()
    for (s, _), row in rows.items():
        if step in (None, s):
            for k in tot:
                tot[k] += row[k]
    return tot


def _line(label, row):
    return f"| {label} | {row['calls']} | {row['usd']:.2f} | {row['tokens']} | {row['seconds'] / 60:.1f} |"


def build_report(skill, lane_log=None, usage_log=None):
    rows = collect(lane_log, usage_log)
    head = "| {} | calls | USD | tokens | minutes |\n|---|---|---|---|---|"
    out = [f"# Pilot cost: {skill}", "", "## Per step", "", head.format("step")]
    for step in ("lane", "gate"):
        out.append(_line(step, _sum(rows, step)))
    out += ["", "## Per step and model", "", head.format("step / model")]
    for (step, model), row in sorted(rows.items()):
        out.append(_line(f"{step} / {model}", row))
    lane, gate, tot = _sum(rows, "lane"), _sum(rows, "gate"), _sum(rows)
    per_run_tokens = gate["tokens"] / gate["calls"] if gate["calls"] else 0
    per_run_usd = gate["usd"] / gate["calls"] if gate["calls"] else 0
    t = TO_SEED
    out += ["", "## Against the to-seed pilot", "", "| figure | this pilot | to-seed pilot |", "|---|---|---|",
            f"| total minutes | {tot['seconds'] / 60:.1f} | {t['minutes']} |",
            f"| total USD | {tot['usd']:.2f} | about {t['usd']:.0f} (API prices) |",
            f"| lane calls | {lane['calls']} | {t['lane_calls']} |",
            f"| lane USD | {lane['usd']:.2f} | {t['lane_usd']:.2f} |",
            f"| gate runs | {gate['calls']} | {t['gate_runs']} |",
            f"| gate USD | {gate['usd']:.2f} | {t['gate_usd']:.2f} |",
            f"| tokens per case run | {per_run_tokens:.0f} | about {t['gate_tokens_per_run'] // 1000}k |",
            f"| USD per case run | {per_run_usd:.2f} | {t['gate_usd_per_run']:.2f} |",
            "", DIFFER_NOTE, "", "No cost cap applies. Lane minutes are not logged (the lane log has cost only).", ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--skill", required=True)
    ap.add_argument("--lane-log")
    ap.add_argument("--usage-log")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    out = Path(args.out) if args.out else RUNS_DIR / args.skill / "pilot-cost.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_report(args.skill, args.lane_log, args.usage_log))
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
