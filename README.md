# claude-agent-team

**A small team of AI agents with guardrails enforced by code, not by polite instructions.**

An independent rebuild of a kind of system I have built professionally. An agent told "never push" usually
obeys, but "usually" is not a control. This Claude Code plugin puts two rules into tested code: agents do not
publish, and untested work is not done.

**It has not been run in a live session yet.** The hooks are tested with JSON in the documented format.

![The guard allowing reads and tests, and blocking an agent's push in three disguises](docs/guard.png)

*Real responses from the guard script, laid out for reading.*

## How it fits together

```mermaid
flowchart LR
    P[Person] -->|request| L[Lead]
    L --> V[Variance investigator] & J[Job investigator] & U[UI reviewer]
    V & J & U -->|findings with evidence| L
    L -->|report| P
    L & V & J & U -->|every shell command| G{Publishing guard}
    G -->|publishing| X[Blocked]
    L -->|marks work done| D{Done gate}
    D -->|tests missing or failing| L
    P -->|reviews and publishes| M[Main branch]
```

| Agent | Job | Tools |
|---|---|---|
| Lead | Splits the work, checks findings, writes the one report | Read, search, shell, edit, tasks, start agents |
| Variance investigator | Explains why two numbers differ | Read, search, shell |
| Job investigator | Finds the first cause of a failed job | Read, search, shell |
| UI reviewer | Finds what stops people using a page | Read, search, shell |

Specialists report to the lead, and the lead reports to you.

## Use it

Needs Python 3.10+ and git. This loads the plugin for one session and installs nothing:

```bash
claude --plugin-dir ./plugins/agent-team --agent agent-team:lead
```

Leave out `--agent` to keep your normal session and call agents when you need them.

## The two guardrails

**Publishing guard.** Agents cannot commit, push, merge, tag, or open or merge pull requests. Your normal
session can. It **fails closed**: if it crashes or cannot read its input, the command is blocked, yours
included, because a wrong push may be permanent.

**Done gate.** A task cannot be marked done while a required test is missing or failing. If it cannot read its
own input it **fails open** with a warning, because the agent cannot repair that. Broken tests or settings in
the project still block, because those can be fixed.

## Working standards

| Agents may do alone | A person must do |
|---|---|
| Read code, logs and data; run tests | Commit, push, merge, tag, handle pull requests |
| Edit the working tree, when asked | Decide which number is right, and release |
| Report findings and what they could not check | Change the done-gate rules |

**A team is worth it** when the work splits into independent parts that each need a lot of reading.
**One session is better** for a single question, dependent steps or edits to the same files. Each agent starts
from nothing and hands back a summary, so a team costs more and loses detail. If in doubt, use one.

## Adapt it

| To | Edit |
|---|---|
| Allow a git command | `GIT_ALLOWED` in `plugins/agent-team/scripts/publish_guard.py` |
| Require a test | `.claude/done-gate.json` in your project; start from `docs/done-gate.example.json` |
| Change an agent's tools | The `tools:` line in `plugins/agent-team/agents/<name>.md` |

**Add an agent:** copy a specialist in `plugins/agent-team/agents/`, change its name, description, tools and
steps, keep the report format, and add it to "Your team" in `lead.md`. The tests check the format,
that specialists cannot edit, and that the lead lists the agent.

## What still gets through

The guard reads command text. It is **a safety net, not a security boundary**. Known ways past it: script
files, `make` or `npm run` targets, code that builds the word "push", encoded commands, `curl` to the code
host, a renamed git, and tools with their own command language, such as `sed` and `vim`. There will be others.

Back it up with **branch protection** and **credentials that cannot write** to protected branches. The done
gate covers only tasks and the lead stopping as a subagent, so keep tests in CI too.

## How it is tested

`python3 -m unittest discover -s tests`

| Commands given to the guard | Publishing blocked | Normal allowed |
|---|---|---|
| A separate reviewer's list, first run | **74 of 88** | 40 of 40 |
| The same list after fixes, no longer unseen | 88 of 88 | 40 of 40 |
| A last probe of new commands, not tuned for | **15 of 20** | 16 of 17 |

The same tests run on every push, in the included GitHub Actions workflow.

## My role

I set the brief and the working standards. The code was written with Claude Code. MIT license.
