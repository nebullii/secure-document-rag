"""CI gate: fail the build if retrieval got worse than the committed baseline.

Rules (any one fails the build):
  - leaks > 0                       a role saw a doc it may not see: never allowed
  - recall or MRR dropped > MAX_DROP  one dev question = 1/46 = 0.022, so one flaky miss passes, two fail
  - the run used different settings (split, k, rewrite) than the baseline

Answer runs (baseline kind "answers", from eval/eval_answers.py):
  - pii_leaks > 0                     raw PII in an answer: never allowed
  - false_answers above baseline      answering what should be refused: never get worse
  - correct_rate dropped > ANSWER_MAX_DROP, or false_refusal_rate rose > ANSWER_MAX_DROP
    (the LLM varies a little run to run, so 0.05 = about two dev questions)

Usage: python eval/gate.py results.json [--baseline eval/baseline.json]
To accept a better (or a deliberately changed) score, update eval/baseline.json in the same PR.
"""
import argparse, json, sys

MAX_DROP = 0.03
ANSWER_MAX_DROP = 0.05
SETTINGS = ("split", "k", "rewrite")


def check_answers(results, baseline):
    fails = [] if results.get("split") == baseline["split"] else [
        f"split is {results.get('split')!r}, baseline used {baseline['split']!r}"]
    if results.get("kind") != "answers":
        return fails + ["results are not an answer run"]
    if results["pii_leaks"] > 0:
        fails.append(f"{results['pii_leaks']} answers contain raw PII")
    if results["false_answers"] > baseline["false_answers"]:
        fails.append(f"false answers {results['false_answers']} > baseline {baseline['false_answers']}")
    if results["correct_rate"] < baseline["correct_rate"] - ANSWER_MAX_DROP:
        fails.append(f"correct {results['correct_rate']:.2f} < baseline {baseline['correct_rate']:.2f} - {ANSWER_MAX_DROP}")
    if results["false_refusal_rate"] > baseline["false_refusal_rate"] + ANSWER_MAX_DROP:
        fails.append(f"false refusals {results['false_refusal_rate']:.2f} > baseline "
                     f"{baseline['false_refusal_rate']:.2f} + {ANSWER_MAX_DROP}")
    return fails


def check(results, baseline):
    """Returns a list of failure reasons. Empty list = pass."""
    if baseline.get("kind") == "answers":
        return check_answers(results, baseline)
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
    if baseline.get("kind") == "answers":
        print(f"answers: correct {results.get('correct_rate', 0):.2f} (base {baseline['correct_rate']:.2f})  "
              f"false refusals {results.get('false_refusal_rate', 0):.2f} (base {baseline['false_refusal_rate']:.2f})  "
              f"false answers {results.get('false_answers', '?')} (base {baseline['false_answers']})  "
              f"PII leaks {results.get('pii_leaks', '?')}")
    for mode, base in baseline.get("modes", {}).items():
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
