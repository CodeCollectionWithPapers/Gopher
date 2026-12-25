import json
from pathlib import Path
from typing import List, Set, Tuple

from Gopher.analysis.CPG_joern import JoernBridge
from Gopher.core.artifact import BuggyArtifact


class FocusedSlicer:
    def __init__(self, joern_bridge: JoernBridge):
        self.joern = joern_bridge
        self.ddg_script_path = joern_bridge.query_script("data_dep_slice", "data_dependency.sc")
        self.cdg_script_path = joern_bridge.query_script("control_dep_slice", "control_dependency.sc")

    def dependency_lines(self, cpg_path: str, artifact: BuggyArtifact) -> Tuple[Set[int], Set[int]]:
        if artifact.buggy_line_no < 1:
            raise ValueError("A 1-based source-file fault line is required for dependency slicing.")
        params = {
            "filename": str(Path(artifact.file_path).resolve()),
            "lineNumber": str(artifact.buggy_line_no),
            "methodName": artifact.method_name,
        }
        return (
            self._run_slicing_strategy(cpg_path, self.ddg_script_path, params),
            self._run_slicing_strategy(cpg_path, self.cdg_script_path, params),
        )

    def backward_lines(self, cpg_path: str, artifact: BuggyArtifact) -> Set[int]:
        script = self.joern.query_script("katana_backward_slice", "katana.sc")
        return self._run_slicing_strategy(cpg_path, script, {
            "filename": str(Path(artifact.file_path).resolve()),
            "lineNumber": str(artifact.buggy_line_no),
            "methodName": artifact.method_name,
        })

    def generate_slices(self, cpg_path: str, artifact: BuggyArtifact) -> Tuple[str, str]:
        data, control = self.dependency_lines(cpg_path, artifact)
        lines = Path(artifact.file_path).read_text(encoding="utf-8").splitlines()
        return self._construct_code_block(lines, data), self._construct_code_block(lines, control)

    def _run_slicing_strategy(self, cpg_path: str, script_path: Path, params: dict) -> Set[int]:
        output = self.joern.execute_query_script(cpg_path, script_path, params)
        for line in reversed(output.splitlines()):
            if line.strip().startswith("["):
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, list) and all(type(value) is int and value > 0 for value in data):
                    return set(data)
        raise ValueError(f"{script_path.name} did not return a JSON array of source lines.")

    @staticmethod
    def _construct_code_block(source_lines: List[str], line_numbers: Set[int]) -> str:
        if any(line < 1 or line > len(source_lines) for line in line_numbers):
            raise ValueError("Joern returned a dependency line outside the source file.")
        return "\n".join(source_lines[line - 1] for line in sorted(line_numbers))
