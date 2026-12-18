"""Catch the cheapest way to pass a verify command: weakening the tests instead of fixing the code."""
from __future__ import annotations

import re

from . import diffs

_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[A-Za-z0-9]+$|\.(test|spec)\.[A-Za-z0-9]+$", re.IGNORECASE)
_ASSERT = re.compile(r"\bassert\w*|\bexpect\s*\(|\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b|\brequire\.\w+|\bassertThat\b|\bXCTAssert\w*")
_SKIP = re.compile(
    r"@pytest\.mark\.(?:skip|skipif|xfail)|@unittest\.(?:skip|expectedFailure)|\bunittest\.skip\w*\(|\bself\.skipTest\(|\bpytest\.skip\(|"
    r"\b(?:it|test|describe)\.(?:skip|todo)\b|\b(?:xit|xdescribe|xtest)\s*\(|\bt\.Skip\w*\(|#\[ignore\]|@Ignore\b|@Disabled\b")


def is_test_path(rel: str) -> bool:
    return bool(_TEST_PATH.search(rel))


def scan(file_diffs: list[dict]) -> dict:
    """{"deleted": [path], "skips": {path: count}, "assertions": {path: net removed}} for test files only."""
    out: dict = {"deleted": [], "skips": {}, "assertions": {}}
    for d in file_diffs:
        if not is_test_path(d["path"]):
            continue
        if d["status"] == "deleted":
            out["deleted"].append(d["path"])
            continue
        if d["note"] or not d["lines"]:
            continue
        skips = removed = added = 0
        for sign, _, text in diffs.changed_lines(d):
            if sign == "+":
                skips += bool(_SKIP.search(text))
                added += bool(_ASSERT.search(text))
            else:
                removed += bool(_ASSERT.search(text))
        if skips:
            out["skips"][d["path"]] = skips
        if removed - added >= 2:
            out["assertions"][d["path"]] = removed - added
    return out
