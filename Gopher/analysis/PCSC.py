import json
from pathlib import Path
from typing import Optional, Set

from Gopher.analysis.CPG_joern import JoernBridge
from Gopher.core.artifact import BuggyArtifact


class PeripheralContextExtractor:
    def __init__(self, joern_bridge: JoernBridge):
        self.joern = joern_bridge
        self.skeleton_script = joern_bridge.query_script("ast_extraction", "ast_structure.sc")

    def extract_structure(self, cpg_path: str, artifact: BuggyArtifact, focused_lines: Set[int],
                          unfiltered: bool = False) -> dict:
        params = {
            "filename": str(Path(artifact.file_path).resolve()),
            "lineNumber": str(artifact.buggy_line_no),
            "methodName": artifact.method_name,
            "focusedLines": ",".join(str(line) for line in sorted(focused_lines)),
        }
        if unfiltered:
            params["unfiltered"] = "true"
        output = self.joern.execute_query_script(cpg_path, self.skeleton_script, params)
        for line in reversed(output.splitlines()):
            if line.strip().startswith("{"):
                try:
                    structure = json.loads(line)
                except json.JSONDecodeError:
                    continue
                method = structure.get("method")
                if (
                    isinstance(structure.get("context"), str)
                    and isinstance(method, dict)
                    and isinstance(method.get("name"), str)
                    and isinstance(method.get("code"), str)
                    and method["code"]
                    and type(method.get("startLine")) is int
                    and type(method.get("endLine")) is int
                    and 1 <= method["startLine"] <= artifact.buggy_line_no <= method["endLine"]
                ):
                    return structure
        raise ValueError(f"{self.skeleton_script.name} did not return a valid class context and method.")

    def generate_context(
        self, cpg_path: str, artifact: BuggyArtifact, focused_lines: Optional[Set[int]] = None
    ) -> str:
        return self.extract_structure(cpg_path, artifact, focused_lines or {artifact.buggy_line_no})["context"]
