import argparse
import csv
import yaml
import json
import sys
from pathlib import Path
from typing import List, Dict, Any

from Gopher.workflow import GopherWorkflow
from Gopher.core.artifact import BuggyArtifact
from Gopher.core.experiment import resolve_experiment
from Gopher.LLM.client import LLMFactory
from Gopher.LLM.token_manager import TokenManager

def load_artifacts(manifest_path: str, project_filter: str = None, bug_id_filter: str = None,
                   strict: bool = False) -> List[BuggyArtifact]:

    path = Path(manifest_path)
    if not path.exists():
        raise SystemExit(f"Manifest file not found: {manifest_path}")

    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    artifacts = []
    for item in data:
        if project_filter and item.get("project_name") != project_filter:
            continue
        if bug_id_filter and str(item.get("bug_id")) != str(bug_id_filter):
            continue

        try:
            artifacts.append(BuggyArtifact.from_manifest(item))
        except (KeyError, ValueError):
            if strict:
                raise

    return artifacts

def main():
    parser = argparse.ArgumentParser(
        description="LLM-based Automated Program Repair Tool via Dual-Layer Context."
    )

    parser.add_argument(
        "--manifest",
        type=str,
        help="Input JSON. For imperfect_localization, use the coverage manifest from FL.py --checkout."
    )
    parser.add_argument(
        "--config",
        type=str,
        default="configs/settings.yaml",
        help="Path to the global configuration file."
    )
    parser.add_argument(
        "--output_dir",
        type=str,
        default="./data/outputs",
        help="Directory to store repair results and patches."
    )

    parser.add_argument("--project", type=str, default=None, help="Filter execution to a specific project")
    parser.add_argument("--bug_id", type=str, default=None, help="Filter execution to a specific bug ID")

    parser.add_argument(
        "--provider",
        type=str,
        help="Provider key in the selected configuration, e.g. google, openai or qwen_32b."
    )
    parser.add_argument(
        "--dataset",
        type=str,
        default="defects4j",
        choices=["defects4j", "quixbugs", "minecraft"],
        help="Dataset type to select correct test runner strategy."
    )

    parser.add_argument("--study", help="Experiment group from the RQ configuration")
    parser.add_argument("--variant", help="Strategy, model or parameter=value for this study")
    parser.add_argument("--format", dest="output_format", choices=["M/M", "M/S"],
                        help="RQ4 output: complete method (M/M) or edit list (M/S)")
    parser.add_argument("--run_id", type=int, help="Independent run number (default 1)")
    args = parser.parse_args()

    imperfect = args.study == "imperfect_localization"
    if not args.manifest and not imperfect:
        parser.error("--manifest is required for this study.")
    experiment = None
    output_dir = Path(args.output_dir)
    paired = args.study in ("rq2", "rq4")
    rq5_quixbugs = args.dataset == "quixbugs" and args.study in ("component_ablation", "parameter_sensitivity")
    dataset_run = paired or rq5_quixbugs
    if args.study:
        if paired and args.config == "configs/settings.yaml":
            args.config = f"configs/{args.study}.yaml"
        elif imperfect and args.config == "configs/settings.yaml":
            args.config = "configs/rq1.yaml"
        elif rq5_quixbugs and args.config == "configs/settings.yaml":
            args.config = "configs/rq5.yaml"
        with open(args.config, encoding="utf-8") as handle:
            config = yaml.safe_load(handle)
        try:
            experiment = resolve_experiment(config, args.study, args.variant,
                                            args.run_id if args.run_id is not None else 1,
                                            provider=args.provider, output_format=args.output_format,
                                            dataset=args.dataset)
        except (KeyError, ValueError) as e:
            parser.error(f"Invalid experiment selection: {e}")
    elif args.variant or args.run_id is not None or args.output_format:
        parser.error("--variant, --format and --run_id require --study.")

    if imperfect:
        settings = experiment["fault_localization"]
        args.manifest = args.manifest or settings["coverage_manifest"]
        settings["coverage_manifest"] = args.manifest

    if imperfect:
        from Gopher.execution.FL import load_coverage_manifest
        try:
            artifacts, locations = load_coverage_manifest(
                Path(args.manifest), settings["rank_cutoff"], args.project, args.bug_id
            )
        except (OSError, ValueError, KeyError) as e:
            parser.error(f"Invalid coverage manifest: {e}")
    else:
        artifacts = load_artifacts(args.manifest, args.project, args.bug_id, strict=bool(experiment))

    if not artifacts:
        sys.exit(1 if dataset_run or imperfect else 0)

    if experiment:
        output_dir = output_dir / args.study
        if dataset_run:
            languages = {a.language for a in artifacts}
            allowed = {"defects4j": {"java"}, "quixbugs": {"java", "python"}, "minecraft": {"c"}}
            if len(languages) != 1 or not languages <= allowed[args.dataset]:
                parser.error("Use one supported dataset and language per manifest.")
            experiment["language"] = languages.pop()
            output_dir = output_dir / args.dataset / experiment["language"] / experiment["model"]
        output_dir = output_dir / args.variant
        if args.study == "rq4":
            output_dir = output_dir / args.output_format.replace("/", "").lower()
        output_dir = output_dir / f"run-{experiment['run_id']}"
        if (output_dir / "outcomes.csv").exists():
            parser.error("This run already has outcomes. Choose another output directory or run ID.")

    try:
        workflow = GopherWorkflow(config_path=args.config, experiment=experiment,
                                  output_dir=output_dir if experiment else None)

        if args.provider and not experiment:
            workflow.llm_client = LLMFactory.create_client(args.provider, args.config)
            workflow.token_manager = TokenManager(workflow.llm_client.model_name)
            workflow.composer.token_manager = workflow.token_manager

    except Exception as e:
        raise SystemExit(f"Failed to initialize Gopher Workflow: {e}") from e

    success_key = "plausible" if dataset_run or imperfect else "fixed"
    results = {
        success_key: [],
        "failed": [],
        "errors": []
    }

    outcomes = []
    if experiment:
        if len({a.identifier for a in artifacts}) != len(artifacts):
            parser.error("Each evaluated bug must occur once per run.")
        results["experiment"] = experiment
        if paired:
            results["model_name"] = workflow.llm_client.model_name
            results["expected_bugs"] = len(artifacts)
            results["manual_review"] = []

    for artifact in artifacts:
        try:
            outcome = {"bug_id": artifact.identifier, "status": "error"}
            if imperfect:
                outcome.update(locations[artifact.identifier])
            if experiment:
                outcomes.append(outcome)
            is_fixed = workflow.run_repair(artifact, dataset_type=args.dataset,
                                           outcome=outcome if experiment else None)

            if experiment and outcome["status"] == "error":
                results["errors"].append(artifact.identifier)
            elif paired and outcome["status"] == "manual_review":
                results["manual_review"].append(artifact.identifier)
            elif is_fixed:
                results[success_key].append(artifact.identifier)
            else:
                results["failed"].append(artifact.identifier)

        except KeyboardInterrupt:
            break
        except Exception:
            if experiment:
                outcome["status"] = "error"
            results["errors"].append(artifact.identifier)

    if experiment:
        with (output_dir / "outcomes.csv").open("x", encoding="utf-8", newline="") as handle:
            fields = ["bug_id", "status", "round", "candidate", "patch"]
            if args.study != "rq4":
                fields.append("correct")
            if paired:
                fields.append("input_sha256")
            if imperfect:
                fields.extend(["file", "line0", "score", "rank"])
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(outcomes)
        if args.study == "rq4":
            results["review_candidates"] = len(workflow.review_rows)
            with (output_dir / "review.csv").open("x", encoding="utf-8", newline="") as handle:
                fields = ["bug_id", "patch", "status", "input_tokens", "input_token_source",
                          "output_tokens", "token_source", "reviewer_1", "reviewer_2"]
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerows(workflow.review_rows)

    summary_path = output_dir / "execution_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with open(summary_path, 'w') as f:
        json.dump(results, f, indent=4)

    if (dataset_run or imperfect) and (results["errors"] or len(outcomes) != len(artifacts)):
        sys.exit(1)

if __name__ == "__main__":
    main()
