import argparse
import csv
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

SINGLE_LINE = Path(__file__).resolve().parents[1] / "Gopher" / "execution" / "single-line bugs"


def normalize(value):
    quixbug = re.fullmatch(r"QuixBugs[-_]([A-Za-z0-9_-]+)(?:\.(?:java|py))?", value.strip(), re.IGNORECASE)
    if quixbug:
        return f"QuixBugs-{quixbug.group(1).lower()}"
    match = re.fullmatch(r"([A-Za-z]+)[_-](\d+)(?:\.java)?", value.strip())
    if not match:
        raise ValueError(f"Invalid Defects4J ID: {value!r}")
    project, number = match.groups()
    return f"{'Collections' if project == 'Collection' else project}-{int(number)}"


def read_outcomes(path):
    bugs = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            bug = normalize(row["bug_id"])
            label = row["correct"].strip()
            if bug in bugs:
                raise ValueError(f"{path}: duplicate ID {bug}")
            if row["status"] in ("failed", "timeout") and not label and not row["round"]:
                bugs[bug] = (0, False)
            elif row["status"] == "plausible" and row["round"] in ("1", "2", "3") and label in ("", "0", "1"):
                bugs[bug] = (int(row["round"]), None if not label else label == "1")
            else:
                raise ValueError(f"{path}: incomplete run or invalid outcome for {bug}")
    if not bugs:
        raise ValueError(f"{path}: empty run")
    return bugs


def groups(ids):
    for project in sorted({bug.split("-")[0] for bug in ids}):
        yield project, {bug for bug in ids if bug.startswith(project + "-")}
    yield "Overall", set(ids)


def percentage(count, total):
    value = (Decimal(100 * count) / total).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{value}%"


def summarize(bugs, ids, round_number):
    passed = [bugs[bug][1] for bug in ids if 0 < bugs[bug][0] <= round_number]
    pending = passed.count(None)
    correct = passed.count(True)
    return [len(ids), len(passed), "" if pending else correct, pending, percentage(len(passed), len(ids)),
            "" if pending else percentage(correct, len(ids))]


def read_ids(path):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = csv.DictReader(handle)
            if "status" in (rows.fieldnames or []):
                outcomes = read_outcomes(path)
                if any(label is None for _, label in outcomes.values()):
                    raise ValueError(f"{path}: finish manual review first")
                return {bug for bug, (_, label) in outcomes.items() if label}
            values = [row["bug_id"] for row in rows]
    else:
        values = re.split(r"[,\s]+", path.read_text(encoding="utf-8-sig").strip())
    ids = {normalize(value) for value in values}
    if len(ids) != len(values):
        raise ValueError(f"{path}: duplicate ID")
    return ids


def single_line(writer, directory, gemini, gpt):
    cohort = read_ids(directory / "single-line-bug id.txt")
    if len(cohort) != 78:
        raise ValueError("Expected the 78 verified common bugs.")
    methods = {}
    for name, full in (("ChatRepair", None), ("Gopher-Gemini", gemini), ("Gopher-GPT-3.5", gpt)):
        ids = read_ids(directory / f"{name}.txt")
        if ids - cohort:
            raise ValueError(f"{name}: outside the common subset: {sorted(ids - cohort)}")
        if full:
            diff = ids ^ (read_ids(full) & cohort)
            if diff:
                raise ValueError(f"{name}: archive disagrees on {sorted(diff)}")
        methods[name] = ids
    writer.writerow(["project", "common", *methods])
    for project, ids in groups(cohort):
        writer.writerow([project, len(ids), *(len(ids & method) for method in methods.values())])


def main():
    parser = argparse.ArgumentParser(description="Summarize reviewed Defects4J runs or compare the common single-line cohort.")
    parser.add_argument("runs", type=Path, nargs="*", help="One or more reviewed outcomes.csv files")
    parser.add_argument("--single-line", type=Path, nargs="?", const=SINGLE_LINE, help="Table 3 ID directory")
    parser.add_argument("--gemini", type=Path, help="Cross-check Gemini against a full correct-patch CSV")
    parser.add_argument("--gpt", type=Path, help="Cross-check GPT-3.5 against a full correct-patch CSV")
    args = parser.parse_args()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    if args.single_line and not args.runs:
        return single_line(writer, args.single_line, args.gemini, args.gpt)
    if not args.runs or args.single_line or args.gemini or args.gpt:
        parser.error("Supply outcomes files or use --single-line [directory] [--gemini CSV] [--gpt CSV].")

    writer.writerow(["run", "project", "round", "evaluated", "plausible", "correct", "unreviewed",
                     "plausible_rate", "correct_recall"])
    cohort = None
    for path in args.runs:
        bugs = read_outcomes(path)
        if cohort is not None and cohort != set(bugs):
            raise ValueError(f"{path}: runs must cover the same defects")
        cohort = set(bugs)
        for project, ids in groups(cohort):
            for number in range(1, 4):
                writer.writerow([path, project, number, *summarize(bugs, ids, number)])


if __name__ == "__main__":
    main()
