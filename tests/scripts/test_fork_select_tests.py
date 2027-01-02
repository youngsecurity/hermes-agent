"""Fork contract: Fork CI's test selection runs what a targeted change can reach, and falls back to
the full suite whenever narrowing could hide a break (``scripts/fork/select_tests.py``)."""

import json
import subprocess

import pytest

from scripts.fork import select_tests as sel

TESTS = {
    "tests/cron/test_script.py": "from cron.scheduler_script import _run_job_script\n",
    "tests/cron/test_patch_target.py": "def test(m):\n    m.setattr('cron.scheduler_script._sched', None)\n",
    "tests/cron/test_prefix_only.py": "import cron.scheduler\nX = 'cron.scheduler.load_config'\n",
    "tests/agent/test_unrelated.py": "import agent.anthropic_adapter\n",
    "tests/hermes_cli/test_reads_data.py": "PATH = 'hermes_cli/data/plugin_api.json'\n",
    "tests/ci/test_every_workflow.py": "WORKFLOWS = ROOT.glob('.github/workflows/*.yml')\n",
}


def test_a_changed_module_runs_the_tests_that_import_or_name_it_and_nothing_else():
    plan = sel.select(["cron/scheduler_script.py"], TESTS, upstream_moved=False)

    assert plan.mode == "targeted"
    assert plan.files == ("tests/cron/test_patch_target.py", "tests/cron/test_script.py")
    assert plan.slices == 1


def test_a_changed_test_file_runs_itself_and_a_changed_data_file_runs_its_readers():
    plan = sel.select(["tests/agent/test_unrelated.py", "hermes_cli/data/plugin_api.json"], TESTS,
                      upstream_moved=False)

    assert plan.files == ("tests/agent/test_unrelated.py", "tests/hermes_cli/test_reads_data.py")


@pytest.mark.parametrize("changed, upstream_moved", [
    (["cron/scheduler_script.py"], True),
    (["tests/conftest.py"], False),
    (["tests/cron/conftest.py"], False),
    (["uv.lock"], False),
    (["pm/lock.json"], False),
    (["scripts/run_tests_parallel.py"], False),
    ([".github/actions/setup-pm/action.yml"], False),
], ids=["upstream-sync", "root-conftest", "nested-conftest", "lockfile", "pm", "runner", "setup-action"])
def test_changes_that_can_reach_every_test_run_the_full_suite(changed, upstream_moved):
    plan = sel.select(changed, TESTS, upstream_moved=upstream_moved)

    assert (plan.mode, plan.slices) == ("full", sel.MAX_SLICES)


def test_a_selection_too_large_to_be_worth_narrowing_runs_the_full_suite(monkeypatch):
    monkeypatch.setattr(sel, "TARGETED_LIMIT", 1)

    assert sel.select(["cron/scheduler_script.py"], TESTS, upstream_moved=False).mode == "full"


def test_a_changed_workflow_runs_the_ci_tests_that_scan_every_workflow():
    plan = sel.select([".github/workflows/fork-ci.yml"], TESTS, upstream_moved=False)

    assert plan.files == ("tests/ci/test_every_workflow.py",)


def test_a_change_no_test_references_runs_no_tests():
    plan = sel.select(["README.md", "apps/docs/content/en/index.mdx"], TESTS, upstream_moved=False)

    assert (plan.mode, plan.files, plan.slices) == ("none", (), 0)


def test_a_large_targeted_selection_is_split_into_slices():
    many = {f"tests/cron/test_{i}.py": "import cron.scheduler_script\n" for i in range(sel.FILES_PER_SLICE + 1)}

    assert sel.select(["cron/scheduler_script.py"], many, upstream_moved=False).slices == 2


def test_cli_reads_the_pull_request_diff_and_writes_the_actions_outputs(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "cron").mkdir(parents=True)
    (repo / "tests" / "cron").mkdir(parents=True)
    (repo / "tests" / "cron" / "test_script.py").write_text("import cron.scheduler_script\n", encoding="utf-8")
    (repo / "tests" / "cron" / "test_other.py").write_text("import cron.jobs\n", encoding="utf-8")
    module = repo / "cron" / "scheduler_script.py"
    module.write_text("A = 1\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    module.write_text("A = 2\n", encoding="utf-8")
    git("commit", "-q", "-am", "change")
    monkeypatch.setattr(sel, "REPO", repo)
    output, files = tmp_path / "github_output", tmp_path / "files.txt"

    assert sel.main(["--base", "HEAD~1", "--github-output", str(output), "--files-out", str(files)]) == 0

    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    assert (values["mode"], values["count"], json.loads(values["slices"])) == ("targeted", "1", [1])
    assert files.read_text(encoding="utf-8") == "tests/cron/test_script.py\n"


def test_a_rename_counts_as_a_change_to_both_of_its_paths(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "old_name.py").write_text("A = 1\n" * 20, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("mv", "old_name.py", "new_name.py")
    git("commit", "-q", "-m", "rename")
    monkeypatch.setattr(sel, "REPO", repo)

    assert sorted(sel.changed_paths("HEAD~1", "HEAD")) == ["new_name.py", "old_name.py"]
