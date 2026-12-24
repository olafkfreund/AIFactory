"""#2380: a command-line merge must not lose work that is in the checkout.

Every test compares the whole checkout before and after: files (ignored ones
too) with modes and link targets, index entries, stash ids, current branch and
a pending merge.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "apps" / "backend"))

import core.workspace.merge as ws_merge  # noqa: E402
from core import worktree as core_worktree  # noqa: E402
from core.workspace.models import ParallelMergeResult  # noqa: E402
from worktree import WorktreeManager  # noqa: E402

SPEC = "001-feature"
BRANCH = f"aifactory/{SPEC}"
ENTRIES = ["worktree", "existing"]


@pytest.fixture(autouse=True)
def _isolated_git(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_CONFIG_GLOBAL", "GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)


def _git(cwd, *args, check=True):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=check
    ).stdout


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _commit(root: Path, message: str, **files: str) -> None:
    for name, text in files.items():
        _write(root, name, text)
    _git(root, "add", "--", *files)
    _git(root, "commit", "-qm", message)


def _repo(tmp_path: Path, **files: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test User")
    _commit(
        repo,
        "init",
        **{
            "app.txt": "one\n",
            "other.txt": "other\n",
            "gone.txt": "gone\n",
            ".gitignore": "*.log\n.aifactory/\n",
            **files,
        },
    )
    return repo


def _task(repo: Path, delete=(), **files: str) -> Path:
    """A task branch in its own worktree, committing exactly these changes."""
    info = WorktreeManager(repo, base_branch="main").create_worktree(SPEC)
    wt = Path(info.path)
    for name, text in files.items():
        _write(wt, name, text)
    if files:
        _git(wt, "--literal-pathspecs", "add", "-f", "--", *files)
    if delete:
        _git(wt, "rm", "-q", "--", *delete)
    _git(wt, "commit", "-qm", "task")
    return wt


def _standard(tmp_path: Path) -> Path:
    repo = _repo(tmp_path)
    _task(repo, **{"app.txt": "task\n", "new.txt": "new\n"})
    return repo


def snapshot(repo: Path) -> dict:
    files = {}
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in {".git", ".aifactory", ".worktrees"}]
        for name in names + [d for d in dirs if (Path(root) / d).is_symlink()]:
            path = Path(root) / name
            rel = str(path.relative_to(repo))
            if path.is_symlink():
                files[rel] = ("link", os.readlink(path))
            else:
                files[rel] = (path.read_bytes(), path.stat().st_mode)
    merge_head = repo / ".git" / "MERGE_HEAD"
    return {
        "files": files,
        "index": _git(repo, "ls-files", "-s", "-t"),
        "stash": _git(repo, "stash", "list", "--format=%H"),
        "branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "merge_head": merge_head.read_text() if merge_head.exists() else None,
    }


def _merge(repo: Path, entry: str, no_commit: bool = False, base: str = "main") -> bool:
    if entry == "existing":
        return ws_merge.merge_existing_build(repo, SPEC, no_commit=no_commit)
    return WorktreeManager(repo, base_branch=base).merge_worktree(
        SPEC, delete_after=False, no_commit=no_commit
    )


def _refused(repo: Path, entry: str, **kwargs) -> None:
    before = snapshot(repo)
    assert _merge(repo, entry, **kwargs) is False
    assert snapshot(repo) == before


def _assert_merged_keeping(
    repo: Path, before: dict, brought: set[str], no_commit: bool = False
) -> None:
    after = snapshot(repo)
    assert (after["merge_head"] is not None) is no_commit
    staged = _git(repo, "diff", "--cached", "--name-only", "-z").split("\0")
    assert set(filter(None, staged)) == (brought if no_commit else set())
    assert after["stash"] == before["stash"]
    assert after["branch"] == before["branch"]
    for name in set(before["files"]) | set(after["files"]):
        if name not in brought:
            assert after["files"].get(name) == before["files"].get(name), name
    assert (repo / "new.txt").read_text() == "new\n"


# --- the states a checkout can be in ----------------------------------------


def _unstaged(repo, name):
    _write(repo, name, "mine\n")


def _staged(repo, name):
    _write(repo, name, "mine\n")
    _git(repo, "add", "--", name)


def _deleted(repo, name):
    (repo / name).unlink()


def _mode(repo, name):
    (repo / name).chmod(0o755)


def _renamed(repo, name):
    _git(repo, "mv", "--", name, "moved.txt")


STATES = {
    # name: (make, path when unrelated, path when overlapping, kept by a merge)
    "unstaged": (_unstaged, "other.txt", "app.txt", True),
    "staged": (_staged, "other.txt", "app.txt", False),
    "untracked": (_unstaged, "scratch.txt", "new.txt", True),
    "factory-file": (_unstaged, ".aifactory-security.json", "new.txt", True),
    "ignored-unrelated": (_unstaged, "debug.log", "new.txt", True),
    "deleted": (_deleted, "gone.txt", "app.txt", True),
    "mode": (_mode, "other.txt", "app.txt", True),
    "renamed": (_renamed, "other.txt", "app.txt", False),
}


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("no_commit", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_unrelated_work_is_kept(tmp_path, state, no_commit, entry):
    repo = _standard(tmp_path)
    make, unrelated, _overlapping, survives_merge = STATES[state]
    make(repo, unrelated)
    if not survives_merge:  # git needs a clean index for this merge
        _refused(repo, entry, no_commit=no_commit)
        return
    before = snapshot(repo)
    assert _merge(repo, entry, no_commit=no_commit) is True
    _assert_merged_keeping(repo, before, {"app.txt", "new.txt"}, no_commit)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("no_commit", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_overlapping_work_is_refused(tmp_path, capsys, state, no_commit, entry):
    repo = _standard(tmp_path)
    make, _unrelated, overlapping, _ = STATES[state]
    make(repo, overlapping)
    _refused(repo, entry, no_commit=no_commit)
    out = capsys.readouterr().out
    assert overlapping in out
    assert out.count("then run the merge again") == 1, "refused once, not retried"


@pytest.mark.parametrize("entry", ENTRIES)
def test_conflict_keeps_work_and_names_the_file(tmp_path, capsys, entry, monkeypatch):
    repo = _standard(tmp_path)
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _write(repo, "other.txt", "mine\n")
    before = snapshot(repo)
    manager = WorktreeManager(repo, base_branch="main")
    assert manager.merge_worktree(SPEC, delete_after=True) is False
    assert snapshot(repo) == before
    assert "Merge conflict in app.txt" in capsys.readouterr().out
    assert manager.worktree_exists(SPEC)
    assert _git(repo, "branch", "--list", BRANCH)


def test_refusal_keeps_branch_and_worktree(tmp_path):
    repo = _standard(tmp_path)
    _write(repo, "app.txt", "mine\n")
    manager = WorktreeManager(repo, base_branch="main")
    assert manager.merge_worktree(SPEC, delete_after=True) is False
    assert manager.worktree_exists(SPEC)
    assert _git(repo, "branch", "--list", BRANCH)


def test_configured_no_commit_still_commits_before_delete(tmp_path):
    repo = _standard(tmp_path)
    _git(repo, "config", "branch.main.mergeoptions", "--no-commit")
    manager = WorktreeManager(repo, base_branch="main")
    assert manager.merge_worktree(SPEC, delete_after=True) is True
    assert _git(repo, "log", "--merges", "--oneline")
    assert not (repo / ".git" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("entry", ENTRIES)
def test_autostash_config_does_not_stash(tmp_path, entry):
    repo = _standard(tmp_path)
    _git(repo, "config", "merge.autostash", "true")
    _write(repo, "app.txt", "mine\n")
    _refused(repo, entry)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("resolved", [True, False])
def test_merge_in_progress_is_left_alone(tmp_path, capsys, resolved, entry):
    repo = _standard(tmp_path)
    _git(repo, "checkout", "-qb", "theirs")
    _commit(repo, "theirs", **{"other.txt": "theirs\n"})
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "ours", **{"other.txt": "ours\n"})
    _git(repo, "merge", "theirs", check=False)
    if resolved:
        _write(repo, "other.txt", "resolved\n")
        _git(repo, "add", "other.txt")
    _refused(repo, entry)
    assert "already in progress" in capsys.readouterr().out


def test_failed_checkout_keeps_work(tmp_path, capsys):
    repo = _standard(tmp_path)
    _git(repo, "checkout", "-qb", "release")
    _commit(repo, "release file", **{"release.txt": "release\n"})
    _git(repo, "checkout", "-q", "main")
    _write(repo, "release.txt", "mine\n")
    _refused(repo, "worktree", base="release")
    assert "release.txt" in capsys.readouterr().out


def test_locally_deleted_file_is_not_restored_by_the_switch(tmp_path, capsys):
    repo = _standard(tmp_path)
    _git(repo, "checkout", "-qb", "release")
    _commit(repo, "release version", **{"gone.txt": "release\n"})
    _git(repo, "checkout", "-q", "main")
    (repo / "gone.txt").unlink()
    _refused(repo, "worktree", base="release")
    assert "gone.txt" in capsys.readouterr().out


def test_staged_edit_is_not_absorbed_by_the_switch(tmp_path, capsys):
    repo = _standard(tmp_path)
    _git(repo, "checkout", "-qb", "release")
    _commit(repo, "release version", **{"other.txt": "release\n"})
    _git(repo, "checkout", "-q", "main")
    _write(repo, "other.txt", "release\n")
    _git(repo, "add", "other.txt")
    _refused(repo, "worktree", base="release")
    assert "other.txt" in capsys.readouterr().out


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_hidden_edit_on_a_touched_file_is_kept(tmp_path, capsys, flag, entry):
    repo = _standard(tmp_path)
    _git(repo, "update-index", flag, "app.txt")
    _write(repo, "app.txt", "mine\n")
    _refused(repo, entry)
    assert "app.txt" in capsys.readouterr().out


@pytest.mark.parametrize("delete", [False, True])
def test_assume_unchanged_work_elsewhere_survives_a_refusal(tmp_path, delete):
    """git restores its saved state after a refused merge, and that resets it."""
    repo = _standard(tmp_path)
    _git(repo, "update-index", "--assume-unchanged", "other.txt")
    if delete:
        (repo / "other.txt").unlink()
    else:
        _write(repo, "other.txt", "mine\n")
    _write(repo, "app.txt", "mine\n")
    _refused(repo, "worktree")


def test_unchanged_flagged_files_do_not_block(tmp_path):
    repo = _standard(tmp_path)
    _git(repo, "update-index", "--assume-unchanged", "other.txt")
    _git(repo, "update-index", "--skip-worktree", "gone.txt")
    before = snapshot(repo)
    assert _merge(repo, "worktree") is True
    _assert_merged_keeping(repo, before, {"app.txt", "new.txt"})


@pytest.mark.parametrize("edited", [False, True])
def test_assume_unchanged_name_that_is_not_utf8(tmp_path, capfd, edited):
    name = os.fsdecode(b"caf\xe9.txt")
    repo = _repo(tmp_path, **{name: "latin-1\n"})
    _task(repo, **{"app.txt": "task\n", "new.txt": "new\n"})
    _git(repo, "update-index", "--assume-unchanged", "--", name)
    if edited:
        _write(repo, name, "mine\n")
        _refused(repo, "worktree")
        assert "caf?.txt" in capfd.readouterr().out
        return
    before = snapshot(repo)
    assert _merge(repo, "worktree") is True
    _assert_merged_keeping(repo, before, {"app.txt", "new.txt"})


def test_merge_without_files_to_protect_needs_no_preview(tmp_path, monkeypatch):
    repo = _standard(tmp_path)
    run = WorktreeManager._run_git

    def old_git(self, args, *rest, **kwargs):
        assert "merge-tree" not in args
        return run(self, args, *rest, **kwargs)

    monkeypatch.setattr(WorktreeManager, "_run_git", old_git)
    assert _merge(repo, "worktree") is True


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("state", ["deleted", "assume-unchanged"])
def test_file_renamed_on_the_base_side_is_covered(tmp_path, capsys, state, entry):
    """The merge writes the new name, which the task's own diff does not list."""
    body = "".join(f"line {n}\n" for n in range(30))
    repo = _repo(tmp_path, **{"long.txt": body})
    _task(repo, **{"long.txt": body + "task\n"})
    _git(repo, "mv", "long.txt", "renamed.txt")
    _git(repo, "commit", "-qm", "rename")
    if state == "deleted":
        (repo / "renamed.txt").unlink()
    else:
        _git(repo, "update-index", "--assume-unchanged", "renamed.txt")
        _write(repo, "renamed.txt", body + "mine\n")
    manager = WorktreeManager(repo, base_branch="main")
    before = snapshot(repo)
    assert manager.merge_worktree(SPEC) is False
    assert snapshot(repo) == before
    assert "renamed.txt" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["checkout", "merge"])
def test_interrupt_leaves_work_in_place(tmp_path, monkeypatch, step):
    repo = _standard(tmp_path)
    _write(repo, "other.txt", "mine\n")
    _write(repo, "scratch.txt", "mine\n")
    manager = WorktreeManager(repo, base_branch="main")
    run_git = manager._run_git

    def interrupted(args, *rest, **kwargs):
        if step in args:
            raise KeyboardInterrupt
        return run_git(args, *rest, **kwargs)

    monkeypatch.setattr(manager, "_run_git", interrupted)
    before = snapshot(repo)
    with pytest.raises(KeyboardInterrupt):
        manager.merge_worktree(SPEC)
    assert snapshot(repo) == before


def test_gitignore_refusal_says_committing_is_enough(tmp_path, capsys):
    repo = _repo(tmp_path)
    _task(repo, **{".gitignore": "*.log\n.aifactory/\nbuild/\n"})
    _write(repo, ".gitignore", "*.log\n.aifactory/\nmine/\n")
    _refused(repo, "worktree")
    assert (
        "For .gitignore, committing it is enough to continue" in capsys.readouterr().out
    )


def test_staged_factory_file_stays_staged_when_nothing_merges(tmp_path):
    repo = _standard(tmp_path)
    assert _merge(repo, "worktree") is True
    _write(repo, "sub/.aifactory/note.txt", "mine\n")
    _git(repo, "add", "-f", "sub/.aifactory/note.txt")
    before = snapshot(repo)
    assert _merge(repo, "worktree", no_commit=True) is True
    assert snapshot(repo) == before


def test_smart_merge_preview_does_not_report_success_without_merging(tmp_path):
    from merge import MergeOrchestrator

    repo = _repo(tmp_path, **{"mod.py": "x = 1\n"})
    _task(repo, **{"mod.py": "import os\n\nx = 1\n\n\ndef added():\n    return os\n"})
    MergeOrchestrator(repo, enable_ai=False).evolution_tracker.capture_baselines(
        SPEC, [repo / "mod.py"]
    )
    assert ws_merge.merge_existing_build(repo, SPEC) is True
    assert "def added" in (repo / "mod.py").read_text()


# --- AI conflict resolution --------------------------------------------------


def _diverged(tmp_path: Path, **extra: str) -> Path:
    """app.txt conflicts; other.txt changed, new.txt added, gone.txt deleted."""
    repo = _repo(tmp_path, **extra)
    _task(
        repo,
        delete=("gone.txt",),
        **{"app.txt": "task\n", "other.txt": "task\n", "new.txt": "new\n"},
    )
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    return repo


def _stub_ai(monkeypatch, during=None):
    async def resolve(tasks, **_kwargs):
        if during:
            during()
        return [
            ParallelMergeResult(
                file_path=task.file_path, merged_content="merged\n", success=True
            )
            for task in tasks
        ]

    monkeypatch.setattr(ws_merge, "_run_parallel_merges", resolve)


@pytest.mark.parametrize(
    "name", ["app.txt", "other.txt", "new.txt", "gone.txt"], ids=str
)
def test_ai_path_refuses_before_writing(tmp_path, monkeypatch, capsys, name):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    _write(repo, name, "mine\n")
    _refused(repo, "existing")
    out = capsys.readouterr().out
    assert name in out
    assert "then run the merge again" in out


@pytest.mark.parametrize("state", ["deleted", "staged"])
def test_ai_path_refuses_other_states(tmp_path, monkeypatch, state):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    STATES[state][0](repo, "other.txt")
    _refused(repo, "existing")


def test_ai_path_refuses_during_a_merge(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    head = _git(repo, "rev-parse", "HEAD")
    (repo / ".git" / "MERGE_HEAD").write_text(head)
    _refused(repo, "existing")


def test_ai_path_keeps_unrelated_work(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    _write(repo, "scratch.txt", "mine\n")
    assert _merge(repo, "existing") is True
    assert (repo / "scratch.txt").read_text() == "mine\n"
    assert (repo / "app.txt").read_text() == "merged\n"
    assert (repo / "new.txt").read_text() == "new\n"
    assert not (repo / "gone.txt").exists()
    assert "scratch.txt" not in _git(repo, "diff", "--cached", "--name-only")


def test_ai_path_merges_beside_a_name_that_is_not_utf8(tmp_path, monkeypatch):
    """git -z prints raw bytes; one such name must not block every other path."""
    repo = _diverged(tmp_path, **{os.fsdecode(b"caf\xe9.txt"): "latin-1\n"})
    _stub_ai(monkeypatch)
    assert _merge(repo, "existing") is True
    assert (repo / "new.txt").read_text() == "new\n"
    assert (repo / "app.txt").read_text() == "merged\n"


@pytest.mark.parametrize("name", ["app.txt", "other.txt"])
def test_ai_path_keeps_an_edit_made_while_it_runs(tmp_path, monkeypatch, capsys, name):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch, during=lambda: _write(repo, name, "mine\n"))
    assert _merge(repo, "existing") is False
    assert (repo / name).read_text() == "mine\n"
    assert f"{name}: changed locally while merging" in capsys.readouterr().out


def test_ai_path_does_not_write_through_a_symlink(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / "link.txt").symlink_to("other.txt")
    _git(repo, "add", "link.txt")
    _git(repo, "commit", "-qm", "link")
    info = WorktreeManager(repo, base_branch="main").create_worktree(SPEC)
    wt = Path(info.path)
    (wt / "link.txt").unlink()
    _commit(wt, "task", **{"link.txt": "task\n", "app.txt": "task\n"})
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)
    _write(repo, "other.txt", "mine\n")
    _refused(repo, "existing")


def test_ai_path_does_not_write_a_hard_linked_file(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    os.link(repo / "other.txt", tmp_path / "shared.txt")
    _refused(repo, "existing")
    assert (tmp_path / "shared.txt").read_text() == "other\n"


def test_ai_path_does_not_write_an_assume_unchanged_file(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    _git(repo, "update-index", "--assume-unchanged", "other.txt")
    _write(repo, "other.txt", "mine\n")
    _refused(repo, "existing")


def test_ai_path_works_in_a_checkout_reached_through_a_symlink(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    (tmp_path / "link").symlink_to(repo)
    assert _merge(tmp_path / "link", "existing") is True
    assert (repo / "app.txt").read_text() == "merged\n"


def test_ai_path_stages_paths_literally(tmp_path, monkeypatch):
    repo = _repo(tmp_path, **{"a.txt": "a\n"})
    _task(repo, **{"app.txt": "task\n", "*.txt": "glob\n"})
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)
    _write(repo, "a.txt", "mine\n")
    assert _merge(repo, "existing") is True
    staged = _git(repo, "diff", "--cached", "--name-only").splitlines()
    assert sorted(staged) == ["*.txt", "app.txt"]


def test_ai_path_refuses_a_new_file_under_a_file(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _task(repo, **{"app.txt": "task\n", "assets/icon.svg": "task\n"})
    _commit(repo, "main moves", **{"app.txt": "main\n"})
    _stub_ai(monkeypatch)
    _write(repo, "assets", "mine\n")
    _refused(repo, "existing")


def test_ai_path_reports_a_new_file_it_could_not_copy(tmp_path, monkeypatch):
    repo = _diverged(tmp_path)
    _stub_ai(monkeypatch)
    (repo / "new.txt").mkdir()  # empty, so git status does not list it
    assert _merge(repo, "existing") is False


# --- parallel waves ----------------------------------------------------------


def _build_and_child(tmp_path: Path, tracked: bool, before_child=None):
    repo = _repo(tmp_path) if tracked else _untracked_ignore_repo(tmp_path)
    build = Path(
        WorktreeManager(repo, base_branch="main").create_worktree("001-build").path
    )
    if before_child:
        before_child(build)
    waves = WorktreeManager(build, base_branch="aifactory/001-build")
    child = Path(waves.create_worktree("001-build-s1").path)
    _write(child, "child.txt", "child\n")
    _git(child, "add", "-A", "--", ".gitignore", "child.txt")
    _git(child, "commit", "-qm", "child")
    return build, waves


def _untracked_ignore_repo(tmp_path: Path) -> Path:
    repo = _repo(tmp_path)
    _git(repo, "rm", "-q", ".gitignore")
    _git(repo, "commit", "-qm", "no gitignore")
    return repo


@pytest.mark.parametrize("tracked", [True, False])
def test_parallel_child_merges_after_the_factory_block_is_committed(tmp_path, tracked):
    build, waves = _build_and_child(
        tmp_path, tracked, core_worktree.commit_artifact_gitignore
    )
    assert waves.merge_worktree("001-build-s1", True, False) is True
    assert (build / "child.txt").read_text() == "child\n"
    assert _git(build, "status", "--porcelain") == ""


@pytest.mark.parametrize("config", [None, "core.autocrlf"])
def test_parallel_child_merges_with_a_crlf_gitignore(tmp_path, config):
    """CRLF in the committed blob, or only in the checkout (line-ending conversion)."""
    repo = _repo(tmp_path)
    if config:
        _git(repo, "config", config, "true")
        (repo / ".gitignore").unlink()
        _git(repo, "checkout", "--", ".gitignore")
    else:
        (repo / ".gitignore").write_bytes(b"*.log\r\n.aifactory/\r\n")
        _git(repo, "commit", "-qam", "crlf")
    assert b"\r\n" in (repo / ".gitignore").read_bytes()
    build = Path(
        WorktreeManager(repo, base_branch="main").create_worktree("001-build").path
    )
    core_worktree.commit_artifact_gitignore(build)
    assert _git(build, "status", "--porcelain") == ""
    waves = WorktreeManager(build, base_branch="aifactory/001-build")
    child = Path(waves.create_worktree("001-build-s1").path)
    _commit(child, "child", **{"child.txt": "child\n"})
    assert waves.merge_worktree("001-build-s1", True, False) is True
    assert (build / "child.txt").read_text() == "child\n"
    assert _git(build, "status", "--porcelain") == ""


def test_factory_block_alone_is_committed(tmp_path):
    repo = _repo(tmp_path)
    build = Path(
        WorktreeManager(repo, base_branch="main").create_worktree("001-build").path
    )
    _write(build, "scratch.txt", "mine\n")
    core_worktree.commit_artifact_gitignore(build)
    assert _git(build, "show", "--name-only", "--format=", "HEAD") == ".gitignore\n"
    assert _git(build, "status", "--porcelain") == "?? scratch.txt\n"


@pytest.mark.parametrize("state", ["edit", "edited-head", "staged-elsewhere", "mode"])
def test_factory_block_is_not_committed_over_other_work(tmp_path, state):
    repo = _repo(tmp_path)
    build = Path(
        WorktreeManager(repo, base_branch="main").create_worktree("001-build").path
    )
    text = (build / ".gitignore").read_text()
    if state == "edit":
        _write(build, ".gitignore", text + "mine/\n")
    elif state == "edited-head":
        _write(build, ".gitignore", text.replace("*.log", "*.tmp"))
    elif state == "mode":
        (build / ".gitignore").chmod(0o755)
    else:
        _write(build, "other.txt", "mine\n")
        _git(build, "add", "other.txt")
    before = (snapshot(build)["files"], _git(build, "rev-parse", "HEAD"))
    core_worktree.commit_artifact_gitignore(build)
    assert (snapshot(build)["files"], _git(build, "rev-parse", "HEAD")) == before


# --- files git does not track are in the way (#2381) ------------------------


def _ignored_file(repo):
    _write(repo, "new.log", "mine\n")
    return "new.log"


def _untracked_file(repo):
    _write(repo, "new.txt", "mine\n")
    return "new.txt"


def _directory_for_a_file(repo):
    _write(repo, "place/mine.log", "mine\n")
    return "place/mine.log"


def _file_for_a_directory(repo):
    _write(repo, "deep.log", "mine\n")
    return "deep.log"


def _link_for_a_directory(repo):
    (repo / "deep.log").symlink_to("elsewhere")
    return "deep.log"


BLOCKERS = [
    _ignored_file,
    _untracked_file,
    _directory_for_a_file,
    _file_for_a_directory,
    _link_for_a_directory,
]


def _adds_ignored(tmp_path: Path, diverged: bool) -> Path:
    repo = _repo(tmp_path)
    added = ["new.txt", "new.log", "place", "deep.log/file.txt"]
    _task(repo, **dict.fromkeys(added, "task\n"))
    if diverged:
        _commit(repo, "main moves", **{"main.txt": "main\n"})
    return repo


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("diverged", [False, True])
@pytest.mark.parametrize("block", BLOCKERS)
def test_a_file_in_the_way_is_kept(tmp_path, capsys, block, diverged, entry):
    repo = _adds_ignored(tmp_path, diverged)
    name = block(repo)
    _refused(repo, entry)
    assert name in capsys.readouterr().out


def test_tracked_files_and_unrelated_ignored_files_do_not_block(tmp_path):
    repo = _repo(tmp_path, **{"dir/a.txt": "a\n"})
    _task(repo, delete=["dir/a.txt"], **{"dir/b.log": "task\n", "new.txt": "new\n"})
    _write(repo, "debug.log", "mine\n")
    _write(repo, "dir/c.log", "mine\n")
    assert _merge(repo, "worktree")
    assert (repo / "debug.log").read_text() == "mine\n"
    assert (repo / "dir/c.log").read_text() == "mine\n"


def test_a_branch_switch_keeps_an_ignored_file(tmp_path):
    repo = _standard(tmp_path)
    _git(repo, "branch", "elsewhere")
    _write(repo, "only-main.log", "main\n")
    _git(repo, "add", "-f", "only-main.log")
    _git(repo, "commit", "-qm", "main adds a log")
    _git(repo, "switch", "-q", "elsewhere")
    _write(repo, "only-main.log", "mine\n")
    _refused(repo, "worktree")


def test_a_carriage_return_in_a_name_is_not_read_as_a_newline(tmp_path):
    repo = _repo(tmp_path)
    name = "a\rb.log"
    _task(repo, **{name: "task\n"})
    _write(repo, name, "mine\n")
    _refused(repo, "worktree")
