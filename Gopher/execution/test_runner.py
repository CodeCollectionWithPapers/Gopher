import re
import shlex
import time
from pathlib import Path
from typing import Dict, Any, Optional
from Gopher.core.patch import TestResult
from Gopher.core.artifact import BuggyArtifact
from Gopher.core.experiment import RepairTimeout
from Gopher.execution.container import DockerContainerManager

class TestRunner:

    def __init__(self, config: Dict[str, Any], container_manager: DockerContainerManager):

        self.config = config
        self.container_manager = container_manager
        self.datasets_config = config.get("datasets", {})
        self.d4j_projects = {
            "Chart", "Cli", "Closure", "Codec", "Collections", "Compress",
            "Csv", "Gson", "JacksonCore", "JacksonDatabind", "JacksonXml",
            "Jsoup", "JxPath", "Lang", "Math", "Mockito", "Time"
        }

    def run_tests(self, artifact: BuggyArtifact, container, timeout: int = 300) -> TestResult:
        start_time = time.time()

        try:
            if artifact.project_name in self.d4j_projects:
                result = self._run_defects4j(artifact, container, timeout)
            elif "minecraft" in artifact.project_name.lower() or "fabric" in artifact.project_name.lower():
                result = self._run_gradle_test(artifact, container, timeout)
            elif "quixbugs" in artifact.project_name.lower():
                result = self._run_quixbugs(artifact, container, timeout)
            else:
                result = self._run_gradle_test(artifact, container, timeout)

        except RepairTimeout:
            raise
        except Exception as e:
            result = TestResult(
                passed=False,
                error_message=f"Internal Runner Error: {str(e)}",
                failed_test_name="Infrastructure"
            )

        result.execution_time = time.time() - start_time
        return result

    def _run_defects4j(self, artifact: BuggyArtifact, container, timeout: int) -> TestResult:

        d4j_cfg = self.datasets_config.get("defects4j", {})
        work_dir = f"/workspace/{artifact.project_name}_{artifact.bug_id}"

        compile_cmd = d4j_cfg.get("compile_cmd", "defects4j compile").format(work_dir=work_dir)
        exit_code, stdout, stderr = self.container_manager.exec_command(
            container, compile_cmd, workdir=work_dir, timeout=timeout
        )

        if exit_code in (124, 137):
            return TestResult(passed=False, failed_test_name="Timeout", error_message="Compilation timed out.")
        if exit_code in (-1, 125, 126, 127):
            return TestResult(passed=False, failed_test_name="Infrastructure", error_message=stderr)
        if exit_code != 0:
            return TestResult(
                passed=False,
                error_message=self._clean_compile_error(stderr + stdout),
                failed_test_name="Compilation"
            )

        test_cmd = d4j_cfg.get("test_cmd", "defects4j test").format(work_dir=work_dir)
        exit_code, stdout, stderr = self.container_manager.exec_command(
            container, test_cmd, workdir=work_dir, timeout=timeout
        )

        if exit_code in (124, 137):
            return TestResult(passed=False, failed_test_name="Timeout", error_message="Test suite timed out.")
        result = self._parse_defects4j_output(stdout, stderr)
        if exit_code != 0 and result.passed:
            return TestResult(passed=False, failed_test_name="ExecutionError", error_message=stderr or stdout)
        return result

    def _parse_defects4j_output(self, stdout: str, stderr: str) -> TestResult:
        if "Failing tests: 0" in stdout:
            return TestResult(passed=True)

        fail_match = re.search(r"Failing tests: (\d+)", stdout)
        if fail_match:
            count = int(fail_match.group(1))

            test_lines = re.findall(r"^\s*-\s+(.*)$", stdout, re.MULTILINE)
            first_test = test_lines[0] if test_lines else "UnknownTest"

            error_msg = f"Defects4J reported {count} failures."
            if stderr:
                error_msg += f"\nOutput:\n{stderr[:1000]}"

            return TestResult(
                passed=False,
                error_message=error_msg,
                failed_test_name=first_test
            )

        return TestResult(
            passed=False,
            error_message=f"Defects4J execution failed unexpectedly:\n{stderr}\n{stdout[:500]}",
            failed_test_name="ExecutionError"
        )

    def _run_gradle_test(self, artifact: BuggyArtifact, container, timeout: int) -> TestResult:

        cmd = "./gradlew test"
        exit_code, stdout, stderr = self.container_manager.exec_command(
            container, cmd, workdir="/workspace", timeout=timeout
        )

        if exit_code == 0:
            return TestResult(passed=True)

        return self._parse_gradle_output(stdout, stderr)

    def _parse_gradle_output(self, stdout: str, stderr: str) -> TestResult:

        test_pattern = r"((?:[a-zA-Z_0-9]+\.)+[a-zA-Z_0-9]+)\s+>\s+([a-zA-Z_0-9]+)\s+FAILED"
        match = re.search(test_pattern, stdout)

        failed_test = "UnknownTest"
        if match:
            failed_test = f"{match.group(1)}::{match.group(2)}"

        error_lines = []
        capture = False
        for line in stdout.splitlines():
            if "FAILED" in line and failed_test in line:
                capture = True
            if capture:
                if any(x in line for x in ["Exception", "Error", "at "]):
                    error_lines.append(line.strip())
                if len(error_lines) > 5:
                    break

        error_msg = "\n".join(error_lines) if error_lines else "Tests failed"

        return TestResult(
            passed=False,
            error_message=error_msg,
            failed_test_name=failed_test
        )

    def run_quixbugs_case(self, artifact: BuggyArtifact, container, timeout: int = 300) -> TestResult:
        name = Path(artifact.file_path).stem
        if artifact.language == "java":
            target = shlex.quote(f"java_testcases.junit.{name.upper()}_TEST")
            cmd = f"gradle --no-daemon test --tests {target}"
        else:
            target = shlex.quote(f"python_testcases/test_{name.lower()}.py")
            cmd = f"python -B -m pytest -q {target}"
        code, stdout, stderr = self.container_manager.exec_command(
            container, cmd, workdir="/workspace", timeout=timeout
        )
        if code == 0:
            return TestResult(passed=True)
        if code in (-1, 125, 126, 127) or (artifact.language == "python" and code in (3, 4, 5)):
            raise RuntimeError(f"Cannot run QuixBugs tests: {stderr or stdout}")
        if code in (124, 137):
            return TestResult(passed=False, failed_test_name="Timeout", error_message="Tests timed out.")
        return TestResult(passed=False, failed_test_name=target, error_message=(stdout + stderr)[-1200:])

    def _run_quixbugs(self, artifact: BuggyArtifact, container, timeout: int) -> TestResult:

        cmd = f"python3 scripts/run_quixbugs_test.py --bug {artifact.bug_id}"

        exit_code, stdout, stderr = self.container_manager.exec_command(
            container, cmd, workdir="/workspace", timeout=timeout
        )

        if exit_code == 0:
            return TestResult(passed=True)

        return self._parse_python_traceback(stderr + stdout)

    def _parse_python_traceback(self, output: str) -> TestResult:

        lines = output.strip().splitlines()
        if not lines:
            return TestResult(passed=False, error_message="Empty error output", failed_test_name="Unknown")

        last_line = lines[-1]
        return TestResult(
            passed=False,
            error_message=output[-1000:],
            failed_test_name="QuixBugs_Test_Case"
        )

    def _clean_compile_error(self, output: str) -> str:

        lines = [line for line in output.splitlines() if "error:" in line or "Error:" in line]
        if lines:
            return "\n".join(lines[:5])
        return output[-500:]
