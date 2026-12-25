import re
from pathlib import Path
from typing import Tuple

from Gopher.analysis.CPG_joern import JoernBridge
from Gopher.analysis.FDS import FocusedSlicer
from Gopher.analysis.PCSC import PeripheralContextExtractor
from Gopher.core.artifact import BuggyArtifact, DualLayerContext


class ContextBuilder:
    def __init__(self, joern_bridge: JoernBridge):
        self.slicer = FocusedSlicer(joern_bridge)
        self.periphery = PeripheralContextExtractor(joern_bridge)

    def build_context(self, cpg_path: str, artifact: BuggyArtifact, modes=("M", "F", "D"),
                      method_fallback: bool = False) -> Tuple[DualLayerContext, dict]:
        needs_focus = bool(set(modes) & {"F", "D", "P"})
        needs_cs = any(mode.endswith("+CS") for mode in modes)
        if method_fallback and needs_focus:
            structure = self.periphery.extract_structure(cpg_path, artifact, {artifact.buggy_line_no})
            skeleton = structure["context"].strip()
            if not skeleton or re.fullmatch(r"[^{}\n]+\{\s*\}", skeleton):
                return DualLayerContext(), structure["method"]
        data, control = self.slicer.dependency_lines(cpg_path, artifact) if needs_focus else (set(), set())
        focus = data | control | {artifact.buggy_line_no}
        structure = self.periphery.extract_structure(cpg_path, artifact, focus, unfiltered=needs_cs and not needs_focus)
        method = structure["method"]
        source = Path(artifact.file_path).read_text(encoding="utf-8").splitlines()
        context = DualLayerContext()
        if needs_focus:
            start = method["startLine"]
            covered = all(n in focus for n, text in enumerate(method["code"].splitlines(), start) if text.strip())
            lines = focus.difference(range(start, method["endLine"] + 1)) if covered else focus
            excerpt = self.slicer._construct_code_block(source, lines)
            context.focused_slice = context.combine(method["code"], excerpt)
            context.peripheral_context = structure["context"]
        if needs_cs:
            skeleton = self.periphery.extract_structure(cpg_path, artifact, focus, unfiltered=True) if needs_focus else structure
            context.cs_context = skeleton["context"]
            if not context.cs_context:
                raise ValueError("Missing class skeleton for the CS baseline.")
        if "C" in modes:
            start = structure["classStart"] - 1
            header = [line for line in source[:start] if line.lstrip().startswith(("import ", "package "))]
            body = self._class_source("\n".join(source[start:]))
            context.class_context = "\n".join(header + [body])
            context.class_method_start = len(header) + method["startLine"] - 1 - start
        if set(modes) & {"K", "K+CS"}:
            lines = self.slicer.backward_lines(cpg_path, artifact)
            context.katana_context = self.slicer._construct_code_block(source, lines)
            context.katana_locations = ", ".join(
                f"{i} -> {n - method['startLine'] if method['startLine'] <= n <= method['endLine'] else '-'}"
                for i, n in enumerate(sorted(lines))
            )
        return context, method

    @staticmethod
    def _class_source(source: str) -> str:
        tokens = r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}]'
        depth = 0
        for match in re.finditer(tokens, source, re.DOTALL):
            if match[0] == "{":
                depth += 1
            elif match[0] == "}":
                depth -= 1
                if depth == 0:
                    return source[:match.end()]
        raise ValueError("Could not locate the end of the enclosing class.")

    def build_mixed_context(self, cpg_path: str, artifact: BuggyArtifact) -> str:
        context, method = self.build_context(cpg_path, artifact, ("D",))
        return context.code_for("D", method["code"])
