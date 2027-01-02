#!/usr/bin/env python3
"""Fork CI: choose which test files a pull request runs.

Fork-only (youngsecurity/hermes-agent); upstream has no such file, so a sync never conflicts on it.
Upstream runs the whole suite (~114k tests, ~200 runner-minutes) for any Python change. A fork PR
usually touches a few files, so it runs the tests that can see them:

* a changed test file runs itself;
* a changed module runs every test file that imports it directly, or names it in a string
  (``patch("pkg.mod.attr")``, a ``"pkg/mod.py"`` path handed to a subprocess);
* a changed non-Python file runs every test file that names its path or file name;
* a change under a ``RELATED_TESTS`` prefix runs that whole test directory (the CI tests scan every
  workflow without naming one).

Following imports transitively selects ~92% of the suite for any module, so selection stops at
direct references. Anything it can miss is caught by the full suite, which still runs for a PR
that moves the upstream base, for changes to shared test plumbing (``FULL_SUITE_TRIGGERS``), when
the selection is too large to be worth narrowing, and on Fork CI's weekly schedule.

    select_tests.py --base <sha> [--head HEAD] [--upstream upstream/main]
                    [--github-output PATH] [--files-out PATH]
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal, Mapping

REPO = Path(__file__).resolve().parents[2]

# A change here can alter every test's environment without any test importing it.
FULL_SUITE_TRIGGERS = (
    "pyproject.toml", "uv.lock", "pytest.ini", "setup.cfg", "pm/", "scripts/run_tests.sh",
    "scripts/run_tests_parallel.py", "scripts/run_tests/", "scripts/hermes-python",
    ".github/actions/",
)
# Tests that read a whole directory (globbing it) instead of naming the file they check.
RELATED_TESTS = {".github/workflows/": "tests/ci/", ".github/actionlint.yaml": "tests/ci/"}
# Past this many files a targeted run saves little over the sliced full suite.
TARGETED_LIMIT = 1500
FILES_PER_SLICE = 250
MAX_SLICES = 12
# Non-Python files are matched by file name too; shorter names ("a.md") match too much.
MIN_NAME_MATCH = 8

Mode = Literal["full", "targeted", "none"]


@dataclass(frozen=True)
class Plan:
    mode: Mode
    reason: str
    files: tuple[str, ...] = ()

    @property
    def slices(self) -> int:
        if self.mode == "full":
            return MAX_SLICES
        if self.mode == "none":
            return 0
        return min(MAX_SLICES, max(1, math.ceil(len(self.files) / FILES_PER_SLICE)))


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and name.startswith("test_") and name.endswith(".py")


def module_name(path: str) -> str | None:
    """``pkg/sub/mod.py`` -> ``pkg.sub.mod``; ``pkg/__init__.py`` -> ``pkg``."""
    if not path.endswith(".py"):
        return None
    dotted = path[:-3].replace("/", ".")
    return dotted.removesuffix(".__init__")


def imported_modules(source: str) -> set[str]:
    """Every dotted name an ``import`` in *source* could bind (``from a import b`` gives a, a.b)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _trigger(path: str) -> bool:
    return path.rsplit("/", 1)[-1] == "conftest.py" or any(
        path == t or (t.endswith("/") and path.startswith(t)) for t in FULL_SUITE_TRIGGERS)


def _mention_pattern(changed: str) -> re.Pattern[str] | None:
    """What a test's text must contain to reference *changed* without importing it."""
    module = module_name(changed)
    if module is not None:
        return re.compile(rf"(?<![\w.]){re.escape(module)}(?!\w)|{re.escape(changed)}")
    name = changed.rsplit("/", 1)[-1]
    if len(name) >= MIN_NAME_MATCH:
        return re.compile(re.escape(name))
    return re.compile(re.escape(changed))


def _references(changed: str, source: str, imports: set[str]) -> bool:
    module = module_name(changed)
    if module is not None and module in imports:
        return True
    pattern = _mention_pattern(changed)
    return bool(pattern and pattern.search(source))


def select(changed: Iterable[str], tests: Mapping[str, str], *, upstream_moved: bool) -> Plan:
    """The plan for a PR changing *changed*, given every test file's source (*tests*)."""
    changed = sorted(set(changed))
    if upstream_moved:
        return Plan("full", "the pull request moves the upstream base")
    triggers = [p for p in changed if _trigger(p)]
    if triggers:
        return Plan("full", f"shared test plumbing changed: {', '.join(triggers[:5])}")
    selected = {p for p in changed if is_test_file(p) and p in tests}
    for prefix, test_dir in RELATED_TESTS.items():
        if any(p.startswith(prefix) for p in changed):
            selected.update(t for t in tests if t.startswith(test_dir))
    others = [p for p in changed if not is_test_file(p)]
    if others:
        imports = {path: imported_modules(src) for path, src in tests.items()}
        for path, source in tests.items():
            if path not in selected and any(_references(c, source, imports[path]) for c in others):
                selected.add(path)
    if len(selected) > TARGETED_LIMIT:
        return Plan("full", f"{len(selected)} test files selected, more than {TARGETED_LIMIT}")
    if not selected:
        return Plan("none", "no test file references the changed files")
    return Plan("targeted", f"{len(selected)} test files reference the changed files", tuple(sorted(selected)))


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True, timeout=120).stdout


def changed_paths(base: str, head: str) -> list[str]:
    """Paths a PR adds, modifies, deletes or renames. ``--no-renames`` lists a rename as both of its
    paths, and needs no file contents, which CI's blobless checkout would have to download."""
    return _git("diff", "--name-only", "--no-renames", f"{base}...{head}").splitlines()


def upstream_moved(base: str, head: str, upstream: str | None) -> bool:
    if not upstream:
        return False
    return _git("merge-base", base, upstream).strip() != _git("merge-base", head, upstream).strip()


def test_sources() -> dict[str, str]:
    paths = [p for p in _git("ls-files", "tests").splitlines() if is_test_file(p)]
    return {p: (REPO / p).read_text(encoding="utf-8-sig", errors="replace") for p in paths}


def _write_outputs(plan: Plan, github_output: str | None, files_out: str | None) -> None:
    if files_out:
        Path(files_out).write_text("".join(f"{f}\n" for f in plan.files), encoding="utf-8")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as out:
            out.write(f"mode={plan.mode}\nreason={plan.reason}\ncount={plan.slices}\n")
            out.write(f"slices={json.dumps(list(range(1, plan.slices + 1)))}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="the commit the pull request targets")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--upstream", help="upstream branch; a PR that moves its merge-base runs the full suite")
    parser.add_argument("--github-output", help="append mode/reason/count/slices for GitHub Actions")
    parser.add_argument("--files-out", help="write the selected test files, one per line")
    args = parser.parse_args(argv)
    plan = select(changed_paths(args.base, args.head), test_sources(),
                  upstream_moved=upstream_moved(args.base, args.head, args.upstream))
    _write_outputs(plan, args.github_output, args.files_out)
    print(f"mode={plan.mode} slices={plan.slices} files={len(plan.files)}: {plan.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
