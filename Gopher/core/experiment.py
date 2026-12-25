import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Optional


_deadline = ContextVar("repair_deadline", default=None)


class RepairTimeout(TimeoutError):
    pass


@contextmanager
def repair_budget(seconds: Optional[int]):
    deadline = time.monotonic() + seconds if seconds is not None else None
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining_timeout(timeout: Optional[float] = None) -> Optional[float]:
    deadline = _deadline.get()
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RepairTimeout("Per-bug time limit reached.")
    return min(timeout, remaining) if timeout is not None else remaining


def _comparison(config, study, variant, run_id, provider, output_format, dataset):
    experiment = config["experiment"]
    comparison = experiment["comparison"]
    if variant not in ("standalone", "gopher"):
        raise ValueError("Choose --variant standalone or gopher.")

    if study == "rq2":
        if dataset != "defects4j" or output_format not in (None, "M/S"):
            raise ValueError("RQ2 uses Defects4J and statement-level edits.")
        models = comparison["models"]
        generation = comparison
        rounds, output_format = generation["max_rounds"], "M/S"
        if rounds != 1 or generation["iterative_test_feedback"]:
            raise ValueError("RQ2 requires one round without test feedback.")
        temperature = None
    else:
        if output_format not in comparison["formats"]:
            raise ValueError("RQ4 requires --format M/M or --format M/S.")
        subjects = comparison["subjects"]
        models = subjects["standalone"]["models"]
        generation = comparison["generation"]
        rounds = generation["max_rounds"]
        temperature = None
        if variant == "gopher":
            provider = provider or subjects["gopher"]["model"]
            temperature = generation["gopher_default_temperature"]

    if provider not in models:
        raise ValueError("Select --provider from " + ", ".join(models))
    if rounds not in (1, 3):
        raise ValueError("Use one round or the three-round Gopher schedule.")
    total = generation["max_candidates_per_bug"]
    if type(total) is not int or not 1 <= total <= 10 * rounds or total % rounds:
        raise ValueError("Use an equal budget of 1 to 10 candidates per round.")

    contexts = ["D"] if rounds == 1 else ["M", "F", "D"]
    return {
        "study": study, "variant": variant, "run_id": run_id, "model": provider,
        "dataset": dataset, "output_format": output_format, "prompt_examples": 0,
        "context_by_round": contexts if variant == "gopher" else ["M"] * rounds,
        "feedback": False,
        "candidates_per_round": total // rounds, "temperature": temperature,
    }


def resolve_experiment(config: dict, study: str, variant: str, run_id: int, *,
                       provider=None, output_format=None, dataset="defects4j") -> Dict[str, Any]:
    if not variant or run_id < 1:
        raise ValueError("An experiment needs a variant and a positive run ID.")
    experiment = config.get("experiment", {})
    rq = experiment.get("id")
    if study in ("rq2", "rq4") and rq == study.upper():
        return _comparison(config, study, variant, run_id, provider, output_format, dataset)
    rq5_quixbugs = (rq == "RQ5" and dataset == "quixbugs"
                    and study in ("component_ablation", "parameter_sensitivity"))
    if provider or output_format or (dataset != "defects4j" and not rq5_quixbugs):
        raise ValueError("Unsupported provider, format or dataset for this study.")
    options = {}
    if study in ("direct_comparison", "imperfect_localization") and rq == "RQ1":
        if study == "imperfect_localization":
            comparison = experiment["comparisons"][study]
            localization = comparison["fault_localization"]
            if variant not in comparison["variants"]:
                raise ValueError("Imperfect localization requires gopher_gemini or gopher_gpt.")
            if localization["algorithm"] != "ochiai" or localization["granularity"] != "statement":
                raise ValueError("Expected statement-level Ochiai localization.")
            if type(localization["rank_cutoff"]) is not int or localization["rank_cutoff"] < 1:
                raise ValueError("rank_cutoff must be a positive integer.")
        options = dict(experiment["variants"][variant])
        options["prompt_examples"] = experiment["prompt"]["examples"]
        budget = experiment["candidate_budget"]
    elif study == "context" and rq == "RQ3":
        repair = experiment["comparisons"]["repair"]
        parts = tuple(experiment["context_strategies"][variant])
        mode = {
            ("full_buggy_class",): "C",
            ("buggy_method",): "M",
            ("buggy_method", "cs"): "M+CS",
            ("katana_backward_slice",): "K",
            ("katana_backward_slice", "cs"): "K+CS",
            ("buggy_method", "fds", "pcsc"): "D",
        }[parts]
        options = dict(model=experiment["model"], prompt_examples=repair["prompt_examples"],
                       context_by_round=repair["gopher_context_by_round"] if variant == "gopher" else [mode] * 3)
        budget = repair
    elif rq == "RQ5" and study in experiment["studies"]:
        studies = experiment["studies"]
        settings = studies[study]
        if study == "stability":
            if variant not in settings["strategies"] or not 1 <= run_id <= settings["runs"]:
                raise ValueError("Select a configured stability strategy and run number.")
            settings = studies["fixed_vs_progressive_context"]

        budget = settings.get("candidate_budget", experiment["default_workflow"]["candidate_budget"])
        if study == "component_ablation":
            options = {**settings["baseline"], **settings["variants"][variant]}
        elif study == "parameter_sensitivity":
            parameter, value = variant.split("=", 1)
            levels = settings["levels"][parameter]
            value = type(levels[0])(value)
            if value not in levels:
                raise ValueError(f"Expected one of {levels} for {parameter}.")
            if parameter == "max_candidates_per_bug" and settings["allocation_per_round_for_reduced_budgets"] != "equal":
                raise ValueError("Only an equal per-round allocation is supported.")
            options = {**settings["baseline"], parameter: value}
        elif study == "iteration_rounds":
            if variant not in settings["models"]:
                raise ValueError("Select a configured iteration model.")
            options = {**settings, "model": variant}
        else:
            options = dict(model=settings["model"], prompt_examples=settings["prompt_examples"],
                           **settings["strategies"][variant])
    else:
        raise ValueError("The selected study does not match the RQ configuration.")

    strategy = config["strategy"]
    rounds = min(strategy["max_iterations"], budget.get("max_rounds", 3), 3)
    per_round = min(strategy["sample_size"], budget.get("max_candidates_per_round", 10), 10)
    total = options.get("max_candidates_per_bug", budget["max_candidates_per_bug"])
    if rounds != 3 or len(options["context_by_round"]) != rounds or not 0 < total <= rounds * per_round:
        raise ValueError("Inconsistent round count or candidate budget.")
    if total % rounds:
        raise ValueError("Expected an evenly divisible candidate budget.")

    resolved = {
        "study": study, "variant": variant, "run_id": run_id,
        "model": options["model"], "context_by_round": options["context_by_round"],
        "prompt_examples": options["prompt_examples"], "temperature": options.get("temperature"),
        "feedback": options.get("feedback", {}).get("sources") != [],
        "candidates_per_round": total // rounds,
        "time_limit_seconds_per_bug": options.get("time_limit_seconds_per_bug"),
    }
    if study == "imperfect_localization":
        resolved["fault_localization"] = dict(localization)
    if rq5_quixbugs:
        resolved["dataset"] = dataset
        resolved["quixbugs_context_fallback"] = experiment["quixbugs_context_fallback"]
    return resolved
