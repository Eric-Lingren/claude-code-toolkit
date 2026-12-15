#!/usr/bin/env python3
"""score_slices.py - turn raw scorer results into the gates and scores files.

  score_slices.py --thresholds bot.json --specs specs.json --results results.json
                  --gates gates.json --scores scores.json [--waive NAME ...]

specs    JSON list of slice specs
results  JSON {slice_id: <slice-scorer output: complexity, explanation, review_flags>}

For each spec it runs the path flags and the gate, then writes
  gates   {slice_id: {size_label, review_label, band, band_reason, flags[]}}
  scores  {slice_id: <scorer output>}
Re-split and edit rounds pass only the new results: a slice with no result keeps
the entry already in the output files. Ids no longer in specs are dropped. A
slice with neither is an error and nothing is written.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate import gate  # noqa: E402
from path_flags import flag_paths  # noqa: E402


def load(path):
    return json.loads(Path(path).read_text())


def load_existing(path):
    return load(path) if Path(path).exists() else {}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("thresholds", "specs", "results", "gates", "scores"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--waive", nargs="*", default=[])
    args = parser.parse_args(argv)
    try:
        thresholds, specs, results = load(args.thresholds), load(args.specs), load(args.results)
        old_gates, old_scores = load_existing(args.gates), load_existing(args.scores)
        gates, scores = {}, {}
        for spec in specs:
            slice_id = spec["id"]
            if slice_id in results:
                result = results[slice_id]
                scorer = {"score": result["complexity"], "flags": result["review_flags"]}
                gates[slice_id] = gate(thresholds, spec, scorer, flag_paths(spec), args.waive)
                scores[slice_id] = result
            elif slice_id in old_gates and slice_id in old_scores:
                gates[slice_id], scores[slice_id] = old_gates[slice_id], old_scores[slice_id]
            else:
                raise ValueError(f"no scorer result for {slice_id}")
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"score_slices: {err}", file=sys.stderr)
        return 1
    Path(args.gates).write_text(json.dumps(gates, indent=2) + "\n")
    Path(args.scores).write_text(json.dumps(scores, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
