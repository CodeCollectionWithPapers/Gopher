import os
import json
import re
import subprocess
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional


def run_cmd(cmd: List[str], cwd: str = ".") -> str:
    result = subprocess.run(
        cmd, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        raise RuntimeError(f"Command failed: {cmd}\nStderr: {result.stderr}")
    return result.stdout.strip()


def parse_d4j_info(info_text: str, project_root: str) -> Dict[str, Any]:

    src_dir_cmd = ["defects4j", "export", "-p", "dir.src.classes"]
    src_dir = run_cmd(src_dir_cmd, cwd=project_root)

    mod_classes_cmd = ["defects4j", "export", "-p", "classes.modified"]
    mod_classes_str = run_cmd(mod_classes_cmd, cwd=project_root)
    target_class = mod_classes_str.splitlines()[0].split("::")[0].strip()

    rel_file_path = target_class.replace(".", "/") + ".java"
    full_file_path = os.path.join(src_dir, rel_file_path)

    return {
        "src_root": src_dir,
        "rel_file_path": rel_file_path,
        "full_file_path": full_file_path,
        "class_name": target_class
    }

def get_buggy_diff(project_root: str, file_path: str) -> str:
    root = Path(project_root).resolve()
    relative = Path(file_path).resolve().relative_to(root).as_posix()
    
    prefix = f"D4J_{root.name}"
    return run_cmd([
        "git", "diff", "--no-ext-diff", "--no-color", "--unified=0",
        f"{prefix}_FIXED_VERSION", f"{prefix}_BUGGY_VERSION", "--", relative,
    ], cwd=project_root)


def get_buggy_line(project_root: str, file_path: str) -> int:
    diff = get_buggy_diff(project_root, file_path)
    hunks = re.findall(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE)
    if not hunks:
        raise ValueError(f"No changed lines found in {file_path}")
    for start, count in hunks:
        if count != "0":
            return int(start) - 1
    with open(file_path, "rb") as source:
        return min(int(hunks[0][0]), sum(1 for _ in source) - 1)

def process_bug(project: str, bug_id: str, output_dir: Path) -> Optional[Dict[str, Any]]:
    work_dir = output_dir / "checkout" / f"{project}_{bug_id}"
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        run_cmd(["defects4j", "checkout", "-p", project, "-v", f"{bug_id}b", "-w", str(work_dir)])
        meta = parse_d4j_info("", str(work_dir))

        abs_file_path = work_dir / meta["full_file_path"]
        if not abs_file_path.exists():
            return None

        with open(abs_file_path, 'r', encoding='utf-8', errors='replace') as f:
            source_code = f.read()

        buggy_line_no = get_buggy_line(str(work_dir), str(abs_file_path))
        if not 0 <= buggy_line_no < len(source_code.splitlines()):
            raise ValueError(f"Fault location outside {abs_file_path}")

        artifact = {
            "project_name": project,
            "bug_id": bug_id,
            "file_path": str(abs_file_path.resolve()),
            "method_name": "unknown_method",
            "buggy_line_no": buggy_line_no,
            "source_code": source_code,
            "language": "java"
        }

        return artifact

    except Exception:
        return None

def main():
    parser = argparse.ArgumentParser(description="Preprocess Defects4J bugs for Gopher.")
    parser.add_argument("--output_dir", required=True, help="Directory to save artifacts")
    parser.add_argument("--project", help="Project name (e.g., Chart)")
    parser.add_argument("--ids", help="Bug IDs (e.g., 1,2,3 or 1-10)")
    parser.add_argument("--id_file", type=Path, help="One Project_ID per line, e.g. configs/rq4_defects4j_ids.txt")

    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.id_file:
        if args.project or args.ids:
            parser.error("Use either --id_file or --project and --ids.")
        pairs = []
        for entry in args.id_file.read_text(encoding="utf-8-sig").split():
            match = re.fullmatch(r"([A-Za-z]+)[_-](\d+)", entry)
            if not match:
                parser.error(f"Invalid Defects4J ID: {entry}")
            pairs.append(match.groups())
        if len(set(pairs)) != len(pairs):
            parser.error("Duplicate Defects4J bug ID.")
        name = args.id_file.stem
    else:
        if not args.project or not args.ids:
            parser.error("Supply --project and --ids, or --id_file.")
        if "-" in args.ids:
            start, end = map(int, args.ids.split("-"))
            bug_ids = [str(i) for i in range(start, end + 1)]
        else:
            bug_ids = args.ids.split(",")
        pairs = [(args.project, bid) for bid in bug_ids]
        name = args.project

    artifacts = []
    for project, bid in pairs:
        art = process_bug(project, bid, output_dir)
        if art:
            artifacts.append(art)
        elif args.id_file:
            raise SystemExit(f"Failed to prepare {project}-{bid}. Incomplete manifest not written.")

    if not artifacts:
        raise SystemExit("No valid Defects4J fault locations found. Manifest not written.")

    manifest_path = output_dir / f"{name}_manifest.json"
    with open(manifest_path, 'w') as f:
        json.dump(artifacts, f, indent=4)


if __name__ == "__main__":
    main()
