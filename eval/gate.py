"""CI gate: fail the build if retrieval got worse than the committed baseline.

Rules (any one fails the build):
  - leaks > 0                       a role saw a doc it may not see: never allowed
  - recall or MRR dropped > MAX_DROP  one dev question = 1/46 = 0.022, so one flaky miss passes, two fail
  - the run used different settings (split, k, rewrite) than the baseline

Usage: python eval/gate.py results.json [--baseline eval/baseline.json]
To accept a better (or a deliberately changed) score, update eval/baseline.json in the same PR.
"""
import argparse, json, sys

MAX_DROP = 0.03
SETTINGS = ("split", "k", "rewrite")


def check(results, baseline):
    """Returns a list of failure reasons. Empty list = pass."""
    fails = [f"{s} is {results.get(s)!r}, baseline used {baseline[s]!r}"
             for s in SETTINGS if results.get(s) != baseline[s]]
    for mode, base in baseline["modes"].items():
        got = results.get("modes", {}).get(mode)
        if got is None:
            fails.append(f"{mode}: not in results")
            continue
        if got["leaks"] > 0:
            fails.append(f"{mode}: {got['leaks']} leaks")
        for metric in ("recall", "mrr"):
            if got[metric] < base[metric] - MAX_DROP:
                fails.append(f"{mode}: {metric} {got[metric]:.2f} < baseline {base[metric]:.2f} - {MAX_DROP}")
    return fails


def main():
    p = argparse.ArgumentParser()
    p.add_argument("results")
    p.add_argument("--baseline", default="eval/baseline.json")
    args = p.parse_args()
    results, baseline = json.load(open(args.results)), json.load(open(args.baseline))
    for mode, base in baseline["modes"].items():
        got = results.get("modes", {}).get(mode, {})
        new = sorted(set(got.get("missed", [])) - set(base.get("missed", [])))
        print(f"{mode}: recall {got.get('recall', 0):.2f} (base {base['recall']:.2f})  "
              f"MRR {got.get('mrr', 0):.2f} (base {base['mrr']:.2f})  leaks {got.get('leaks', '?')}  "
              f"new misses: {' '.join(new) or 'none'}")
    fails = check(results, baseline)
    for f in fails:
        print("FAIL:", f)
    print("gate:", "FAILED" if fails else "passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
