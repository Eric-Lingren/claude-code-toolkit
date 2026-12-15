#!/usr/bin/env python3
"""Safety monitor of the pr-revise watcher: reads the decision log and pauses only the failed piece.

What: two checks per repo, both through switch.pause (the only switch path here, so the monitor
  can write "paused" and nothing else):
  - dropped-but-needed rows >= dropped_but_needed_limit pause ignore_pile for that repo, so those
    comments go to Ask.
  - keep rate over the last `window` reviewed Fix items (share the user kept: decision keep or
    fix), checked once at least `min_reviewed` exist, below keep_rate_floor pauses auto_fix, so
    the user gets plans.
  Evidence older than the last time the user switched that piece back on is ignored, so the
  same old rows do not undo it.
  On a pause that changed the switch: one alert names the exact comment and failing rule, and the
  offending case is added (pinned) to the benchmark store (benchmark.py). The pause reason is
  logged in the switch change log. Not routed through the learnings lane.
When: review_session.py after each decision-log write, and once per watcher tick.

Thresholds live in contracts/pr-revise-safety-thresholds.json (schema next to it) and nowhere
else. There are no flags for them.

CLI:  safety_monitor.py run     (exit 0; prints the pauses made as JSON)
"""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_json  # noqa: E402
import config  # noqa: E402
import benchmark  # noqa: E402
import decision_log  # noqa: E402
import switch  # noqa: E402

KEPT = ("keep", "fix")
TAIL_BYTES = 4096
ALERT_KIND = "safety"


class ThresholdError(Exception):
    pass


def load_thresholds():
    """The thresholds file, validated against its schema."""
    import jsonschema
    try:
        with open(config.SAFETY_THRESHOLDS) as fh:
            data = json.load(fh)
        with open(config.SAFETY_THRESHOLDS_SCHEMA) as fh:
            jsonschema.validate(data, json.load(fh))
    except (OSError, ValueError, jsonschema.ValidationError) as e:
        raise ThresholdError(f"bad safety thresholds: {e}")
    return data


def _when(ts):
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.astimezone()


def _last_reenabled():
    """{(repo, piece): datetime the user last switched it back on} from the switch change log."""
    out = {}
    try:
        with open(config.SWITCH_LOG) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("to") != switch.PAUSED and _when(r.get("ts")):
                    out[(r["repo"], r["piece"])] = _when(r["ts"])
    except OSError:
        pass
    return out


def _after(row, cutoff):
    if cutoff is None:
        return True
    t = _when(row.get("timestamp"))
    return t is None or t > cutoff


def _repo_of(pr_key):
    return pr_key.partition("#")[0]


def _find_decision(rows, pr_key, comment_id):
    for r in rows:
        if r.get("kind") == "decision" and r["pr"] == pr_key and r["comment_id"] == comment_id:
            return r
    return None


def _dropped_but_needed(rows, th, reenabled):
    """{repo: pause} for repos with enough dropped-but-needed rows."""
    by_repo = {}
    for r in rows:
        if r.get("kind") == "dropped_but_needed":
            repo = _repo_of(r["pr"])
            if _after(r, reenabled.get((repo, "ignore_pile"))):
                by_repo.setdefault(repo, []).append(r)
    out = {}
    for repo, hits in by_repo.items():
        if len(hits) < th["dropped_but_needed_limit"]:
            continue
        last = hits[-1]
        orig = _find_decision(rows, last["pr"], last["of_comment_id"])
        rule = orig["rule_id"] if orig else "unknown"
        reason = (f"dropped-but-needed: comment {last['comment_id']} in {last['pr']} re-raised a dropped "
                  f"Fix ({last['of_comment_id']}); failing rule {rule}")
        out[repo] = {"repo": repo, "piece": "ignore_pile", "reason": reason,
                     "comment_id": last["comment_id"], "rule_id": rule,
                     "stamp": last["timestamp"], "cases": [orig] if orig else []}
    return out


def _keep_rate(rows, th, reenabled):
    """{repo: pause} for repos whose keep rate over the window is below the floor."""
    by_repo = {}
    for r in rows:
        if r.get("kind") == "decision" and r["pile"] == "fix":
            repo = _repo_of(r["pr"])
            if _after(r, reenabled.get((repo, "auto_fix"))):
                by_repo.setdefault(repo, []).append(r)
    out = {}
    for repo, items in by_repo.items():
        window = items[-th["window"]:]
        if len(window) < th["min_reviewed"]:
            continue
        kept = sum(1 for r in window if r["decision"] in KEPT)
        rate = kept / len(window)
        if rate >= th["keep_rate_floor"]:
            continue
        dropped = [r for r in window if r["decision"] not in KEPT]
        counts = {}
        for r in dropped:
            counts[r["rule_id"]] = counts.get(r["rule_id"], 0) + 1
        rule = max(counts, key=lambda k: counts[k])
        last = dropped[-1]
        reason = (f"keep rate {rate:.0%} over the last {len(window)} reviewed Fix items is below "
                  f"{th['keep_rate_floor']:.0%}; failing rule {rule}; latest dropped comment "
                  f"{last['comment_id']} in {last['pr']}")
        out[repo] = {"repo": repo, "piece": "auto_fix", "reason": reason,
                     "comment_id": last["comment_id"], "rule_id": rule,
                     "stamp": last["timestamp"], "cases": dropped}
    return out


def _alert(notifier, p):
    title = f"PR revise: {p['piece']} paused for {p['repo']}"
    message = f"Comment {p['comment_id']} failed rule {p['rule_id']}. {p['reason']}"
    key = f"{p['repo']}|{p['piece']}|{p['comment_id']}|{p['stamp']}"
    try:
        notifier(ALERT_KIND, key, title, message)
    except Exception:  # noqa: BLE001 - an alert must never stop the monitor
        pass


def _state_path():
    return os.path.join(config.STATE_DIR, "safety-monitor-state.json")


def _load_state():
    try:
        with open(_state_path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _tail_hash(fh, end):
    start = max(0, end - TAIL_BYTES)
    fh.seek(start)
    return hashlib.sha256(fh.read(end - start)).hexdigest()


def _scan(path, saved):
    """Look at one log against its saved offset.

    Returns (new_lines, new_state, full). new_lines are the complete lines after the saved offset.
    full is True whenever the log cannot be shown to be append-only since the last successful run
    (no saved state, truncation, rewritten bytes before the offset): the caller then evaluates
    everything, exactly as before. A trailing partial line is left unconsumed.
    """
    try:
        fh = open(path, "rb")
    except OSError:
        # A log that does not exist is empty; it only counts as changed if we had seen content.
        return [], {"offset": 0, "tail": "", "mtime_ns": 0}, not (isinstance(saved, dict) and saved.get("offset") == 0)
    with fh:
        st = os.fstat(fh.fileno())
        size = st.st_size
        off = saved.get("offset") if isinstance(saved, dict) else None
        full = not isinstance(off, int) or off > size or off < 0
        if not full and off > 0 and _tail_hash(fh, off) != saved.get("tail"):
            full = True  # bytes before the offset changed (rewrite or rollback)
        if not full and size == off and st.st_mtime_ns != saved.get("mtime_ns"):
            full = True  # same size, touched since: rewritten in place
        start = 0 if full else off
        fh.seek(start)
        data = fh.read()
        end = data.rfind(b"\n") + 1
        lines = data[:end].decode("utf-8", "replace").splitlines()
        new_off = start + end
        return lines, {"offset": new_off, "tail": _tail_hash(fh, new_off) if new_off else "",
                       "mtime_ns": st.st_mtime_ns}, full


def _repos_in(lines, key):
    """Repos named by new log lines. None means a line could not be read (evaluate everything)."""
    repos = set()
    for line in lines:
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            repos.add(_repo_of(r["pr"]) if key == "pr" else r["repo"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
    return repos


def _thresholds_stamp(th):
    return hashlib.sha256(json.dumps(th, sort_keys=True).encode()).hexdigest()


def run(notifier=None, log_path=None):
    """Check the decision log; pause what failed. Returns the pauses that changed the switch.

    Neither rule looks at the clock: a repo's verdict is a function of its own decision rows and of
    its re-enable events in the switch log. So a repo with no new rows in either log since the last
    successful run cannot newly cross a threshold, and only repos named by new rows are evaluated
    (still against the full history, since the keep-rate window needs the older rows). Anything
    that cannot be shown to be append-only (no saved offset, truncation, rewritten bytes, changed
    thresholds) evaluates every repo. Offsets are saved only after a clean evaluation.
    """
    if notifier is None:
        import alerts
        notifier = alerts.banner_once
    th = load_thresholds()
    dpath = log_path or config.DECISION_LOG
    state = _load_state()
    entry = state.get(dpath) if isinstance(state.get(dpath), dict) else {}
    dlines, dstate, dfull = _scan(dpath, entry.get("decision"))
    slines, sstate, sfull = _scan(config.SWITCH_LOG, entry.get("switch"))
    stamp = _thresholds_stamp(th)
    touched = None
    if not (dfull or sfull or entry.get("thresholds") != stamp):
        drepos, srepos = _repos_in(dlines, "pr"), _repos_in(slines, "repo")
        if drepos is not None and srepos is not None:
            touched = drepos | srepos
    if touched is not None and not touched:
        return []
    rows = decision_log.all_rows(log_path)
    reenabled = _last_reenabled()
    found = list(_dropped_but_needed(rows, th, reenabled).values()) + list(_keep_rate(rows, th, reenabled).values())
    if touched is not None:
        found = [p for p in found if p["repo"] in touched]
    done = []
    for p in found:
        if not switch.pause(p["repo"], p["piece"], p["reason"], by="safety"):
            continue
        for row in p["cases"]:
            benchmark.add_case(benchmark.case_from_decision(row, p["reason"]), pinned=True)
        _alert(notifier, p)
        done.append({k: p[k] for k in ("repo", "piece", "reason", "comment_id", "rule_id")})
    state[dpath] = {"decision": dstate, "switch": sstate, "thresholds": stamp}
    os.makedirs(config.STATE_DIR, exist_ok=True)
    atomic_json.write_json(_state_path(), state, prefix=".safety-monitor-", sort_keys=True)
    return done


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    return ap


def main(argv=None):
    _parser().parse_args(argv)
    try:
        print(json.dumps(run()))
    except (ThresholdError, switch.StateError, switch.SwitchError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
