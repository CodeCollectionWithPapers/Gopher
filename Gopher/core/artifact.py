from dataclasses import dataclass, field
from typing import List, Tuple

@dataclass
class BuggyArtifact:

    project_name: str
    bug_id: str
    file_path: str
    method_name: str
    buggy_line_no: int
    source_code: str
    language: str = "java"

    @classmethod
    def from_manifest(cls, item: dict):
        source_line = item["buggy_line_no"]
        if isinstance(source_line, str):
            source_line = int(source_line)
        if type(source_line) is not int or source_line < 0:
            raise ValueError("buggy_line_no must be a non-negative, 0-based source-file line number")
        return cls(
            project_name=item["project_name"], bug_id=str(item["bug_id"]), file_path=item["file_path"],
            method_name=item.get("method_name", "unknown"), buggy_line_no=source_line + 1,
            source_code=item["source_code"], language=item.get("language", "java"),
        )

    @property
    def identifier(self) -> str:
        return f"{self.project_name}-{self.bug_id}"

@dataclass
class DualLayerContext:
    focused_slice: str = ""
    focused_method_start: int = 0
    peripheral_context: str = ""
    class_context: str = ""
    cs_context: str = ""
    katana_context: str = ""
    class_method_start: int = 0
    katana_locations: str = ""

    def is_empty(self) -> bool:
        return not any((self.focused_slice, self.peripheral_context, self.class_context,
                        self.cs_context, self.katana_context))

    @staticmethod
    def combine(code: str, supplement: str) -> str:
        return "\n\n".join(filter(None, (code, supplement)))

    def code_for(self, mode: str, method: str) -> str:
        return self.combine(*self.code_parts(mode, method))

    def code_parts(self, mode: str, method: str) -> Tuple[str, str]:
        if mode == "C":
            return self.class_context, ""
        if mode in ("K", "K+CS"):
            code = self.katana_context
        elif mode in ("F", "D"):
            code = self.focused_slice
        elif mode in ("M", "M+CS", "P"):
            code = method
        else:
            raise ValueError(f"Unknown context mode: {mode}")
        if mode in ("M+CS", "K+CS"):
            return code, self.cs_context
        if mode in ("D", "P"):
            return code, self.peripheral_context
        return code, ""

@dataclass
class RepairSession:

    artifact: BuggyArtifact
    context: DualLayerContext
    workspace_dir: str
    feedback_history: List[str] = field(default_factory=list)
    context_by_round: List[str] = field(default_factory=lambda: ["M", "F", "D"])
    prompt_examples: int = 0
    feedback: bool = True
    preserve_context: bool = False
    uniform_prompt: bool = False
    output_format: str = ""

    def get_context_for_round(self, round_num: int) -> Tuple[str, str]:
        mode = self.context_by_round[round_num - 1]
        return self.context.code_parts(mode, self.artifact.source_code)
