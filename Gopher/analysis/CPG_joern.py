import os
import subprocess
import yaml
import shutil
import shlex
from pathlib import Path
from typing import Optional, Dict, Any, List

from Gopher.core.artifact import BuggyArtifact
from Gopher.core.experiment import remaining_timeout


class JoernBridge:

    def __init__(self, config_path: str = "configs/settings.yaml"):

        self.config = self._load_config(config_path)
        self.joern_config = self.config.get("joern", {})

        self.joern_bin = Path(self.joern_config.get("installation_path", "/usr/bin"))
        self.jvm_opts = self.joern_config.get("java_opts", "-Xmx8g") + " -Dfile.encoding=UTF-8"

    def _load_config(self, path: str) -> Dict[str, Any]:
        if not os.path.exists(path):
            return {}
        with open(path, 'r') as f:
            return yaml.safe_load(f)

    def _command(self, key: str, default: str) -> str:
        name = self.joern_config.get(key, default)
        path = shutil.which(str(self.joern_bin / name)) or shutil.which(name)
        if not path:
            raise FileNotFoundError(f"Joern command {name!r} not found in {self.joern_bin} or PATH.")
        return path

    def query_script(self, key: str, default: str) -> Path:
        scripts = self.joern_config.get("scripts", {})
        if key in scripts:
            path = Path(scripts[key])
            if not path.is_absolute():
                path = Path(__file__).resolve().parents[2] / path
            return path.resolve()
        return Path(__file__).with_name("scala").joinpath(default).resolve()

    def generate_cpg(self, artifact: BuggyArtifact, output_dir: str) -> str:
        os.makedirs(output_dir, exist_ok=True)

        cpg_path = os.path.join(output_dir, "cpg.bin")

        source_file = str(Path(artifact.file_path).resolve())
        language = {"java": "javasrc", "python": "pythonsrc"}.get(artifact.language.lower(), artifact.language)

        cmd = [
            self._command("parse_command", "joern-parse"),
            source_file,
            "--language", language,
            "--output", cpg_path
        ]

        env = os.environ.copy()
        env["JAVA_OPTS"] = self.jvm_opts

        timeout = self.joern_config.get("timeouts", {}).get("cpg_generation", 600)

        try:
            self._run_command(cmd, env=env, timeout=timeout)

            if not os.path.exists(cpg_path):
                raise RuntimeError(f"CPG file was not created at {cpg_path}")

            return cpg_path

        except subprocess.CalledProcessError as e:
            raise RuntimeError("Joern parse command failed.") from e

    def generate_graph_representations(self, cpg_path: str, output_dir: str):
        export_cmd = self._command("export_command", "joern-export")

        reprs = ["ast", "pdg", "cdg"]

        for repr_type in reprs:
            out_file = os.path.join(output_dir, f"{repr_type}.dot")
            cmd = [
                export_cmd,
                cpg_path,
                "--repr", repr_type,
                "--out", out_file
            ]

            try:
                self._run_command(cmd, timeout=300)
            except Exception:
                continue

    def execute_query_script(self, cpg_path: str, script_path: Path, params: Optional[Dict[str, str]] = None) -> str:
        script = Path(script_path).resolve(strict=True)
        arguments = {**(params or {}), "cpgFile": str(Path(cpg_path).resolve(strict=True))}
        launcher = Path(self._command("cli_command", "joern"))
        env = os.environ.copy()
        env["JAVA_OPTS"] = self.jvm_opts
        if os.name == "nt" and launcher.name.lower() == "joern.bat":
            java = shutil.which("java")
            if env.get("JAVA_HOME"):
                java = shutil.which(str(Path(env["JAVA_HOME"]) / "bin" / "java.exe")) or java
            if not java:
                raise FileNotFoundError("Java was not found in JAVA_HOME or PATH.")
            cmd = [
                java, *shlex.split(self.jvm_opts), "-cp", str(launcher.parent / "lib" / "*"),
                "replpp.scripting.NonForkingScriptRunner", "--cpinherit", "--nocolors",
            ]
            import_flag = "--predef"
        else:
            cmd = [str(launcher)]
            import_flag = "--import"
        cmd.extend(("--script", str(script)))
        support = script.with_name("gopher_queries.sc")
        if support.is_file():
            cmd.extend((import_flag, str(support)))
        for name, value in arguments.items():
            cmd.extend(("--param", f"{name}={value}"))

        timeout = self.joern_config.get("timeouts", {}).get("script_execution", 300)

        result = self._run_command(cmd, env=env, timeout=timeout, capture_output=True)
        return result.stdout

    def _run_command(self, cmd: List[str], env: Dict = None, timeout: int = 600, capture_output: bool = False):

        if env is None:
            env = os.environ.copy()

        run_args = {
            "env": env,
            "timeout": remaining_timeout(timeout),
            "check": True,
            "encoding": "utf-8",
            "errors": "replace",
        }

        if capture_output:
            run_args["stdout"] = subprocess.PIPE
            run_args["stderr"] = subprocess.PIPE
        else:
            run_args["stdout"] = subprocess.PIPE
            run_args["stderr"] = subprocess.PIPE

        return subprocess.run(cmd, **run_args)
