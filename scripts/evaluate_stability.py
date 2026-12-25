import argparse
import csv
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

if __package__:
    from .evaluate_repair import normalize, read_outcomes
else:
    from evaluate_repair import normalize, read_outcomes


def paired_test(gopher, other):
    differences = [gopher[bug] - other[bug] for bug in gopher.keys() | other.keys()]
    observed = sum(differences)
    distribution = Counter({0: 1})
    for diff in differences:
        if diff:
            updated = Counter()
            for total, count in distribution.items():
                updated[total + diff] += count
                updated[total - diff] += count
            distribution = updated
    extreme = sum(n for total, n in distribution.items() if abs(total) >= abs(observed))
    return observed / 3, extreme / sum(distribution.values())


def holm(values):
    result = {}
    previous = 0
    for index, name in enumerate(sorted(values, key=values.get)):
        previous = min(1, max(previous, (len(values) - index) * values[name]))
        result[name] = previous
    return result


def load_runs(root, archive=False):
    cohort = None
    for strategy in ("fixed_dual", "progressive_simple", "progressive_gopher"):
        counts, frequency = [], Counter()
        for number in range(1, 4):
            name = strategy.replace("_", "-") if archive else strategy
            folder = root / name / f"run-{number}"
            if archive:
                rows = json.loads((folder / "D4j-2.0-res.json").read_text(encoding="utf-8-sig"))
                correct = {normalize(row["bug_id"]) for row in rows}
            else:
                bugs = read_outcomes(folder / "outcomes.csv")
                if cohort is not None and cohort != set(bugs):
                    raise ValueError(f"{folder}: inconsistent evaluation set")
                cohort = set(bugs)
                if any(label is None for _, label in bugs.values()):
                    raise ValueError(f"{folder}: incomplete correctness labels")
                correct = {bug for bug, (_, label) in bugs.items() if label}
            counts.append(len(correct))
            frequency.update(correct)
        yield strategy, counts, frequency


def main():
    parser = argparse.ArgumentParser(description="Reproduce three-run consistency and exact paired tests for Section 5.3.")
    parser.add_argument("root", type=Path, help="Directory containing three strategy directories")
    parser.add_argument("--archive", action="store_true", help="Read archived correct-only JSON lists")
    args = parser.parse_args()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    frequencies = {}
    writer.writerow(["strategy", "run1", "run2", "run3", "mean", "sample_sd", "at_least_1", "at_least_2", "all_3"])
    for name, counts, freq in load_runs(args.root, args.archive):
        frequencies[name] = freq
        writer.writerow([name, *counts, f"{statistics.mean(counts):.2f}", f"{statistics.stdev(counts):.2f}",
                         *(sum(n >= threshold for n in freq.values()) for threshold in (1, 2, 3))])

    gopher = frequencies.pop("progressive_gopher")
    tests = {name: paired_test(gopher, other) for name, other in frequencies.items()}
    adjusted = holm({name: p for name, (_, p) in tests.items()})
    writer.writerow(["progressive_gopher_vs", "mean_gain", "exact_p", "holm_p"])
    for name, (gain, p) in tests.items():
        writer.writerow([name, f"{gain:.2f}", f"{p:.6f}", f"{adjusted[name]:.4f}"])


if __name__ == "__main__":
    main()
