import hashlib
import re
import json
import yaml
from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from typing import Optional, List, Dict, Any

from Gopher.core.artifact import BuggyArtifact, RepairSession
from Gopher.core.experiment import RepairTimeout, remaining_timeout, repair_budget
from Gopher.core.patch import CandidatePatch, PatchStatus, TestResult


from Gopher.analysis.CPG_joern import JoernBridge
from Gopher.analysis.dual_layer_conetxt import ContextBuilder
from Gopher.LLM.client import LLMFactory
from Gopher.LLM.token_manager import TokenManager
from Gopher.prompting.composer import PromptComposer
from Gopher.execution.file_manager import FileManager
from Gopher.execution.container import DockerContainerManager
from Gopher.execution.test_runner import TestRunner

SYSTEM_MESSAGE = "You are an expert automated program repair agent."


class GopherWorkflow:

    def __init__(self, config_path: str = "configs/settings.yaml", experiment: Optional[dict] = None,
                 output_dir: Optional[Path] = None):

        self.config = self._load_config(config_path)
        self.workspace_root = Path(self.config.get("project", {}).get("workspace_root", "./data/workspace"))

        self.joern = JoernBridge(config_path)
        self.context_builder = ContextBuilder(self.joern)

        self.experiment = experiment or {}
        self.llm_client = LLMFactory.create_client(self.experiment.get("model", "openai"), config_path)
        self.output_format = self.experiment.get("output_format", "")
        self.review_rows = []
        if self.output_format or self.experiment.get("temperature") is not None:
            self.llm_client.temperature = self.experiment["temperature"]
            if self.output_format and hasattr(self.llm_client, "options") and self.llm_client.temperature is not None:
                self.llm_client.options["temperature"] = self.llm_client.temperature
        self.token_manager = None if self.output_format else TokenManager(self.llm_client.model_name)

        self.composer = PromptComposer("configs/prompt_templates.yaml", self.token_manager)

        self.file_manager = FileManager(str(output_dir or self.workspace_root))
        self.container_cfg = self.config.get("datasets", {})

        strategy = self.config.get("strategy", {})
        self.max_rounds = min(strategy.get("max_iterations", 3), 3)
        self.candidates_per_round = self.experiment.get("candidates_per_round", min(strategy.get("sample_size", 10), 10))
        self.context_by_round = self.experiment.get("context_by_round", ["M", "F", "D"])
        if self.output_format:
            self.max_rounds = len(self.context_by_round)

    def _load_config(self, path: str) -> Dict[str, Any]:
        with open(path, 'r') as f:
            return yaml.safe_load(f)

    def run_repair(self, artifact: BuggyArtifact, dataset_type: str = "defects4j",
                   outcome: Optional[dict] = None):

        limit = self.experiment.get("time_limit_seconds_per_bug")
        try:
            with repair_budget(limit):
                return self._run_repair(artifact, dataset_type, outcome)
        except RepairTimeout:
            if outcome is not None:
                outcome.update(status="timeout")
            return False

    def _run_repair(self, artifact: BuggyArtifact, dataset_type: str, outcome: Optional[dict]):
        remaining_timeout()

        manual = self.experiment.get("study") == "rq4" and dataset_type == "minecraft"
        quixbugs = dataset_type == "quixbugs" and (bool(self.output_format) or "quixbugs_context_fallback" in self.experiment)
        snapshot = bool(self.output_format) or quixbugs or self.experiment.get("study") == "imperfect_localization"
        if snapshot:
            original_bytes = Path(artifact.file_path).read_bytes()
        elif not self.file_manager.backup_file(artifact.file_path):
            return False
        original_source = self.file_manager.read_file(artifact.file_path)

        cpg_dir = self.workspace_root / "cpgs" / artifact.identifier
        try:
            cpg_path = self.joern.generate_cpg(artifact, str(cpg_dir))

            modes = self.context_by_round
            fallback = (quixbugs and self.experiment.get("quixbugs_context_fallback")
                        == "buggy_method_when_class_context_is_unavailable")
            context, method = self.context_builder.build_context(cpg_path, artifact, modes, method_fallback=fallback)
            if fallback and context.is_empty():
                modes = ["M"] * self.max_rounds
            prompt_artifact = replace(
                artifact,
                method_name=method["name"],
                source_code=method["code"],
                buggy_line_no=artifact.buggy_line_no - method["startLine"],
            )
            source_lines = original_source.splitlines(keepends=True)
            method_start = sum(map(len, source_lines[:method["startLine"] - 1]))
            method_end = method_start + sum(map(len, source_lines[method["startLine"] - 1:method["endLine"]]))
            buggy_code = prompt_artifact.source_code
            edit_offset = original_source.find(buggy_code, method_start, method_end)
            if edit_offset < 0:
                raise ValueError("The method returned by Joern does not match the original source at that location.")

        except Exception:
            remaining_timeout()
            return False
        session = RepairSession(
            artifact=prompt_artifact,
            context=context,
            workspace_dir=str(self.workspace_root),
            context_by_round=modes,
            prompt_examples=self.experiment.get("prompt_examples", 0),
            feedback=self.experiment.get("feedback", True),
            preserve_context=bool(self.experiment),
            uniform_prompt=self.experiment.get("study") == "context",
            output_format=self.output_format,
        )

        if self.output_format and outcome is not None:
            inputs = [artifact.language, buggy_code, prompt_artifact.buggy_line_no]
            if self.experiment["study"] == "rq4":
                inputs.extend(context.code_parts(mode, buggy_code) for mode in self.context_by_round)
            outcome["input_sha256"] = hashlib.sha256(json.dumps(inputs).encode("utf-8")).hexdigest()

        last_test_result: Optional[TestResult] = None
        source_path = Path(artifact.file_path).resolve()
        project_root = source_path.parent.parent.parent
        mount = "/workspace"
        image_name = "defects4j-env" if dataset_type == "defects4j" else "python:3.9"
        if dataset_type == "defects4j":
            checkout = next((p for p in source_path.parents if (p / ".defects4j.config").is_file()), None)
            if checkout is not None:
                project_root = checkout
                mount = f"/workspace/{artifact.project_name}_{artifact.bug_id}"
            elif self.output_format:
                raise ValueError("A Defects4J comparison requires a checkout with .defects4j.config.")
        elif quixbugs:
            project_root = source_path.parent.parent
            if source_path.parent.name != f"{artifact.language}_programs":
                raise ValueError("Use the buggy source under java_programs/ or python_programs/.")
            image_name = self.container_cfg["quixbugs"]["images"][artifact.language]
        volumes = {str(project_root): {'bind': mount, 'mode': 'rw'}}

        remaining_timeout()
        container_mgr = None if manual else DockerContainerManager(image_name)
        environment = nullcontext() if manual else container_mgr.provision_container(volumes=volumes)
        with environment as container:
            test_runner = None if manual else TestRunner(self.config, container_mgr)
            saved = 0

            for round_num in range(1, self.max_rounds + 1):
                remaining_timeout()
                prompt = self.composer.construct_prompt(session, round_num, last_test_result)
                for candidate_number in range(1, self.candidates_per_round + 1):
                    remaining_timeout()
                    try:
                        raw_response = self.llm_client.generate_completion(
                            system_message=SYSTEM_MESSAGE,
                            user_prompt=prompt
                        )
                    except Exception:
                        remaining_timeout()
                        if self.experiment:
                            raise
                        continue

                    remaining_timeout()
                    try:
                        if self.output_format == "M/M":
                            repaired_code = self._extract_method(raw_response, buggy_code)
                        else:
                            edit_block = self._extract_code_block(raw_response)
                            if not edit_block:
                                raise ValueError("LLM did not return valid JSON edits.")
                            repaired_code = self._apply_edits(buggy_code, json.loads(edit_block))
                        candidate_source = (
                            original_source[:edit_offset] + repaired_code + original_source[edit_offset + len(buggy_code):]
                        )
                    except ValueError as e:
                        last_test_result = TestResult(passed=False, error_message=str(e))
                        continue

                    patch = CandidatePatch(
                        bug_id=artifact.identifier if self.experiment else artifact.bug_id,
                        raw_output=raw_response,
                        cleaned_code=candidate_source,
                        llm_model=self.llm_client.model_name,
                        round_number=round_num
                    )

                    patch.diff = self.file_manager.compute_diff(
                        original_source, patch.cleaned_code, artifact.file_path
                    )
                    if manual:
                        self._record_patch(patch, candidate_number, prompt)
                        saved += 1
                        continue

                    try:
                        try:
                            self.file_manager.write_patch(artifact.file_path, patch.cleaned_code, create_backup=False)
                        except Exception as e:
                            if self.experiment:
                                raise
                            patch.status = PatchStatus.COMPILATION_FAILED
                            last_test_result = TestResult(passed=False, error_message=f"File write error: {e}")
                            self._record_patch(patch, candidate_number, prompt)
                            continue

                        if quixbugs:
                            result = test_runner.run_quixbugs_case(artifact, container)
                        else:
                            result = test_runner.run_tests(artifact, container)
                        remaining_timeout()
                        if self.experiment and result.failed_test_name in ("Infrastructure", "ExecutionError"):
                            raise RuntimeError(result.error_message)
                        patch.test_result = result
                        last_test_result = result
                        if result.passed:
                            patch.status = PatchStatus.PLAUSIBLE
                            filename = self._record_patch(patch, candidate_number, prompt)
                            if outcome is not None:
                                outcome.update(status="plausible", round=round_num, candidate=candidate_number,
                                               patch=f"outputs/{filename}")
                            return True

                        patch.status = PatchStatus.TIMEOUT if result.failed_test_name == "Timeout" else PatchStatus.TEST_FAILED
                        self._record_patch(patch, candidate_number, prompt)
                    finally:
                        if snapshot:
                            source_path.write_bytes(original_bytes)
                        elif not self.file_manager.restore_file(artifact.file_path):
                            raise OSError(f"Could not restore source file: {artifact.file_path}")

        if manual:
            if outcome is not None:
                outcome["status"] = "manual_review" if saved else "failed"
            return False

        if not snapshot:
            self.file_manager.restore_file(artifact.file_path)
        if outcome is not None and last_test_result is not None:
            outcome["status"] = "failed"
        return False

    @staticmethod
    def _extract_method(text: str, original: str) -> str:
        code = (text or "").strip("\r\n")
        fenced = re.fullmatch(r"\s*```[\w+#-]*[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*", code, re.DOTALL)
        if fenced:
            code = fenced.group(1)
        if not code.strip() or "```" in code or code.lstrip().startswith(("{", "[", "<JSON>", "diff --git")):
            raise ValueError("Expected one complete repaired method.")
        return code.rstrip("\r\n") + original[len(original.rstrip("\r\n")):]

    def _extract_code_block(self, text: str) -> Optional[str]:
        if not text:
            return None

        tagged = re.search(r"<JSON>(.*?)</JSON>", text, re.IGNORECASE | re.DOTALL)
        if tagged:
            text = tagged.group(1)

        fenced = re.search(
            r"^[ \t]*```(?:json)?[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$",
            text,
            re.IGNORECASE | re.DOTALL | re.MULTILINE,
        )
        if fenced:
            text = fenced.group(1)

        payload = text.strip()
        try:
            edits = json.loads(payload)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(edits, (dict, list)) and edits else None

    @staticmethod
    def _line_number(value: Any, maximum: int) -> int:
        if isinstance(value, str) and value.strip().isdecimal():
            value = int(value)
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError(f"Edit location must be an integer between 0 and {maximum}.")
        return value

    def _apply_edits(self, source: str, edits: Any) -> str:
        lines = source.splitlines()
        insertions: Dict[int, List[str]] = {}
        replacements: Dict[int, List[str]] = {}

        for edit in [edits] if isinstance(edits, dict) else edits:
            if not isinstance(edit, dict):
                raise ValueError("Each edit must be a JSON object.")

            action = edit.get("action")
            location = edit.get("location")
            if action not in ("add", "replace", "delete", "swap"):
                raise ValueError(f"Unsupported edit action: {action!r}.")

            if action == "swap":
                if not isinstance(location, list) or len(location) != 2:
                    raise ValueError("Swap requires an array of two line numbers.")
                first, second = (self._line_number(value, len(lines) - 1) for value in location)
                if first == second or first in replacements or second in replacements:
                    raise ValueError("Swap locations must differ and must not overlap other replacements.")
                replacements[first] = [lines[second]]
                replacements[second] = [lines[first]]
                continue

            last_location = len(lines) if action == "add" else len(lines) - 1
            position = self._line_number(location, last_location)
            patch_text = edit.get("patch")
            if action in ("add", "replace") and (not isinstance(patch_text, str) or not patch_text.strip()):
                raise ValueError(f"{action} requires nonempty patch text.")

            if action == "add":
                insertions.setdefault(position, []).extend(patch_text.splitlines())
            else:
                if position in replacements:
                    raise ValueError(f"Multiple edits replace or delete line {position}.")
                replacements[position] = patch_text.splitlines() if action == "replace" else []

        patched_lines = []
        for position, line in enumerate(lines):
            patched_lines.extend(insertions.get(position, []))
            patched_lines.extend(replacements.get(position, [line]))
        patched_lines.extend(insertions.get(len(lines), []))

        result = "\n".join(patched_lines)
        if patched_lines and source.endswith("\n"):
            result += "\n"
        return result

    def _token_count(self, field, *parts):
        count = getattr(self.llm_client, field, None)
        if count is not None:
            return count, "provider"
        if self.token_manager is None:
            self.token_manager = TokenManager(self.llm_client.model_name)
        return sum(self.token_manager.count_tokens(part) for part in parts), self.token_manager.encoder.name

    def _record_patch(self, patch: CandidatePatch, candidate_number: int, prompt: str) -> str:
        data = asdict(patch)
        data["status"] = patch.status.value
        data["candidate_number"] = candidate_number
        identifier = f"{patch.bug_id}_round{patch.round_number}" if self.experiment else patch.get_identifier()
        filename = f"{identifier}_candidate{candidate_number}.json"
        if self.experiment.get("study") == "rq4":
            input_tokens, input_source = self._token_count("input_tokens", SYSTEM_MESSAGE, prompt)
            output_tokens, source = self._token_count("output_tokens", patch.raw_output)
            usage = {"input_tokens": input_tokens, "input_token_source": input_source,
                     "output_tokens": output_tokens, "token_source": source}
            data.update(output_format=self.output_format, **usage)
            self.review_rows.append({
                "bug_id": patch.bug_id, "patch": f"outputs/{filename}", "status": patch.status.value, **usage,
            })
        self.file_manager.save_result(filename, data)
        if self.experiment and not (self.file_manager.workspace_root / "outputs" / filename).is_file():
            raise OSError(f"Missing patch record: {filename}")
        return filename
