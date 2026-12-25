import numpy as np
import pandas as pd
import math
import argparse
import json
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

def ochiai(coverage, outcomes, stmt_names=None):

    cov = np.asarray(coverage, dtype=int)
    outcomes = np.asarray(outcomes, dtype=int)
    num_tests, num_stmts = cov.shape

    if outcomes.shape[0] != num_tests:
        raise ValueError("Length of outcomes must match number of tests")

    if stmt_names is None:
        stmt_names = [f"stmt_{i}" for i in range(num_stmts)]
    if len(stmt_names) != num_stmts:
        raise ValueError("Length of stmt_names must match number of statements")

    F = int(np.sum(outcomes == 1))
    ef = np.dot(outcomes == 1, cov)
    ep = np.dot(outcomes == 0, cov)

    return _rank(stmt_names, ef, ep, F)


def _rank(stmt_names, ef, ep, F):
    num_stmts = len(stmt_names)
    scores = np.zeros(num_stmts, dtype=float)
    for i in range(num_stmts):
        denom = F * (ef[i] + ep[i])
        if F == 0 or denom == 0:
            scores[i] = 0.0
        else:
            scores[i] = ef[i] / math.sqrt(denom)

    df = pd.DataFrame({
        "stmt": stmt_names,
        "ef": ef,
        "ep": ep,
        "F": [F] * num_stmts,
        "score": scores
    })
    df = df.sort_values(by=["score", "ef", "ep"],
                        ascending=[False, False, True]).reset_index(drop=True)
    df["rank"] = df["score"].rank(method="dense", ascending=False).astype(int)
    return df


def ochiai_from_sets(test_exec_sets, failing_tests, stmt_universe=None):

    n = len(test_exec_sets)
    failures_bool = [False] * n
    if isinstance(failing_tests, (set, list, tuple)) and all(isinstance(x, int) for x in failing_tests):
        for i in failing_tests:
            failures_bool[i] = True
    else:
        failures_bool = [bool(x) for x in failing_tests]

    if stmt_universe is None:
        stmt_universe = sorted({s for executed in test_exec_sets for s in executed})
    stmt_universe = list(stmt_universe)
    idx = {s: i for i, s in enumerate(stmt_universe)}

    cov = np.zeros((n, len(stmt_universe)), dtype=int)
    for t, executed in enumerate(test_exec_sets):
        for s in executed:
            cov[t, idx[s]] = 1
    return ochiai(cov, failures_bool, stmt_names=stmt_universe)

def _csv_spectra(coverage, outcomes, names):
    matrix = pd.read_csv(coverage, header=None).to_numpy()
    results = pd.read_csv(outcomes, header=None).to_numpy().ravel()
    if not np.isin(matrix, [0, 1]).all() or not np.isin(results, [0, 1]).all():
        raise ValueError("Expected binary coverage and outcomes (1 = failing test).")
    labels = Path(names).read_text(encoding="utf-8-sig").splitlines() if names else None
    return ochiai(matrix, results, labels)


def _checkout_info(checkout):
    props = dict(line.split("=", 1) for line in (checkout / ".defects4j.config").read_text().splitlines()
                 if line.startswith(("pid=", "vid=")))
    project = props["pid"]
    version = props["vid"]
    if project not in {"Chart", "Closure", "Lang", "Math", "Mockito", "Time"} or not re.fullmatch(r"\d+b", version):
        raise ValueError(f"Expected a buggy Defects4J V1.2 checkout: {checkout}")
    if project == "Closure" and int(version[:-1]) > 133:
        raise ValueError("RQ1 imperfect localization uses the original Closure bugs.")
    return project, version[:-1]


def _collect(checkout):
    def run(*args):
        return subprocess.run(["defects4j", *args], cwd=checkout, check=True, stdout=subprocess.PIPE,
                              encoding="utf-8", errors="replace").stdout.strip()

    source = (checkout / run("export", "-p", "dir.src.classes")).resolve()
    prefix = source.relative_to(checkout)
    classes = sorted(".".join(p.relative_to(source).with_suffix("").parts) for p in source.rglob("*.java")
                     if p.name not in {"package-info.java", "module-info.java"})
    if not classes:
        raise ValueError(f"Missing production classes in {source}")
    run("test")
    tests = set()
    for line in (checkout / "all_tests").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([^\[(]+)(?:\[.*\])?\(([^()]+)\)", line.strip())
        if not match:
            raise ValueError(f"Cannot map Defects4J test: {line}")
        tests.add(f"{match[2]}::{match[1]}")
    failed, passed = Counter(), Counter()
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        instrument = Path(tmp) / "classes.txt"
        instrument.write_text("\n".join(classes) + "\n", encoding="utf-8")
        for test in sorted(tests):
            run("coverage", "-i", str(instrument), "-t", test)
            failing = (checkout / "failing_tests").read_bytes().strip() != b""
            failures += int(failing)
            report = ET.parse(checkout / "coverage.xml")
            covered = {
                f"{(prefix / cls.attrib['filename']).as_posix()}:{line.attrib['number']}"
                for cls in report.iter("class") for line in cls.findall("./lines/line")
                if int(line.attrib["hits"]) > 0
            }
            (failed if failing else passed).update(covered)
    if not failed:
        raise ValueError(f"No covered statements from failing tests in {checkout}")
    names = sorted(failed, key=lambda s: (s.rsplit(":", 1)[0], int(s.rsplit(":", 1)[1])))
    return _rank(names, [failed[s] for s in names], [passed[s] for s in names], failures)


def prepare_coverage(checkouts, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for checkout in checkouts:
        checkout = checkout.resolve()
        project, bug = _checkout_info(checkout)
        ranking = output.parent / f"{project}_{bug}_ochiai.csv"
        _collect(checkout).to_csv(ranking, index=False)
        rows.append(dict(project_name=project, bug_id=bug, checkout=str(checkout), ranking=ranking.name))
    output.write_text(json.dumps(rows, indent=2), encoding="utf-8")


def localize(item, directory, cutoff):
    checkout = (directory / item["checkout"]).resolve()
    project, bug = _checkout_info(checkout)
    if (project, bug) != (item["project_name"], str(item["bug_id"])):
        raise ValueError(f"Checkout does not match {item['project_name']}-{item['bug_id']}")
    if "ranking" in item:
        counts = pd.read_csv(directory / item["ranking"])
        if (counts.empty or counts["F"].nunique() != 1 or counts["F"].iloc[0] < 1
                or not counts["ef"].between(0, counts["F"]).all() or not counts["ep"].ge(0).all()):
            raise ValueError(f"Missing or inconsistent Ochiai counts for {project}-{bug}")
        ranked = _rank(counts["stmt"], counts["ef"], counts["ep"], int(counts["F"].iloc[0]))
    else:
        ranked = _csv_spectra(directory / item["coverage"], directory / item["outcomes"],
                              directory / item["statements"])
    for row in ranked.head(cutoff).itertuples(index=False):
        if row.score <= 0:
            break
        relative, _, number = str(row.stmt).rpartition(":")
        path = (checkout / relative).resolve()
        if checkout not in path.parents or path.suffix != ".java" or not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        if not number.isdecimal() or not 1 <= int(number) <= len(source.splitlines()):
            continue
        line = int(number) - 1
        artifact = dict(project_name=project, bug_id=bug, language="java", file_path=str(path),
                        source_code=source, buggy_line_no=line)
        return artifact, dict(file=relative, line0=line, score=row.score, rank=row.rank)
    raise ValueError(f"{project}-{bug}: no usable positive-scoring Java statement within the top {cutoff}")


def load_coverage_manifest(path, cutoff, project_filter=None, bug_filter=None):
    from Gopher.core.artifact import BuggyArtifact

    artifacts, locations = [], {}
    for item in json.loads(path.read_text(encoding="utf-8-sig")):
        if project_filter and item["project_name"] != project_filter:
            continue
        if bug_filter and str(item["bug_id"]) != str(bug_filter):
            continue
        selected, location = localize(item, path.parent, cutoff)
        artifact = BuggyArtifact.from_manifest(selected)
        artifacts.append(artifact)
        locations[artifact.identifier] = location
    return artifacts, locations


def main_FL():
    parser = argparse.ArgumentParser(description="Rank Defects4J statements by Ochiai suspiciousness.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--csv", nargs=2, metavar=("COV", "OUT"),
                      help="Headerless binary test-by-statement matrix and outcomes (1 = failed).")
    mode.add_argument("--checkout", nargs="+", type=Path,
                      help="Collect per-test coverage for buggy Defects4J V1.2 checkouts and write a JSON manifest.")
    parser.add_argument("--names", type=Path, help="One checkout-relative path.java:line per column, 1-based.")
    parser.add_argument("--out", type=Path, help="Ranking CSV with --csv, or coverage manifest JSON with --checkout.")
    args = parser.parse_args()
    if args.checkout:
        output = args.out or Path("data/inputs/rq1_ochiai.json")
        prepare_coverage(args.checkout, output)
    else:
        output = args.out or Path("ochiai_results.csv")
        _csv_spectra(*args.csv, args.names).to_csv(output, index=False)


if __name__ == "__main__":
    main_FL()


