"""Build script for Jovy RE-7500 Control & Profiler with automatic version bump."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION_FILE = ROOT / "src" / "version.py"
SPEC_FILE = ROOT / "JovyRE7500Control.spec"
VERSION_RE = re.compile(r'(__version__\s*=\s*")(\d+)\.(\d+)\.(\d+)(")')


def parse_version(text: str) -> tuple[int, int, int]:
    match = VERSION_RE.search(text)
    if not match:
        raise RuntimeError(f"Could not parse __version__ in {VERSION_FILE}")
    return int(match.group(2)), int(match.group(3)), int(match.group(4))


def bump_version(major: int, minor: int, patch: int, part: str) -> tuple[int, int, int]:
    if part == "major":
        return major + 1, 0, 0
    if part == "minor":
        return major, minor + 1, 0
    return major, minor, patch + 1


def write_version(old_text: str, new_ver: tuple[int, int, int]) -> None:
    ver_str = f"{new_ver[0]}.{new_ver[1]}.{new_ver[2]}"
    new_text = VERSION_RE.sub(rf"\g<1>{ver_str}\g<5>", old_text, count=1)
    VERSION_FILE.write_text(new_text, encoding="utf-8")


def find_pyinstaller() -> str:
    venv_pyinstaller = ROOT / ".venv" / "Scripts" / "pyinstaller.exe"
    if venv_pyinstaller.exists():
        return str(venv_pyinstaller)
    return "pyinstaller"


def main() -> int:
    parser = argparse.ArgumentParser(description="Bump version and build JovyRE7500Control.exe")
    parser.add_argument(
        "--bump",
        choices=("patch", "minor", "major"),
        default="patch",
        help="Version component to increment (default: patch)",
    )
    parser.add_argument(
        "--no-bump",
        action="store_true",
        help="Build without incrementing the version",
    )
    args = parser.parse_args()

    old_text = VERSION_FILE.read_text(encoding="utf-8")
    current = parse_version(old_text)

    if args.no_bump:
        target = current
    else:
        target = bump_version(*current, args.bump)
        write_version(old_text, target)

    ver_str = f"{target[0]}.{target[1]}.{target[2]}"
    default_exe = ROOT / "dist" / "JovyRE7500Control.exe"
    exe_name = "JovyRE7500Control"
    if default_exe.exists():
        try:
            with default_exe.open("r+b"):
                pass
        except OSError:
            exe_name = f"JovyRE7500Control_v{ver_str}"
            print(f"Note: {default_exe.name} is currently running; building dist/{exe_name}.exe instead.")

    print(f"Building {exe_name} v{ver_str}...")

    env = {**os.environ, "JOVY_EXE_NAME": exe_name}
    cmd = [find_pyinstaller(), "--noconfirm", str(SPEC_FILE)]
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    if result.returncode != 0:
        if not args.no_bump:
            VERSION_FILE.write_text(old_text, encoding="utf-8")
            print(f"Build failed; restored version to {current[0]}.{current[1]}.{current[2]}", file=sys.stderr)
        return result.returncode

    print(f"Build succeeded: dist/{exe_name}.exe (v{ver_str})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
