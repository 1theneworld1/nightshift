"""Find the project's test command so `--verify auto` and `nightshift init` work without configuration.

Detection only looks at files (nothing is executed). The result is a suggestion the user can see and change.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

_NPM_DEFAULT_TEST = re.compile(r"no test specified")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _node(root: Path) -> dict | None:
    pkg = root / "package.json"
    if not pkg.is_file():
        return None
    try:
        scripts = json.loads(_read(pkg)).get("scripts") or {}
    except (ValueError, AttributeError):
        return None
    test = scripts.get("test") if isinstance(scripts, dict) else None
    if not isinstance(test, str) or not test.strip() or _NPM_DEFAULT_TEST.search(test):
        return None
    runner = "pnpm" if (root / "pnpm-lock.yaml").is_file() else "yarn" if (root / "yarn.lock").is_file() else "npm"
    return {"kind": "node", "command": f"{runner} test", "why": f'package.json has a "test" script ({test.strip()[:60]})'}


def _py() -> str:
    """The interpreter name that exists on this machine (many systems only have python3)."""
    return "python" if shutil.which("python") or os.name == "nt" else "python3"


def _python(root: Path) -> dict | None:
    pyproject = _read(root / "pyproject.toml")
    markers = [n for n in ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini", "requirements.txt") if (root / n).is_file()]
    has_tests = any((root / d).is_dir() for d in ("tests", "test")) or any(root.glob("test_*.py"))
    if not markers and not has_tests:
        return None
    uses_pytest = (
        (root / "pytest.ini").is_file() or (root / "conftest.py").is_file() or "pytest" in pyproject
        or "[tool:pytest]" in _read(root / "setup.cfg") or "pytest" in _read(root / "tox.ini")
        or "pytest" in _read(root / "requirements.txt") or "pytest" in _read(root / "requirements-dev.txt")
    )
    if uses_pytest:
        return {"kind": "python", "command": "pytest -q", "why": "pytest is configured or listed as a dependency"}
    if has_tests:
        folder = next((d for d in ("tests", "test") if (root / d).is_dir()), None)
        if folder is None:
            command = "discover"
        elif (root / folder / "__init__.py").is_file():
            command = f"discover -s {folder} -t ."
        else:
            command = f"discover -s {folder}"  # a plain folder of test files is not importable as a package
        return {"kind": "python", "command": f"{_py()} -m unittest {command}", "why": "tests were found and pytest is not mentioned"}
    return None


def _simple(root: Path, filename: str, kind: str, command: str) -> dict | None:
    return {"kind": kind, "command": command, "why": f"{filename} found"} if (root / filename).is_file() else None


def _gradle(root: Path) -> dict | None:
    if not any((root / n).is_file() for n in ("build.gradle", "build.gradle.kts")):
        return None
    if (root / "gradlew").is_file():
        return {"kind": "gradle", "command": "gradlew.bat test" if os.name == "nt" else "./gradlew test", "why": "gradle wrapper found"}
    return {"kind": "gradle", "command": "gradle test", "why": "build.gradle found"}


def _dotnet(root: Path) -> dict | None:
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        return {"kind": "dotnet", "command": "dotnet test", "why": "a .sln or .csproj file was found"}
    return None


def _make(root: Path) -> dict | None:
    if re.search(r"^test\s*:", _read(root / "Makefile"), re.MULTILINE):
        return {"kind": "make", "command": "make test", "why": "Makefile has a test target"}
    return None


def detect(root: Path) -> list[dict]:
    """Every test command found, best guess first. Empty when nothing is recognisable."""
    root = Path(root)
    found = [
        _node(root),
        _python(root),
        _simple(root, "Cargo.toml", "rust", "cargo test"),
        _simple(root, "go.mod", "go", "go test ./..."),
        _simple(root, "pom.xml", "maven", "mvn -q test"),
        _gradle(root),
        _dotnet(root),
        _make(root),
    ]
    return [f for f in found if f]


def best_verify(root: Path) -> dict | None:
    found = detect(root)
    return found[0] if found else None
