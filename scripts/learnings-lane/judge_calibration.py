#!/usr/bin/env python3
"""judge_calibration.py: calibration sets for judge setups, trust marking, and the rebuild spot-check sampler.

What:
  Calibration set: skills/improve-skill-benchmarks/runs/<skill>/calibration.json
    {"known_bad":  [{"id", "input", "output", "assertion"}],   outputs from real corrections: a judge must FAIL them
     "known_good": [{"id", "input", "output", "assertion"}]}   outputs from runs the user accepted: a judge must PASS them
  add_entry sanitizes input and output with test_case_builder.sanitize_output (same rule as test case inputs), so the
    file is safe to commit.
  check_judge(judge, calibration): judge is a callable (input, output, assertion) -> bool (True = pass). A known-bad that
    passes or a known-good that fails is judged once more; wrong both times marks the setup untrusted, right on the
    recheck is noise. Result {"trusted", "failures": [{"id", "set", "judged"}], "rechecked": [{"id", "set", "first"}]}.
    A set with no entries at all is untrusted too (nothing proves the judge).
  Trust record: runs/<skill>/judge_trust.json, written by record_trust. eval_score refuses to score with an untrusted record.
  sample_verdicts(results, n=20): about 20 judge verdicts for the user to spot-check at each rebuild: input, output,
    assertion, verdict. Draws all when fewer exist. Only judged (voted) assertions are sampled; scripted ones need no check.
  fill_from_history(calibration, history, ...): fills the sets from real history. history is a list of records
    {"id", "input", "assertion", "output" or "output_path", "corrected": bool, "downstream_used": bool, "downstream": "..."}.
    corrected -> known_bad (the real output the user corrected). downstream_used (and not corrected) -> known_good (a final
    version the user kept and used downstream, e.g. a seed that went on to /to-tasks or a task file that got built; the
    downstream use is the acceptance signal). Text comes from "output" or is read from "output_path" at build time and
    snapshotted (sanitized) into calibration.json, so a deleted transcript does not matter later: entries already on
    disk are kept, ids are not added twice, and a record whose source is gone and not yet snapshotted is skipped.
  set_sizes / small_sets: entry counts per set; sets under MIN_ENTRIES (5) are reported, not blocking.
  Judges from another model family are not used: this module only ever calls the judge callable it is given.
Who: the improve-skill-benchmarks rebuild path and eval_score.
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_case_builder import sanitize_output  # noqa: E402
import eval_score  # noqa: E402

SAMPLE_SIZE = 20
SETS = ("known_bad", "known_good")
MIN_ENTRIES = 5


UntrustedJudgeError = eval_score.UntrustedJudgeError
require_trusted = eval_score.require_trusted


def calibration_path(runs_dir):
    return Path(runs_dir) / "calibration.json"


def trust_path(runs_dir):
    return Path(runs_dir) / "judge_trust.json"


def load_calibration(path):
    p = Path(path)
    if not p.is_file():
        return {s: [] for s in SETS}
    data = json.loads(p.read_text())
    return {s: list(data.get(s) or []) for s in SETS}


def save_calibration(path, calibration):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({s: calibration.get(s, []) for s in SETS}, indent=2) + "\n")


def add_entry(calibration, which, entry_id, input_text, output_text, assertion, dotfiles=False, names=()):
    """Add a sanitized entry to known_bad or known_good. Returns the entry."""
    if which not in SETS:
        raise ValueError(f"set must be one of {SETS}")
    entry = {
        "id": entry_id,
        "input": sanitize_output(input_text, dotfiles, names),
        "output": sanitize_output(output_text, dotfiles, names),
        "assertion": assertion,
    }
    calibration.setdefault(which, []).append(entry)
    return entry


def _read_text(record, key):
    if isinstance(record.get(key), str):
        return record[key]
    path = record.get(key + "_path")
    if path:
        try:
            return Path(path).read_text()
        except OSError:
            return None
    return None


def fill_from_history(calibration, history, dotfiles=False, names=()):
    """Add known_bad (corrected) and known_good (kept and used downstream) entries from history records.
    Returns {"added": {set: n}, "skipped": [{"id", "reason"}]}."""
    added = {s: 0 for s in SETS}
    skipped = []
    for rec in history or []:
        rid = rec.get("id")
        if rec.get("corrected"):
            which = "known_bad"
        elif rec.get("downstream_used"):
            which = "known_good"
        else:
            skipped.append({"id": rid, "reason": "neither corrected nor used downstream"})
            continue
        if any(e.get("id") == rid for s in SETS for e in calibration.get(s) or []):
            continue  # already snapshotted
        output = _read_text(rec, "output")
        if not output:
            skipped.append({"id": rid, "reason": "source output not available"})
            continue
        add_entry(calibration, which, rid, _read_text(rec, "input") or "", output, rec.get("assertion", ""),
                  dotfiles=bool(rec.get("dotfiles")) or dotfiles, names=names)
        added[which] += 1
    return {"added": added, "skipped": skipped}


def set_sizes(calibration):
    return {s: len(calibration.get(s) or []) for s in SETS}


def small_sets(calibration, minimum=MIN_ENTRIES):
    """{set: size} for every set with fewer than minimum entries."""
    return {s: n for s, n in set_sizes(calibration).items() if n < minimum}


def check_judge(judge, calibration):
    """Run the judge over both sets. {"trusted": bool, "failures": [...], "rechecked": [...], "checked": int}.
    An entry the judge gets wrong is judged once more; it is a failure only when the judge is wrong both times. A judge
    wrong once and right on the recheck is noise, listed in rechecked."""
    failures, rechecked, checked = [], [], 0
    for which in SETS:
        for e in calibration.get(which) or []:
            checked += 1
            args = (e.get("input", ""), e.get("output", ""), e.get("assertion", ""))
            passed = bool(judge(*args))
            if passed == (which == "known_good"):
                continue
            again = bool(judge(*args))
            if again == (which == "known_good"):
                rechecked.append({"id": e.get("id"), "set": which, "first": "pass" if passed else "fail"})
                continue
            failures.append({"id": e.get("id"), "set": which, "judged": "pass" if passed else "fail"})
    return {"trusted": checked > 0 and not failures, "failures": failures, "rechecked": rechecked, "checked": checked}


def record_trust(runs_dir, setup_id, result):
    """Write the trust record for a judge setup. Returns the record. result["reason"], when given, is kept: why a setup
    is untrusted without a calibration failure."""
    rec = {"setup": setup_id, "trusted": bool(result["trusted"]), "failures": result.get("failures", [])}
    if result.get("rechecked"):
        rec["rechecked"] = result["rechecked"]
    if result.get("reason"):
        rec["reason"] = result["reason"]
    p = trust_path(runs_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=2) + "\n")
    return rec


def load_trust(runs_dir):
    p = trust_path(runs_dir)
    return json.loads(p.read_text()) if p.is_file() else None


def sample_verdicts(results, n=SAMPLE_SIZE, seed=None):
    """Up to n judge verdicts drawn from results: [{"case_id", "input", "output", "assertion", "verdict"}]."""
    pool = []
    for c in results.get("cases") or []:
        if c.get("retired"):
            continue
        for a in c.get("assertions") or []:
            if isinstance(a.get("result"), bool):
                continue  # scripted, no judge involved
            out = eval_score.assertion_outcome(a)
            if out is None:
                continue
            pool.append({
                "case_id": c.get("id"),
                "input": c.get("input"),
                "output": c.get("output"),
                "assertion": a.get("assertion", a.get("text")),
                "verdict": "pass" if out else "fail",
            })
    if len(pool) <= n:
        return pool
    return random.Random(seed).sample(pool, n)
