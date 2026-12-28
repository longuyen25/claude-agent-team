#!/usr/bin/env python3
"""TaskCompleted hook (and SubagentStop for the lead): no "done" without passing tests.

A project opts in with .claude/done-gate.json:

    {
      "test_command": ["python3", "-m", "unittest", "discover", "-s", "tests"],
      "timeout_seconds": 60,
      "require": [{"source": "pipeline/*.py", "test": "tests/test_{stem}.py"}]
    }

If any changed file matches a "source" pattern, its test file must exist and contain a
test, and test_command must pass. Work that changed no such file is not held up, so
investigations can finish. If git cannot say what changed, every matching file counts.

Two kinds of bad input, two answers:
- The hook's own input is unreadable: fails OPEN with a warning. The agent cannot repair
  it, so blocking would only trap the session, and CI still runs the same tests.
- The project's gate cannot be satisfied (broken or edited settings, missing test, test
  command missing or too slow): fails CLOSED. That is fixable, and "could not check" must
  not read as "passed".
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SETTINGS = ".claude/done-gate.json"
LOOKS_LIKE_A_TEST = re.compile(r"\bdef test|\b(it|test)\s*\(")
MAX_SECONDS = 280      # below the hook timeout in hooks.json, so a slow run blocks


class NotDone(Exception):
    pass


def git(folder, *args):
    run = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=20)
    if run.returncode:
        raise OSError(run.stderr)
    return run.stdout


def changes(folder):
    """Return {path relative to folder: git status code}, or None if git cannot say."""
    try:
        listing = git(folder, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--", ".")
        prefix = git(folder, "rev-parse", "--show-prefix").strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {entry[3 + len(prefix):]: entry[:2] for entry in listing.split("\0") if entry}


def find_project(folder):
    for candidate in [folder, *folder.parents]:
        if (candidate / SETTINGS).is_file():
            return candidate
        if (candidate / ".git").exists():
            break
    return None


def load_settings(project):
    try:
        settings = json.loads((project / SETTINGS).read_text())
        rules = [(r["source"], r["test"]) for r in settings["require"]]
        command, seconds = settings["test_command"], float(settings.get("timeout_seconds", 60))
        if not rules or not isinstance(command, list) or not command:
            raise ValueError
        return rules, command, min(seconds, MAX_SECONDS)
    except (ValueError, KeyError, TypeError, OSError):
        raise NotDone(f"{SETTINGS} is not valid, so the tests cannot be checked. A person needs to fix it.")


def check(project):
    changed = changes(project)
    if changed and set(changed.get(SETTINGS, "")) & {"M", "D"}:
        raise NotDone(f"{SETTINGS} was edited in this work. A person must review changes to the rules.")
    rules, command, seconds = load_settings(project)

    needed = {}
    for source, test in rules:
        for path in project.glob(source):
            name, expected = path.relative_to(project).as_posix(), test.format(stem=path.stem)
            # Changing or deleting the test counts as well as changing the source.
            if path.name != "__init__.py" and (changed is None or name in changed or expected in changed):
                needed[name] = expected
    if not needed:
        return

    missing = [f"{name} needs {test}" for name, test in sorted(needed.items())
               if not (project / test).is_file() or not LOOKS_LIKE_A_TEST.search((project / test).read_text())]
    if missing:
        raise NotDone("required tests are missing or empty: " + "; ".join(missing))
    try:
        run = subprocess.run(command, cwd=project, capture_output=True, text=True, timeout=seconds,
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        raise NotDone(f"the tests did not finish in {seconds:g} seconds")
    except OSError as problem:
        raise NotDone(f"the test command could not start: {problem}")
    if run.returncode:
        raise NotDone("the tests are failing:\n" + (run.stdout + run.stderr)[-2000:])


def main():
    try:
        event = json.load(sys.stdin)
        folder = Path(event["cwd"])
        # A stopping agent is sent back once. After that it may stop and say what it could
        # not fix. Marking a task complete has no such way out.
        if event["hook_event_name"] == "SubagentStop" and event.get("stop_hook_active"):
            return 0
        if not folder.is_dir():
            raise ValueError("cwd is not a folder")
    except Exception as problem:
        print(f"Done gate skipped: hook input unreadable ({type(problem).__name__}). Rely on CI.", file=sys.stderr)
        return 1                                    # a non-blocking error, shown to the person
    try:
        project = find_project(folder)
        if project:
            check(project)
        elif "D" in (changes(folder) or {}).get(SETTINGS, ""):
            raise NotDone(f"{SETTINGS} was deleted in this work. A person must review that.")
    except NotDone as reason:
        # JSON rather than exit 2: on these events Claude Code ignores an exit-2 block when
        # stderr contains "No such file", which failing test output often does.
        print(json.dumps({"decision": "block", "reason": f"Not done yet: {reason}"}))
    except Exception as problem:
        print(json.dumps({"decision": "block", "reason": f"Not done yet: the gate itself failed ({problem!r}). Ask a person."}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
