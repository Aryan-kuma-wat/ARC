"""
Checks what .github/workflows/draft-release.yml is about to offer as a release, and writes the release notes.

Only an installer that the "tests" workflow built and tested for exactly this commit of main is accepted.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "docs" / "RELEASE_NOTES.md"


def tested_run(runs, commit, repository):
    """The id of the newest run of the tests for a push of this commit to main. It must have passed."""
    fitting = [r for r in runs if (r["path"], r["event"], r["head_branch"], r["head_sha"],
                                   r["head_repository"]["full_name"])
               == (".github/workflows/tests.yml", "push", "main", commit, repository)]
    if not fitting:
        raise SystemExit("The tests have not run for this commit of main.")
    newest = max(fitting, key=lambda r: r["id"])
    if newest["conclusion"] != "success":
        raise SystemExit(f"The tests for this commit have not passed: {newest['conclusion'] or newest['status']}.")
    return newest["id"]


def installer_in(folder, version):
    """The only file in the folder. Its name must hold the version."""
    files = [p for p in Path(folder).rglob("*") if p.is_file()]
    if [p.name for p in files] != [f"ARC-Setup-{version}.exe"]:
        raise SystemExit(f"Expected only ARC-Setup-{version}.exe, found: {sorted(p.name for p in files)}")
    return files[0]


def notes(template, version, sha256):
    text = template.replace("{VERSION}", version).replace("{SHA256}", sha256)
    left = re.findall(r"\{[A-Z0-9_]+\}", text)
    if left or sha256 not in text:
        raise SystemExit(f"The release notes are not complete: {left or 'no SHA-256'}")
    return text


def arc_version():
    return re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', (ROOT / "arc.py").read_text(encoding="utf-8"), re.M).group(1)


if __name__ == "__main__":
    if sys.argv[1] == "run":  # run <runs.json> <commit> <repository>
        print(tested_run(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))["workflow_runs"], *sys.argv[3:5]))
    elif sys.argv[1] == "version":
        print(arc_version())
    elif sys.argv[1] == "notes":  # notes <folder with the installer>
        found = installer_in(sys.argv[2], arc_version())
        print(notes(NOTES.read_text(encoding="utf-8"), arc_version(), hashlib.sha256(found.read_bytes()).hexdigest()))
    else:
        raise SystemExit("Unknown step.")
