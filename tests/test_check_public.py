import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_public.py"
spec = importlib.util.spec_from_file_location("check_public", SCRIPT)
check_public = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_public)

NOREPLY = "1+fake@users.noreply.github.com"
# Built at runtime so this file itself passes the public tree check.
HOME_PATH = "/" + "home/someone/x"
MAC_PATH = "/" + "Users/someone/secret"
EMAIL = "fake.person" + "@" + "example.com"


def git(repo, *args, email=NOREPLY):
    # Keep the inherited environment (PATH, HOME): macOS's /usr/bin/git is a shim that needs it.
    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Fake",
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": "Fake",
        "GIT_COMMITTER_EMAIL": email,
        "GIT_CONFIG_GLOBAL": str(repo / ".no-global-config"),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=environment)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def commit(repo, files, *, email=NOREPLY, message="Fake change"):
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", *files)
    git(repo, "commit", "-q", "-m", message, email=email)


def test_clean_tree_and_history_pass(repo, capsys):
    commit(repo, {"README.md": "See ~/.config/agent-hud and noreply@anthropic.com\n"})
    assert check_public.main([]) == 0
    assert check_public.main(["--commits", "main"]) == 0


def test_tree_rejects_private_docs_home_paths_emails_and_custom_patterns(repo, capsys):
    commit(
        repo,
        {
            "PROJECT_STATE.md": "fake\n",
            "notes.txt": f"path {HOME_PATH}\nmail {EMAIL}\nfake-host-name\n",
        },
    )
    patterns = repo / "patterns.txt"
    patterns.write_text("# private\nFAKE-HOST-NAME\n", encoding="utf-8")
    assert check_public.main(["--patterns", str(patterns)]) == 1
    err = capsys.readouterr().err
    assert "PROJECT_STATE.md: private tracking document" in err
    assert "notes.txt:1: home path" in err
    assert "notes.txt:2: email address" in err
    assert "notes.txt:3: private pattern 2" in err
    # Findings name the place, never the matched private text.
    assert "someone" not in err and "fake.person" not in err


def test_history_rejects_old_blobs_messages_and_identities(repo, capsys):
    commit(repo, {"a.txt": MAC_PATH + "\n"}, email=EMAIL)
    commit(repo, {"a.txt": "clean\n"}, message=f"Mention {EMAIL}")
    assert check_public.main([]) == 0
    assert check_public.main(["--commits", "main"]) == 1
    err = capsys.readouterr().err
    assert "author email is not a noreply address" in err
    assert "a.txt:1: home path" in err
    assert "message:1: email address" in err


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights on Windows")
def test_tree_mode_reads_committed_objects_symlinks_and_names(repo, capsys):
    commit(repo, {"a.txt": "clean\n"})
    (repo / "link").symlink_to(HOME_PATH)
    git(repo, "add", "link")
    git(repo, "commit", "-q", "-m", "Add link")
    (repo / "b.txt").write_text(MAC_PATH, encoding="utf-8")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-q", "-m", "Add b")
    (repo / "b.txt").write_text("clean in the working copy only\n", encoding="utf-8")
    commit(repo, {"notes-" + EMAIL.replace("@", "@") + ".txt": "x\n"})
    assert check_public.main([]) == 1
    err = capsys.readouterr().err
    assert "link:1: home path" in err
    assert "b.txt:1: home path" in err
    assert "email address (file name)" in err


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("/" + "home/alice", "home path"),
        ("/" + "home/Alice/private", "home path"),
        ("C:" + "\\\\Users\\\\alice", "home path"),
        ("person" + "@example.md", "email address"),
        ("c:" + "\\users\\FakePerson\\private.txt", "home path"),
        ("/" + "Users/Élodie/private.txt", "home path"),
        ("worker@alice" + "@example.com.service", "email address"),
        ("ok: run@2x.png, backup@daily.service and getty@tty1.service", None),
    ],
)
def test_generic_patterns(text, problem):
    found = check_public._findings("f", text.encode(), check_public.GENERIC)
    assert found == ([f"f:1: {problem}"] if problem else [])


def test_history_checks_author_names(repo, capsys):
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "y"],
        cwd=repo,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": EMAIL,
            "GIT_AUTHOR_EMAIL": NOREPLY,
            "GIT_COMMITTER_NAME": "Fake",
            "GIT_COMMITTER_EMAIL": NOREPLY,
            "GIT_CONFIG_GLOBAL": str(repo / ".no-global-config"),
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )
    assert check_public.main(["--commits", "main"]) == 1
    assert "author name:1: email address" in capsys.readouterr().err
