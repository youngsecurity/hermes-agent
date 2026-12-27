"""Fork contract: ``cron.script_symlink_allow_dirs`` lets a symlink inside ``scripts/`` run a
script kept elsewhere (a git checkout), and opens nothing else.

Upstream fences cron scripts to ``HERMES_HOME/scripts/``; its own symlink-escape test covers the
default, where the key is unset. These tests cover the opt-in.
"""

import hermes_yaml as yaml
import pytest

from cron.scheduler_script import _run_job_script

# Creating a symlink needs elevated privileges on Windows.
pytestmark = pytest.mark.platforms("posix")


@pytest.fixture
def allowlisted_home(tmp_path, monkeypatch):
    """A Hermes home whose config allowlists ``tmp_path/repo`` and nothing else."""
    home = tmp_path / ".hermes"
    (home / "scripts").mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "report.py").write_text('print("from the repo")\n', encoding="utf-8")
    (home / "config.yaml").write_text(
        yaml.safe_dump({"cron": {"script_symlink_allow_dirs": [str(repo)]}}), encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home, repo


def test_symlink_in_scripts_dir_runs_its_allowlisted_target(allowlisted_home):
    home, repo = allowlisted_home
    (home / "scripts" / "report.py").symlink_to(repo / "report.py")

    success, output = _run_job_script("report.py")

    assert success is True
    assert output == "from the repo"


def test_allowlist_opens_only_symlinks_that_sit_in_the_scripts_dir(allowlisted_home, tmp_path):
    home, repo = allowlisted_home
    elsewhere = tmp_path / "elsewhere.py"
    elsewhere.write_text('print("escaped")\n', encoding="utf-8")
    (home / "scripts" / "sneaky.py").symlink_to(elsewhere)

    refused = {
        "symlink to a directory that is not allowlisted": "sneaky.py",
        "allowlisted file named directly, with no link in scripts/": str(repo / "report.py"),
        "allowlisted file reached by traversal": "../../repo/report.py",
    }

    for case, script_path in refused.items():
        success, output = _run_job_script(script_path)
        assert success is False, case
        assert "outside the scripts directory" in output, case
