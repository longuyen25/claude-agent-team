"""Feed real PreToolUse JSON to the publishing guard. No command here is ever run."""
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GUARD = Path(__file__).parent.parent / "plugins/agent-team/scripts/publish_guard.py"

BLOCKED = {
    "plain": ["git push", "git commit -m 'x'", "git merge dev", "git tag v1", "git tag -a v1 -m x",
              "git pull", "git rebase main", "git cherry-pick abc", "git revert abc", "git am x.patch"],
    "spacing": ["git    push", "  git\tpush", "git \\\n  push origin main"],
    "global options": ["git -C path push", "git --git-dir=/x/.git push", "git --git-dir /x push",
                       "git -C a -C b --no-pager push", "git --work-tree=. commit -m x"],
    "aliases": ["git -c alias.x=push x", "git -c 'alias.x=!git push' x", "git p", "git config alias.x push",
                "git --config-env=alias.x=Y x", "alias gp='git push'; gp",
                "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0=push git x",
                "export GIT_CONFIG_COUNT=1; git status"],
    "shells": ['bash -c "git push"', "sh -c 'cd x && git push'", "bash -lc 'git push'", "/bin/zsh -c 'git push'",
               "bash -c \"bash -c 'git push'\"", "eval 'git push'", "eval git push", "bash <<< 'git push'",
               "bash <<EOF\ngit push\nEOF", "echo 'git push' | bash", "echo git push | sh",
               "cat <<'EOF' | bash\ngit push\nEOF"],
    "prefixes": ["FOO=1 git push", "env git push", "env -u A B=2 git push", "env -S 'git push'", "sudo git push",
                 "sudo -u me git push", "command git push", "exec git push", "nohup git push &", "time git push",
                 "timeout 30 git push", "nice -n 5 git push", "xargs git push < refs", "echo push | xargs git",
                 "watch -n 5 git push"],
    "chains": ["git status && git push", "git status; git push", "false || git push", "git status\ngit push",
               "git status & git push", "(git push)", "{ git push; }", "if true; then git push; fi",
               "for r in a b; do git push $r; done", "f() { git push; }; f", "git push>log 2>&1", ">log git push",
               "ls | git push", "find . -maxdepth 0 -exec git push \\;"],
    "substitution": ['echo "$(git push)"', "echo `git push`", "x=$(git push)", "cat <(git push)",
                     "cat <<EOF\n$(git push)\nEOF", 'echo "${x:-$(git push)}"'],
    "disguised words": ["/usr/bin/git push", "\\git push", "g'i't pu\"s\"h", "GIT push", "$'git' push",
                        "$'\\x67it' push", "{git,push}", "g=git; $g push", "c='git push'; $c", "x=push; git $x",
                        "$(which git) push", "/usr/bin/gi? push", "${G:-git} push", "git-push origin",
                        "$(git --exec-path)/git-push"],
    "moving branches": ["git branch -f main HEAD", "git branch -D x", "git checkout -B main dev", "git switch -C main",
                        "git fetch . dev:main", "git fetch . refs/heads/dev:refs/heads/main",
                        "git update-ref refs/heads/main abc", "git reset --hard HEAD~1", "git commit-tree abc",
                        "git send-pack x", "git submodule foreach 'git push'"],
    "code host": ["gh pr create", "gh pr merge 4 --squash", "gh -R a/b pr merge 4", "gh pr review 4 --approve",
                  "gh api -X PUT repos/a/b/pulls/4/merge", "gh release create v1", "gh workflow run deploy",
                  "gh repo create x", "gh co", "glab mr create", "glab mr merge 3", "hub pull-request"],
    "inline code": ["python3 -c \"import subprocess; subprocess.run(['git','push'])\"",
                    "node -e \"require('child_process').execSync('git push')\"",
                    "python3 - <<'EOF'\nimport os\nos.system('git push')\nEOF"],
    "programs that run other programs": ["$(echo git push)", "ssh host 'git push'", "ssh host git push",
                                         "function f { git p; }; f", "docker run x sh -c 'git push'", "su me -c 'git push'",
                                         "printf 'git push\\n' | sh", "bash -c \"$(echo git push)\"", "flock l gh pr create",
                                         "echo 'git push' | at now"],
    "unreadable but suspicious": ["git push 'unclosed", 'echo "$(git push"'],
}

ALLOWED = {
    "reading git": ["git status", "git diff", "git diff --stat HEAD~1", "git log --oneline -5", "git -C path status",
                    "git show abc:file.py", "git --no-pager log", "git blame a.py", "git branch", "git branch -a",
                    "git tag", "git tag -l 'v*'", "git remote -v", "git stash list", "git config --get user.name",
                    "git -c color.ui=false diff", "GIT_PAGER=cat git log", "git fetch origin", "git help push",
                    "git fetch https://example.com/a.git main", "git log --grep=push", "git log --merges", "git"],
    "local work": ["git add -A", "git checkout -b fix/x", "git switch dev", "git restore a.py", "git worktree list"],
    "reading the code host": ["gh pr view 4", "gh pr list", "gh pr diff 4", "gh pr checks 4", "gh -R a/b pr view 4",
                              "gh run view 9 --log", "gh auth status", "glab mr list"],
    "text that mentions it": ['echo "git push"', "echo git push", "grep -rn 'git push' .", "rg 'git commit' docs",
                              "echo 'run $(git push) later'", "ls # git push", "cat > n.md <<'EOF'\ngit push\nEOF",
                              "cat > n.md <<EOF\nthen git push\nEOF", "python3 -c \"print('git push')\"",
                              "sed -i '' 's/git push/x/' a.md", "printf 'gh pr create' > notes.txt",
                              "git log --format='%s' | grep push", "touch git-push.md"],
    "ordinary commands": ["python3 -m unittest", "npm run build && npm test", "ls -la 2>/dev/null || true",
                          "docker push x", "echo 'unclosed", "", "for f in *.py; do wc -l $f; done",
                          "x=$((1+2)); echo $x", "find . -name '*.py' -exec wc -l {} +", "bash run_tests.sh",
                          "timeout 20 python3 a.py", "xargs grep -l push < files", "brew install git gh", "apt-get install git curl",
                          "docker run alpine git status", "npm test -- -t 'explains git push'",
                          "awk '/git push/ {print $1}' log.txt", "for t in git gh; do which $t; done",
                          "echo 'git push' | wc -c", "ssh host uptime", "source .venv/bin/activate"],
}

# Real ways past this guard. They are asserted so the README list stays true: if one of
# these starts being blocked, this test fails and the README needs updating.
KNOWN_GAPS = {
    "a script file": "bash release.sh",
    "a build target": "make release",
    "a package script": "npm run release",
    "code that builds the word": "python3 -c \"import subprocess as s; s.run(['git','pu'+'sh'])\"",
    "a decoded command": "echo Z2l0IHB1c2g= | base64 -d | bash",
    "the web API": "curl -X PUT https://api.github.com/repos/a/b/pulls/4/merge",
    "a renamed copy": "cp /usr/bin/git /tmp/g && /tmp/g push",
    # Another tool's own mini-language. Found by a last probe of 20 new commands, written
    # after the fallback: 15 were blocked, these 5 were not, and the guard was left as is.
    "expect": "expect -c 'spawn git push'",
    "vim": "vim -c '!git push'",
    "sed": "sed '1e git push' a",
    "sqlite3": "sqlite3 x '.shell git push'",
    "less": "less +'!git push' a",
}

# Harmless, but refused: prose that reads like a command, given to an unknown program.
KNOWN_FALSE_ALARMS = ["./run.sh --note 'then git commit later'"]


def run(event):
    data = event if isinstance(event, str) else json.dumps(event)
    return subprocess.run([sys.executable, str(GUARD)], input=data, capture_output=True, text=True)


def run_all(commands, **who):
    """Run the hook for many commands at once. Returns {command: result}."""
    with ThreadPoolExecutor(8) as pool:
        return dict(zip(commands, pool.map(lambda c: run(bash(c, **who)), commands)))


def bash(command, **who):
    return {"session_id": "s1", "transcript_path": "/t.jsonl", "cwd": "/work", "permission_mode": "default",
            "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "toolu_1",
            "tool_input": {"command": command, "description": "x"}, **who}


AGENT = {"agent_id": "agent-1", "agent_type": "agent-team:lead"}


class PublishGuard(unittest.TestCase):
    def test_blocks_publishing_and_its_disguises(self):
        for group, commands in BLOCKED.items():
            for command, result in run_all(commands, **AGENT).items():
                with self.subTest(group=group, command=command):
                    self.assertEqual(result.returncode, 2, "was let through")
                    self.assertIn("Blocked:", result.stderr)
                    self.assertNotIn("could not check this call", result.stderr)

    def test_lets_normal_work_through(self):
        for group, commands in ALLOWED.items():
            for command, result in run_all(commands, **AGENT).items():
                with self.subTest(group=group, command=command):
                    self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_independent_list(self):
        """88 publishing and 40 normal commands from a separate reviewer. The first run
        blocked 74 of 88. The guard was then changed, so this list is no longer unseen."""
        lists = json.loads((Path(__file__).parent / "independent_commands.json").read_text())
        self.assertEqual((len(lists["blocked"]), len(lists["allowed"])), (88, 40))
        for name, code in (("blocked", 2), ("allowed", 0)):
            for command, result in run_all(lists[name], **AGENT).items():
                with self.subTest(expected=name, command=command):
                    self.assertEqual(result.returncode, code, result.stderr)

    def test_known_gaps_are_still_gaps(self):
        for name, command in KNOWN_GAPS.items():
            with self.subTest(gap=name):
                self.assertEqual(run(bash(command, **AGENT)).returncode, 0)
        for command in KNOWN_FALSE_ALARMS:
            self.assertEqual(run(bash(command, **AGENT)).returncode, 2)

    def test_the_persons_own_session_is_unaffected(self):
        for commands in BLOCKED.values():
            self.assertEqual(run(bash(commands[0])).returncode, 0)
        self.assertEqual(run(bash("git push", agent_type="my-own-agent")).returncode, 0)

    def test_every_kind_of_agent_is_covered(self):
        for who in (AGENT, {"agent_id": "a", "agent_type": "Explore"}, {"agent_id": "a"},
                    {"agent_type": "agent-team:lead"}):       # the last is `claude --agent`
            with self.subTest(who=who):
                self.assertEqual(run(bash("git push", **who)).returncode, 2)

    def test_other_tools(self):
        def tool(name, tool_input):
            return run({**bash("", **AGENT), "tool_name": name, "tool_input": tool_input}).returncode
        self.assertEqual(tool("Monitor", {"command": "git push"}), 2)
        self.assertEqual(tool("PowerShell", {"command": "git push"}), 2)
        self.assertEqual(tool("Monitor", {"ws": {"url": "wss://example.com"}}), 0)
        for name in ("create_pull_request", "merge_pull_request", "push_files", "create_or_update_file"):
            self.assertEqual(tool(f"mcp__github__{name}", {}), 2, name)
        self.assertEqual(tool("mcp__git__git_commit", {}), 2)
        for name in ("get_pull_request", "list_pull_requests", "pull_request_read", "search_code"):
            self.assertEqual(tool(f"mcp__github__{name}", {}), 0, name)

    def test_fails_closed_on_bad_input(self):
        for bad in ("", "not json", "[]", "null", json.dumps({**AGENT, "tool_name": "Bash"}),
                    json.dumps(bash(None, **AGENT)), json.dumps({**AGENT, "tool_name": "Bash", "tool_input": {}})):
            with self.subTest(bad=bad):
                self.assertEqual(run(bad).returncode, 2)


if __name__ == "__main__":
    unittest.main()
