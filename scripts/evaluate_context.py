import argparse
import csv
import json
import re
import statistics
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import tiktoken
import yaml

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Gopher.core.artifact import BuggyArtifact, DualLayerContext

JAVA_KEYWORDS = set("""
abstract assert boolean break byte case catch char class const continue default do double
else enum extends final finally float for goto if implements import instanceof int interface
long native new package private protected public return short static strictfp super switch
synchronized this throw throws transient try void volatile while true false null Override String Object
""".split())


def as_text(value):
    if value is None:
        return ""
    return "\n".join(value) if isinstance(value, list) else str(value)


def ingredients(text):
    return set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", as_text(text))) - JAVA_KEYWORDS


def build_rows(manifest, config):
    if __package__:
        from .preprocess_D4J import get_buggy_diff
    else:
        from preprocess_D4J import get_buggy_diff
    from Gopher.analysis.CPG_joern import JoernBridge
    from Gopher.analysis.dual_layer_conetxt import ContextBuilder

    joern = JoernBridge(config)
    builder = ContextBuilder(joern)
    for row in manifest:
        artifact = BuggyArtifact.from_manifest(row)
        with tempfile.TemporaryDirectory() as tmp:
            graph = joern.generate_cpg(artifact, tmp)
            ctx, method = builder.build_context(graph, artifact, ["C", "M+CS", "K+CS", "D"])
        if "patch_line" in row and "buggy_line" in row:
            patch, buggy = row["patch_line"], row["buggy_line"]
        else:
            source = Path(artifact.file_path).resolve()
            root = next((p for p in source.parents if (p / ".defects4j.config").is_file()), None)
            if root is None:
                raise ValueError(f"{artifact.identifier}: supply changed lines or a Defects4J checkout")
            diff = get_buggy_diff(str(root), str(source)).splitlines()
            first = next((i for i, line in enumerate(diff) if line.startswith("@@ ")), None)
            if first is None:
                raise ValueError(f"{artifact.identifier}: no changed lines")
            body = diff[first:]
            patch = [line[1:] for line in body if line.startswith("-")]
            buggy = [line[1:] for line in body if line.startswith("+")]
        yield dict(bug_id=artifact.identifier, buggy_line=buggy, patch_line=patch,
                   class_context=ctx.class_context, method_context=method["code"],
                   cs_context=ctx.cs_context, katana_context=ctx.katana_context,
                   gopher_context=ctx.code_for("D", method["code"]))


def evaluate(rows, tokenizer):
    scores = defaultdict(list)
    seen = set()
    for row in rows:
        bug = row["bug_id"]
        if bug in seen:
            raise ValueError(f"Duplicate ID {bug}")
        seen.add(bug)
        added = ingredients(row.get("patch_line")) - ingredients(row.get("buggy_line"))
        full = as_text(row.get("class_context"))
        if not added or not full.strip():
            continue
        if "cs_context" not in row:
            raise ValueError(f"{bug}: supply an unfiltered cs_context or use --manifest")
        method, katana, cs = (as_text(row[key]) for key in ("method_context", "katana_context", "cs_context"))
        if not all(text.strip() for text in (method, katana, cs, as_text(row["gopher_context"]))):
            raise ValueError(f"Missing context for {bug}")
        contexts = {
            "class_level": full, "method_level": method, "method_cs": DualLayerContext.combine(method, cs),
            "katana_cs": DualLayerContext.combine(katana, cs), "katana": katana, "gopher": as_text(row["gopher_context"]),
        }
        baseline = len(tokenizer.encode(full))
        for strategy, text in contexts.items():
            tokens = len(tokenizer.encode(text))
            metrics = (tokens, 1 - tokens / baseline, len(added & ingredients(text)) / len(added))
            for project in (re.split("[-_]", bug)[0], "Overall"):
                scores[project, strategy].append(metrics)

    if not scores:
        raise ValueError("No eligible bugs for context evaluation.")
    for (project, strategy), values in scores.items():
        tokens, ccr, ir = map(statistics.mean, zip(*values))
        yield [project, strategy, len(values), f"{tokens:.1f}", f"{ccr:.1%}", f"{ir:.1%}"]


def main():
    parser = argparse.ArgumentParser(description="Measure context quality without calling the repair model (RQ3, Table 7).")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help="JSON list of precomputed code contexts")
    source.add_argument("--manifest", type=Path, help="Defects4J manifest for Joern extraction")
    parser.add_argument("--config", default="configs/rq3.yaml")
    args = parser.parse_args()
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    encodings = config["experiment"]["comparisons"]["context_quality"]["tokenizer"]
    try:
        tokenizer = tiktoken.get_encoding(encodings["primary"])
    except Exception:
        tokenizer = tiktoken.get_encoding(encodings["fallback"])

    rows = json.loads((args.input or args.manifest).read_text(encoding="utf-8-sig"))
    if args.manifest:
        rows = build_rows(rows, args.config)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["project", "strategy", "eligible", "avg_token", "ccr_class", "ir"])
    writer.writerows(evaluate(rows, tokenizer))


if __name__ == "__main__":
    main()
