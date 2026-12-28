"""Check manifests, hooks and frontmatter against the field names in the official docs.

Source, read 2026-12-28: https://code.claude.com/docs/en/ hooks, sub-agents and
plugins-reference. `claude plugin validate --strict` is the fuller check when available.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
AGENT_FIELDS = {"name", "description", "tools", "disallowedTools", "model", "maxTurns", "skills", "memory", "background",
                "omitClaudeMd", "effort", "isolation", "color"}      # permissionMode, hooks, mcpServers: ignored in plugins
HOOK_FIELDS = {"type", "command", "args", "timeout", "onFailure"}
LEAD_ONLY = {"Agent", "Edit", "Write", "NotebookEdit"}


def frontmatter(path):
    block = re.match(r"---\n(.*?)\n---\n", path.read_text(), re.S).group(1)
    return dict(line.split(": ", 1) for line in block.splitlines())


class PluginFormat(unittest.TestCase):
    def test_marketplace_points_at_real_plugins_with_matching_names(self):
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
        self.assertTrue(market["name"] and market["owner"]["name"])
        self.assertTrue(market["plugins"])
        for entry in market["plugins"]:
            manifest = json.loads((ROOT / entry["source"] / ".claude-plugin/plugin.json").read_text())
            self.assertEqual(manifest["name"], entry["name"])
            self.assertNotRegex(manifest["name"], r"^(claude|anthropic)")     # reserved
            self.assertTrue(manifest["version"] and manifest["description"] and manifest["author"]["name"])

    def test_agents(self):
        agents = {p.stem: frontmatter(p) for p in (ROOT / "plugins/agent-team/agents").glob("*.md")}
        self.assertLessEqual({"lead", "variance-investigator", "job-investigator", "ui-reviewer"}, set(agents))
        lead = (ROOT / "plugins/agent-team/agents/lead.md").read_text()
        for name, fields in agents.items():
            with self.subTest(agent=name):
                self.assertLessEqual(set(fields), AGENT_FIELDS)
                self.assertEqual(fields["name"], name)
                self.assertTrue(fields["description"])
                tools = set(fields["tools"].split(", "))       # leaving tools out would grant all of them
                if name != "lead":
                    self.assertFalse(tools & LEAD_ONLY, "only the lead may edit or start agents")
                    self.assertIn(f"`agent-team:{name}`", lead, "the lead does not know this agent")
                body = (ROOT / f"plugins/agent-team/agents/{name}.md").read_text()
                self.assertIn("## Report", body)
                example = json.loads(re.search(r"```json\n(.*?)```", body, re.S).group(1))
                self.assertLessEqual({"file", "summary", "evidence", "fix"}, set(example["findings"][0]))

    def test_hooks(self):
        plugin = ROOT / "plugins/agent-team"
        hooks = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse", "TaskCompleted", "SubagentStop"})
        for event, groups in hooks.items():
            for group in groups:
                self.assertLessEqual(set(group), {"matcher", "hooks"})
                for hook in group["hooks"]:
                    self.assertLessEqual(set(hook), HOOK_FIELDS)
                    self.assertEqual(hook["type"], "command")
                    self.assertTrue(Path(hook["args"][0].replace("${CLAUDE_PLUGIN_ROOT}", str(plugin))).is_file())
        guard = hooks["PreToolUse"][0]
        self.assertEqual(guard["hooks"][0]["onFailure"], "block")
        for tool in ("Bash", "PowerShell", "Monitor", "mcp__github__merge_pull_request"):
            self.assertRegex(tool, guard["matcher"])
        for tool in ("Read", "Edit", "BashOutput"):
            self.assertNotRegex(tool, guard["matcher"])
        self.assertNotIn("matcher", hooks["TaskCompleted"][0])      # this event does not support one
        self.assertRegex("agent-team:lead", hooks["SubagentStop"][0]["matcher"])

    def test_slow_tests_block_before_the_hook_itself_times_out(self):
        source = (ROOT / "plugins/agent-team/scripts/done_gate.py").read_text()
        longest = int(re.search(r"MAX_SECONDS = (\d+)", source).group(1))
        hooks = json.loads((ROOT / "plugins/agent-team/hooks/hooks.json").read_text())["hooks"]
        for event in ("TaskCompleted", "SubagentStop"):
            self.assertGreater(hooks[event][0]["hooks"][0]["timeout"], longest)


if __name__ == "__main__":
    unittest.main()
