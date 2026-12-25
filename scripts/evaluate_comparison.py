import argparse
import csv
import json
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import Path

import yaml


RQ4_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "rq4.yaml"


def ratio(value, total):
    return value / total if total else None


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def rq2(outcomes):
    plausible = [row for row in outcomes if row["status"] == "plausible"]
    for row in plausible:
        if row["correct"] not in ("0", "1"):
            raise ValueError(f"Review {row['patch']} and fill in correct (0 or 1).")
    correct = {row["bug_id"] for row in plausible if row["correct"] == "1"}
    return correct, dict(plausible=len(plausible), correct=len(correct),
                         precision=ratio(len(correct), len(plausible)),
                         recall=ratio(len(correct), len(outcomes)))


def nonnegative(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"Invalid token count or price: {value}") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"Expected a finite nonnegative token count or price: {value}")
    return amount


def generation_cost(input_counts, output_counts, prices, shared_input_tokens):
    count = len(output_counts)
    if shared_input_tokens is not None:
        input_sum = nonnegative(shared_input_tokens) * count
    else:
        input_sum = sum(input_counts) if len(input_counts) == count else None
    input_avg = ratio(input_sum, count) if input_sum is not None else None
    basis = "shared_mean" if shared_input_tokens is not None else "review.csv"
    input_charge = output_charge = total = None
    scale = count * 1000000
    if count and prices.get("input") is not None and input_sum is not None:
        input_charge = input_sum * nonnegative(prices["input"])
    if count and prices.get("output") is not None:
        output_charge = sum(output_counts) * nonnegative(prices["output"])
    if input_charge is not None and output_charge is not None:
        total = (input_charge + output_charge) / scale
    return {
        "average_input_tokens": float(input_avg) if input_avg is not None else None,
        "input_basis": basis if input_avg is not None else None,
        "estimated_usd_per_million": prices or None,
        "mean_input_cost_usd": float(input_charge / scale) if input_charge is not None else None,
        "mean_output_cost_usd": float(output_charge / scale) if output_charge is not None else None,
        "mean_total_cost_usd": float(total) if total is not None else None,
        "table9_cost_usd": str(total.quantize(Decimal("0.00001"), rounding=ROUND_DOWN)) if total is not None else None,
    }


def rq4(path, summary, inputs, prices, shared_input_tokens):
    candidates = rows(path / "review.csv")
    if len({row["patch"] for row in candidates}) != len(candidates) or len(candidates) != summary["review_candidates"]:
        raise ValueError(f"{path}: missing or duplicate candidate records.")
    manual = summary["experiment"]["dataset"] == "minecraft"
    correct, tokens, input_counts, gray = set(), [], [], 0
    for row in candidates:
        label = row["reviewer_1"].strip().lower()
        if row["bug_id"] not in inputs:
            raise ValueError(f"Unexpected bug: {row['bug_id']}")
        if manual and label != row["reviewer_2"].strip().lower():
            raise ValueError(f"Resolve the two reviews of {row['patch']} first.")
        if not manual and row["status"] != "PLAUSIBLE":
            if label == "correct":
                raise ValueError(f"A correct patch must pass the tests: {row['patch']}")
            if not label:
                continue
        if label == "correct":
            correct.add(row["bug_id"])
            tokens.append(nonnegative(row["output_tokens"]))
            if row.get("input_tokens"):
                input_counts.append(nonnegative(row["input_tokens"]))
        elif label == "gray":
            gray += 1
        elif label != "incorrect":
            raise ValueError(f"Review {row['patch']} as correct, gray or incorrect.")
    avg = ratio(sum(tokens), len(tokens))
    return correct, dict(correct=len(correct), correct_patches=len(tokens), gray_patches=gray,
                         average_correct_patch_tokens=float(avg) if avg is not None else None,
                         new_bug_introduction_rate=ratio(gray, gray + len(tokens)),
                         **generation_cost(input_counts, tokens, prices, shared_input_tokens))


def compare(first, second, price=None, *, input_price=None, shared_input_tokens=None, config=RQ4_CONFIG):
    runs = []
    prices = None
    for path in (first, second):
        summary = json.loads((path / "execution_summary.json").read_text(encoding="utf-8"))
        exp = summary["experiment"].copy()
        study = exp["study"]
        outcomes = rows(path / "outcomes.csv")
        inputs = {row["bug_id"]: row["input_sha256"] for row in outcomes}
        if (summary["errors"] or len(outcomes) != summary["expected_bugs"]
                or not inputs or len(inputs) != len(outcomes) or not all(inputs.values())
                or any(row["status"] not in ("plausible", "failed", "manual_review") for row in outcomes)):
            raise ValueError(f"{path}: incomplete run or duplicate bug IDs.")
        if study == "rq2":
            label = exp.pop("variant")
            exp.pop("context_by_round")
            correct, metrics = rq2(outcomes)
        elif study == "rq4":
            label = exp.pop("output_format")
            if prices is None:
                with Path(config).open(encoding="utf-8") as handle:
                    metrics_config = yaml.safe_load(handle)["experiment"]["comparison"]["metrics"]
                rates = metrics_config["generation_cost"]["estimated_usd_per_million"]
                prices = dict(rates.get(exp["variant"], {}).get(exp["model"], {}))
                if price is not None:
                    prices["output"] = price
                if input_price is not None:
                    prices["input"] = input_price
            correct, metrics = rq4(path, summary, inputs, prices, shared_input_tokens)
        else:
            raise ValueError("Expected RQ2 or RQ4 run directories.")
        runs.append((label, correct, metrics, (exp, summary["model_name"], inputs)))

    (a, ids_a, base, settings_a), (b, ids_b, treatment, settings_b) = runs
    expected = ("standalone", "gopher") if study == "rq2" else ("M/M", "M/S")
    if (a, b) != expected or settings_a != settings_b:
        raise ValueError(f"Expected matched {expected} runs with the same model, settings and inputs.")
    fields = ("correct", "plausible") if study == "rq2" else ("correct",)
    return {"study": study, "bugs": len(inputs), a: base, b: treatment,
            "relative_improvement": {key: ratio(treatment[key] - base[key], base[key]) for key in fields},
            "correct_in_both": sorted(ids_a & ids_b), f"only_{a}": sorted(ids_a - ids_b),
            f"only_{b}": sorted(ids_b - ids_a)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare two reviewed RQ2 or RQ4 runs. Ratios are fractions, undefined values are null.")
    parser.add_argument("first", type=Path, help="RQ2 standalone or RQ4 M/M run directory")
    parser.add_argument("second", type=Path, help="RQ2 Gopher or RQ4 M/S run directory")
    parser.add_argument("--config", type=Path, default=RQ4_CONFIG, help="RQ4 pricing configuration")
    parser.add_argument("--price-per-million", "--output-price-per-million", type=float,
                        help="Override USD per million output tokens for RQ4")
    parser.add_argument("--input-price-per-million", type=float, help="Override USD per million input tokens for RQ4")
    parser.add_argument("--shared-input-tokens", type=float, help="Use a shared mean input token count for M/M and M/S")
    args = parser.parse_args()
    try:
        result = compare(args.first, args.second, args.price_per_million, input_price=args.input_price_per_million,
                         shared_input_tokens=args.shared_input_tokens, config=args.config)
        print(json.dumps(result, indent=2))
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
