"""Feed real TaskCompleted and SubagentStop JSON to the done gate."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).parent.parent / "plugins/agent-team/scripts/done_gate.py"
PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertTrue(True)\n"
FAILING = PASSING.replace("assertTrue(True)", "assertTrue(open('No such file'))")
SETTINGS = {"test_command": [sys.executable, "-m", "unittest", "discover", "-s", "tests"], "timeout_seconds": 20,
            "require": [{"source": "src/*.py", "test": "tests/test_{stem}.py"}]}


class DoneGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.write("src/a.py", "x = 1\n")
        self.write("tests/test_a.py", PASSING)
        self.write(".claude/done-gate.json", json.dumps(SETTINGS))
        self.git_says = None

    def write(self, name, text):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def fake_git(self, *lines):
        """Put a stand-in git on PATH that reports these status lines."""
        folder = self.project.parent / "bin"
        folder.mkdir(exist_ok=True)
        listing = "".join(line + "\\0" for line in lines)
        (folder / "git").write_text(f'#!/bin/sh\ncase "$*" in *status*) printf \'{listing}\';; *) echo;; esac\n')
        (folder / "git").chmod(0o755)
        self.git_says = str(folder)

    def event(self, **extra):
        return {"session_id": "s1", "transcript_path": "/t.jsonl", "cwd": str(self.project),
                "permission_mode": "default", "hook_event_name": "TaskCompleted", "task_id": "1",
                "task_subject": "Fix the job", **extra}

    def run_gate(self, event=None):
        data = event if isinstance(event, str) else json.dumps(event or self.event())
        path = os.pathsep.join(filter(None, [self.git_says, os.environ["PATH"]]))
        return subprocess.run([sys.executable, str(GATE)], input=data, capture_output=True, text=True,
                              env={**os.environ, "PATH": path})

    def assert_done(self, event=None):
        result = self.run_gate(event)
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def assert_blocked(self, expected, event=None):
        result = self.run_gate(event)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "block")
        self.assertIn(expected, answer["reason"])

    def test_passing_tests_allow_done(self):
        self.assert_done()

    def test_missing_test_blocks(self):
        (self.project / "tests/test_a.py").unlink()
        self.assert_blocked("src/a.py needs tests/test_a.py")

    def test_empty_test_file_blocks(self):
        self.write("tests/test_a.py", "# later\n")
        self.assert_blocked("missing or empty")

    def test_failing_tests_block_even_when_output_says_no_such_file(self):
        self.write("tests/test_a.py", FAILING)
        self.assert_blocked("No such file")

    def test_slow_tests_block(self):
        self.write("tests/test_a.py", PASSING + "import time; time.sleep(5)\n")
        self.write(".claude/done-gate.json", json.dumps({**SETTINGS, "timeout_seconds": 1}))
        self.assert_blocked("did not finish")

    def test_command_that_cannot_start_blocks(self):
        self.write(".claude/done-gate.json", json.dumps({**SETTINGS, "test_command": ["no-such-program"]}))
        self.assert_blocked("could not start")

    def test_broken_settings_block(self):
        for text in ("{", "[]", "{}", json.dumps({**SETTINGS, "require": []}),
                     json.dumps({**SETTINGS, "test_command": "make test"})):
            with self.subTest(text=text):
                self.write(".claude/done-gate.json", text)
                self.assert_blocked("not valid")

    def test_only_changed_files_need_tests(self):
        self.write("src/old.py", "y = 2\n")                    # has no test, but was not touched
        self.fake_git(" M src/a.py")
        self.assert_done()
        self.fake_git(" M src/old.py")
        self.assert_blocked("src/old.py needs tests/test_old.py")

    def test_an_investigation_that_changed_nothing_can_finish(self):
        self.write("tests/test_a.py", FAILING)
        self.fake_git()
        self.assert_done()

    def test_deleting_a_test_blocks(self):
        (self.project / "tests/test_a.py").unlink()
        self.fake_git(" D tests/test_a.py")
        self.assert_blocked("src/a.py needs tests/test_a.py")

    def test_editing_or_deleting_the_rules_blocks(self):
        self.fake_git(" M .claude/done-gate.json")
        self.assert_blocked("was edited")
        (self.project / ".claude/done-gate.json").unlink()
        self.fake_git(" D .claude/done-gate.json")
        self.assert_blocked("was deleted")

    def test_real_git_reports_new_files_from_a_subfolder(self):
        subprocess.run(["git", "init", "-q", str(self.project.parent)], check=True)
        self.write("src/b.py", "z = 3\n")
        self.assert_blocked("src/b.py needs tests/test_b.py", self.event(cwd=str(self.project / "src")))
        self.write("tests/test_b.py", PASSING)
        self.assert_done()

    def test_the_example_settings_work(self):
        example = json.loads((GATE.parents[3] / "docs/done-gate.example.json").read_text())
        self.write(".claude/done-gate.json", json.dumps(example))
        self.assert_done()
        (self.project / "tests/test_a.py").unlink()
        self.assert_blocked("src/a.py needs tests/test_a.py")

    def test_projects_that_did_not_opt_in_are_left_alone(self):
        (self.project / ".claude/done-gate.json").unlink()
        self.write("tests/test_a.py", FAILING)
        self.assert_done()

    def test_a_stopping_agent_is_sent_back_once(self):
        self.write("tests/test_a.py", FAILING)
        stop = {"hook_event_name": "SubagentStop", "agent_id": "a1", "agent_type": "agent-team:lead",
                "last_assistant_message": "done"}
        self.assert_blocked("failing", self.event(**stop, stop_hook_active=False))
        self.assert_done(self.event(**stop, stop_hook_active=True))
        self.assert_blocked("failing", self.event(stop_hook_active=True))     # no way out for a task

    def test_fails_open_with_a_warning_on_unreadable_input(self):
        for bad in ("not json", "[]", "{}", json.dumps(self.event(cwd="/no/such/folder"))):
            with self.subTest(bad=bad):
                result = self.run_gate(bad)
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertIn("Done gate skipped", result.stderr)


if __name__ == "__main__":
    unittest.main()
