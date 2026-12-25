import yaml
import os
from typing import Dict, Any, Optional, List
from jinja2 import Template, Environment, BaseLoader

from Gopher.core.artifact import BuggyArtifact, DualLayerContext, RepairSession
from Gopher.core.patch import TestResult
from Gopher.LLM.token_manager import TokenManager


class PromptComposer:
    def __init__(self, config_path: str, token_manager: TokenManager):

        self.token_manager = token_manager
        self.templates = self._load_templates(config_path)
        self.env = Environment(loader=BaseLoader())

    def _load_templates(self, path: str) -> Dict[str, Any]:
        if not os.path.exists(path):
            raise FileNotFoundError(f"Prompt template file not found: {path}")

        with open(path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)

    def _comparison_prompt(self, session, round_num):
        modules = self.templates["modules"]
        artifact = session.artifact
        method, line = artifact.source_code, artifact.buggy_line_no
        task = self.env.from_string(modules["comparison"]["task"]).render(
            language=artifact.language, method=method,
            line=line, statement=method.splitlines()[line],
        )
        parts = [task]
        code, periphery = session.get_context_for_round(round_num)
        focus = code.removeprefix(method).lstrip("\n")
        if focus:
            parts.append("Focused dependency slice (read only):\n" + focus)
        if periphery:
            parts.append("Peripheral class context (read only):\n" + periphery)
        output = "method_output" if session.output_format == "M/M" else "edits_output"
        parts.append(modules["comparison"][output])
        return "\n\n".join(parts)

    def construct_prompt(self,
                         session: RepairSession,
                         round_num: int,
                         test_result: Optional[TestResult] = None) -> str:

        if session.output_format:
            return self._comparison_prompt(session, round_num)

        artifact = session.artifact

        mod_leading_cfg = self.templates["modules"]["preamble"]
        leading_text = (
            f"{mod_leading_cfg['system_message']}\n\n"
            f"{mod_leading_cfg['user_instruction']}"
        )

        if session.prompt_examples:
            leading_text += (
                f"\n\nExample buggy method:\n{self.templates['input_format_example2']}"
                f"Example repair:\n{self.templates['output_format_example2']}"
            )

        mode = session.context_by_round[round_num - 1]
        code, supplement = session.get_context_for_round(round_num)
        title, guide = "Buggy Method", ""
        if session.uniform_prompt:
            title = "Code Context"
            code = DualLayerContext.combine(code, supplement)
        elif mode == "C":
            title = "Enclosing Class"
        elif mode in ("F", "D"):
            title = "Buggy Method and Focused Dependency Slice"
        if session.uniform_prompt or mode in ("C", "F", "D", "K", "K+CS"):
            if mode in ("K", "K+CS"):
                mapping = session.context.katana_locations
            else:
                start = session.context.class_method_start if mode == "C" else 0
                if mode in ("F", "D"):
                    start = session.context.focused_method_start
                last = len(artifact.source_code.splitlines()) - 1
                mapping = f"{start}..{start + last} -> 0..{last}"
                if mode in ("F", "D") and len(code.splitlines()) > last + 1:
                    mapping += f", {last + 1}..{len(code.splitlines()) - 1} -> - (read-only context)"
            guide = f"\nCode lines -> original method lines (0-based, - means outside): {mapping}"

        mod_artifact_tmpl = self.env.from_string(self.templates["modules"]["buggy_artifact"])
        buggy_code_text = mod_artifact_tmpl.render(
            file_path=artifact.file_path,
            method_name=artifact.method_name,
            language=artifact.language,
            input_title=title,
            location_guide=guide,
            buggy_method_body=code,
            bug_line_number=artifact.buggy_line_no
        )

        context_text = ""
        if not session.uniform_prompt:
            mod_context_cfg = self.templates["modules"]["context"]
            if supplement:
                context_text = self.env.from_string(mod_context_cfg["periphery"]).render(
                    language=artifact.language, class_skeleton=supplement
                )
            elif mode != "F":
                context_text = mod_context_cfg["none"]

        mod_feedback_cfg = self.templates["modules"]["test_feedback"]

        if test_result and not test_result.passed:
            feedback_tmpl_str = mod_feedback_cfg["failure"]
            feedback_vars = {
                "error_message": test_result.error_message,
                "failed_test_name": test_result.failed_test_name
            }
        else:
            feedback_tmpl_str = mod_feedback_cfg["initial"]
            feedback_vars = {
                "issue_description": "The code fails the provided test suite. Please analyze dependencies and fix it."
            }

        feedback_text = self.env.from_string(feedback_tmpl_str).render(**feedback_vars) if session.feedback else ""

        mod_trailing_tmpl = self.env.from_string(self.templates["modules"]["postamble"])
        trailing_text = mod_trailing_tmpl.render(language=artifact.language)

        static_parts = [
            leading_text,
            "--------------------------------------------------",
            buggy_code_text,
            "--------------------------------------------------",
            trailing_text
        ]

        optimized_context = context_text if session.preserve_context else self.token_manager.optimize_prompt(
            static_parts=static_parts,
            dynamic_context=context_text,
            feedback_part=feedback_text
        )

        full_prompt = (
            f"{leading_text}\n\n"
            f"{buggy_code_text}\n\n"
            f"{optimized_context}\n\n"
            f"{feedback_text}\n\n"
            f"{trailing_text}"
        )

        if not self.token_manager.check_fit(full_prompt) and not session.preserve_context:
            full_prompt = (
                f"{leading_text}\n\n"
                f"{buggy_code_text}\n\n"
                "(Context removed due to extreme length)\n\n"
                f"{feedback_text}\n\n"
                f"{trailing_text}"
            )

        return full_prompt
