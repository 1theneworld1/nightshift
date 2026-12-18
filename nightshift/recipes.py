"""Ready-made overnight tasks. A recipe is just a well-written task plus a safe default scope.

They only ask the agent to edit files (no shell), so they work with the default agent command.
Pass --scope to narrow or widen the default scope, and --verify to gate the result on your tests.
"""
from __future__ import annotations

from .store import NightshiftError

RECIPES: dict[str, dict] = {
    "tests": {
        "summary": "write missing unit tests for the least-tested code",
        "scope": ["tests/**", "test/**", "__tests__/**", "test_*", "**/test_*", "**/*_test.*", "**/*.test.*", "**/*.spec.*"],
        "task": (
            "Find the modules or functions with the weakest test coverage by reading the code and the existing tests, "
            "and add meaningful unit tests for them. Follow the existing test framework, naming and style. "
            "Cover edge cases and error paths, not just the happy path. Do not change production code: if a test "
            "reveals a probable bug, write the test so that it documents the current behavior, mark it clearly in a "
            "comment, and mention the suspected bug in your final summary."
        ),
    },
    "docs-sync": {
        "summary": "fix README and docs that no longer match the code",
        "scope": ["*.md", "docs/**"],
        "task": (
            "Compare the README and the docs with the actual code: command-line flags, function and class names, "
            "configuration keys, install steps and code examples. Fix every inaccuracy and remove references to things "
            "that no longer exist. Keep the author's tone and structure; make small, precise edits. Do not change any "
            "source code. List in your final summary what you corrected and anything you could not verify."
        ),
    },
    "todo-triage": {
        "summary": "collect TODO/FIXME comments into a prioritized TODO_TRIAGE.md",
        "scope": ["TODO_TRIAGE.md"],
        "task": (
            "Search the source tree for TODO, FIXME, HACK and XXX comments. Write TODO_TRIAGE.md grouping them by "
            "area, with file:line, the comment text, a one-line guess at the real work needed, and an effort estimate "
            "(S/M/L). Put the ones that look like correctness or security risks first. Do not modify any other file."
        ),
    },
    "dead-code": {
        "summary": "report unused code with evidence (never deletes anything)",
        "scope": ["DEAD_CODE.md"],
        "task": (
            "Look for functions, classes, exports, modules and configuration keys that appear to be unused. For each "
            "candidate, search the whole project (including tests, scripts and docs) and record the evidence that "
            "nothing references it, plus how confident you are and what could still reference it dynamically "
            "(reflection, plugins, public API). Write the report to DEAD_CODE.md. Do not delete or edit any other file."
        ),
    },
    "docstrings": {
        "summary": "add missing docstrings and type hints, no behavior change",
        "scope": [],
        "task": (
            "Add clear docstrings (or the language's equivalent doc comments) and type annotations to public functions, "
            "classes and modules that lack them. Describe what the code does and why, not how line by line. Do not "
            "change behavior, names, signatures' semantics or formatting of untouched code. Pair this recipe with "
            "--verify so that any accidental break is rolled back."
        ),
    },
    "refactor-small": {
        "summary": "make one small readability refactor without changing behavior",
        "scope": [],
        "task": (
            "Pick the single function or module that is hardest to read (very long, deeply nested, duplicated logic) "
            "and refactor it for clarity with the smallest reasonable diff. Preserve behavior and public interfaces "
            "exactly. Do not touch unrelated code. Explain the change and the reasoning in your final summary. Pair "
            "this recipe with --verify so that any accidental break is rolled back."
        ),
    },
}


def names() -> list[str]:
    return sorted(RECIPES)


def get(name: str) -> dict:
    try:
        return RECIPES[name]
    except KeyError:
        raise NightshiftError(f"unknown recipe {name!r}; available: {', '.join(names())}") from None


def compose_task(name: str, extra: str | None = None) -> str:
    task = get(name)["task"]
    extra = (extra or "").strip()
    return f"{task}\n\nExtra instructions from the user: {extra}" if extra else task
