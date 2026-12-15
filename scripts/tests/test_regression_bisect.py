"""regression_bisect: culprit commit per failing case, only failing cases re-run. Fake runner, temp git repo."""
import importlib.util
import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "learnings-lane" / "regression_bisect.py"
spec = importlib.util.spec_from_file_location("regression_bisect", SRC)
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)


def make_repo(tmp_path, n=6):
    def g(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()
    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    shas = []
    for i in range(n):
        (tmp_path / "f.txt").write_text(str(i))
        g("add", ".")
        g("commit", "-q", "-m", f"commit {i}")
        shas.append(g("rev-parse", "HEAD"))
    return shas


def test_failure_from_third_of_five_commits_is_named(tmp_path):
    shas = make_repo(tmp_path)  # shas[0] is the last good run
    five = shas[1:]
    calls = []

    def runner(sha, cases):
        calls.append((sha, list(cases)))
        return {"case-a"} if five.index(sha) >= 2 else set()

    blame = rb.pinpoint(rb.commits_since(tmp_path, shas[0]), ["case-a"], runner)
    assert blame["case-a"] == (five[2], "commit 3")
    assert "first broken by " + five[2][:10] + " commit 3" in rb.alert_text("sk", blame)
    assert [c[0] for c in calls] == [five[4], five[2], five[1]]


def test_each_case_blamed_and_probes_only_unresolved_cases(tmp_path):
    shas = make_repo(tmp_path)
    five = shas[1:]
    breaks = {"a": 1, "b": 3, "c": 99}
    calls = []

    def runner(sha, cases):
        calls.append(list(cases))
        i = five.index(sha)
        return {c for c in cases if i >= breaks[c]}

    blame = rb.pinpoint(rb.commits_since(tmp_path, shas[0]), ["a", "b", "c"], runner)
    assert blame["a"][0] == five[1] and blame["b"][0] == five[3] and blame["c"] is None
    assert calls[0] == ["a", "b", "c"]
    assert all("c" not in call for call in calls[1:])


def test_runner_calls_are_logarithmic(tmp_path):
    shas = make_repo(tmp_path, n=65)
    commits = rb.commits_since(tmp_path, shas[0])
    order = [c[0] for c in commits]
    calls = []

    def runner(sha, cases):
        calls.append(sha)
        return set(cases) if order.index(sha) >= 40 else set()

    blame = rb.pinpoint(commits, ["a"], runner)
    assert blame["a"][0] == order[40]
    assert len(calls) <= 1 + 7


def test_paths_restricts_commits(tmp_path):
    shas = make_repo(tmp_path, n=3)
    (tmp_path / "other.txt").write_text("x")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "other"], cwd=tmp_path, check=True)
    assert len(rb.commits_since(tmp_path, shas[0])) == 3
    subjects = [s for _, s in rb.commits_since(tmp_path, shas[0], paths=["f.txt"])]
    assert subjects == ["commit 1", "commit 2"]


def test_not_reproduced(tmp_path):
    shas = make_repo(tmp_path)
    blame = rb.pinpoint(rb.commits_since(tmp_path, shas[0]), ["a"], lambda s, c: set())
    assert blame == {"a": None}
    assert "no commit in range" in rb.alert_text("sk", blame)


def test_crashing_runner_exits_nonzero_with_stderr(tmp_path, capsys):
    shas = make_repo(tmp_path)
    runner = tmp_path / "run.sh"
    runner.write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    runner.chmod(0o755)
    rc = rb.main(["sk", "--good", shas[0], "--cases", "a", "--runner", str(runner), "--repo", str(tmp_path)])
    cap = capsys.readouterr()
    assert rc == 2
    assert "runner exited 3" in cap.err and "boom" in cap.err
    assert "no commit in range" not in cap.out
