#!/usr/bin/env python3
"""PreToolUse hook: agents may not commit, push, merge, tag or open/merge pull requests.

Who it applies to: a call that carries agent_id (a subagent or teammate), or a session
started as one of this plugin's agents with --agent. The person's own session has
neither, and is let through without the command being looked at.

How it decides: git subcommands are checked against a list of ALLOWED ones, so an alias
such as `git p`, or a subcommand nobody thought of, is refused.

Fails CLOSED. Unreadable input, a crash or a timeout blocks the call (hooks.json also
sets onFailure: block). A wrongly blocked call costs one retry; a wrong push may not be
reversible.

This is a safety net, not a security boundary. See "What still gets through" in the README.
"""
import json
import re
import sys

from shell_words import Unreadable, read

PLUGIN = "agent-team:"

GIT_ALLOWED = set("""
    status diff log show blame grep shortlog describe help version
    ls-files ls-tree ls-remote cat-file rev-parse rev-list merge-base name-rev for-each-ref
    show-ref diff-tree diff-index diff-files check-ignore check-attr count-objects cherry
    range-diff whatchanged add restore init clone
""".split())


def no_option(pattern):
    return lambda args: not any(re.match(pattern, a) for a in args)


def first_is(pattern, or_empty=False):
    return lambda args: bool(re.fullmatch(pattern, args[0])) if args else or_empty


# Allowed only when the arguments pass the test.
GIT_CONDITIONAL = {
    "branch": no_option(r"-[a-zA-Z]*[dDmMcCfu]|--(delete|move|copy|force|set-upstream|unset|edit)"),
    "checkout": no_option(r"-[a-zA-Z]*B"),              # -B can move an existing branch
    "switch": no_option(r"-[a-zA-Z]*C|--force-create"),
    "worktree": lambda a: a[:1] == ["list"] or (a[:1] == ["add"] and "-B" not in a),
    "fetch": no_option(r"--upload-pack|\+|(?!\w+://|\S+@)\S*:\S"),   # a:b can fast-forward a local branch
    "tag": first_is(r"-l|--list|-n\d*|--contains|--points-at|--merged", or_empty=True),
    "stash": first_is("list|show"),
    "remote": first_is("-v|--verbose|show|get-url", or_empty=True),
    "config": first_is("get|list|-l|--list|--get|--get-all|--get-regexp"),
    "reflog": first_is("show", or_empty=True),
}
GIT_VALUE_OPTIONS = {"-C", "--git-dir", "--work-tree", "--namespace"}
GIT_SAFE_CONFIG = re.compile(r"(color\.[\w.]+|core\.quotepath)=.*|core\.pager=(cat)?", re.I)
GIT_SAFE_ENV = re.compile(r"GIT_((DIR|WORK_TREE|OPTIONAL_LOCKS|TERMINAL_PROMPT)=.*|PAGER=(cat)?)", re.S)

HOST_READ_VERBS = {"list", "view", "diff", "checks", "status"}
HOST_GROUPS = {"pr", "mr", "issue", "run", "workflow", "repo", "release", "ci", "auth"}

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INTERPRETER = re.compile(r"(python|node|perl|ruby)[\d.]*")
STARTS_PROGRAMS = re.compile(r"subprocess|popen|exec|spawn|system\s*\(|`", re.I)
PUBLISHES = re.compile(r"\bgit\b.{0,40}\b(push|commit|merge|tag)\b|\bgh\b.{0,20}\bpr\b", re.S)
MENTIONS = re.compile(r"\b(git|gh|glab|hub)\b", re.I)
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time", "coproc"}
# Programs that run another program, with those of their options that take a value.
WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir"}, "sudo": {"-u", "-g", "-h", "-p", "-C", "-D"},
    "doas": {"-u", "-C"}, "nice": {"-n"}, "timeout": {"-s", "-k"}, "gtimeout": {"-s", "-k"},
    "stdbuf": {"-i", "-o", "-e"}, "xargs": {"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a"},
    "command": set(), "builtin": set(), "exec": {"-a"}, "nohup": set(), "setsid": set(),
    "caffeinate": {"-t", "-w"}, "watch": {"-n", "--interval"},
}
# Programs that only read or print their arguments. Anything not listed here, and not
# handled by name below, might run them, so its arguments and input are searched as well.
TEXT_ONLY = set("""
    echo printf cat tac head tail less more nl wc sort uniq cut tr tee column fold comm
    grep egrep fgrep rg ag ack sed jq yq diff cmp ls stat file touch mkdir rmdir rm cp mv ln chmod
    cd pwd basename dirname realpath test [ [[ : true false read set unset return exit sleep date
    for select case which type man whatis brew curl pbcopy open code vim nano
""".split())
PRINTS = {"echo", "printf", "cat"}
GIT_PUBLISHES = set("""
    push commit merge tag pull rebase cherry-pick revert am commit-tree update-ref send-pack subtree
""".split())
HOST_PUBLISHES = {"create", "merge", "api", "review", "close", "pull-request"}
FORBIDDEN_WORDS = {"push", "commit", "merge", "tag", "pr", "mr", "pull-request"}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
MCP_PUBLISHES = re.compile(
    r"(?!get_|list_|search_|read_)(?!.*_read$)"
    r"(.*(pull_request|merge_request|merge_branch|push_files|create_commit|create_or_update_file"
    r"|delete_file|create_tag|create_release).*|git_(commit|push|merge|tag))")


class Blocked(Exception):
    pass


def scan(text, depth=0, loose=False):
    """Check every command in a piece of shell text.

    loose is for text that may be prose or another language: only a clear publishing
    command is refused, not everything missing from the list of allowed ones.
    """
    if depth > 8:
        raise Blocked("the command is nested too deeply to check")
    try:
        commands, nested = read(text)
    except Unreadable as problem:
        if (PUBLISHES if loose else MENTIONS).search(text):
            raise Blocked(f"the command could not be read ({problem}) and mentions a publishing tool")
        return
    known = {}                              # variables set earlier in the same text
    for command in commands:
        check_words(command.words, command, depth, known, loose=loose)
    for inner in nested:
        scan(inner, depth + 1, loose)


def check_words(words, command, depth, known, via_xargs=False, loose=False):
    words = list(words)
    if words[:1] == ["function"]:
        words = words[2:]                       # function name { ...
    while words and (words[0] in KEYWORDS or ASSIGNMENT.match(words[0])):
        first = words.pop(0)
        if first not in KEYWORDS:
            remember(first, known)
    if not words:
        return
    if re.fullmatch(r"\{[^{}\s]+,[^{}\s]*\}", words[0]):      # {a,b} expands to: a b
        words = words[0][1:-1].split(",") + words[1:]
    program, args = base(words[0]), words[1:]

    variable = re.fullmatch(r"\$\{?(\w+)\}?", words[0])
    if variable and variable.group(1) in known:               # g=git; $g ...
        return scan(" ".join([known[variable.group(1)], *map(quote, args)]), depth + 1)
    if program not in TEXT_ONLY and program not in ("git", "gh", "glab"):
        for text in printed_by(command.nested):               # source <(echo ...)
            scan(text, depth + 1, loose=True)
    if re.search(r"[$*?\[]", words[0]) and program not in TEXT_ONLY:
        if FORBIDDEN_WORDS & set(args):
            raise Blocked("the program name is hidden behind an expansion")
        if re.search(r"[$*?\[]", program):      # the name itself, not just its folder
            return

    if program in ("git", "hub"):
        check_git(args, via_xargs, loose)
    elif program.startswith("git-"):
        check_git([program[4:], *args])
    elif program in ("gh", "glab"):
        if not loose or HOST_PUBLISHES & set(args):
            check_host_cli(program, args, via_xargs)
    elif program in WRAPPERS:
        check_wrapper(program, args, command, depth, known)
    elif program in SHELLS:
        check_shell(args, command, depth)
    elif program == "eval":
        scan(" ".join(args), depth + 1)
    elif program == "find":
        for i, arg in enumerate(args):
            if arg in ("-exec", "-execdir", "-ok", "-okdir"):
                check_words(args[i + 1:], command, depth, known)
    elif program == "alias":
        for arg in args:
            scan(arg.partition("=")[2], depth + 1)
    elif program in ("export", "declare", "typeset", "local", "readonly"):
        for arg in args:
            remember(arg, known)
    elif INTERPRETER.fullmatch(program):
        for code in args + command.stdin:
            if STARTS_PROGRAMS.search(code) and PUBLISHES.search(code):
                raise Blocked("inline code appears to run a publishing command")
    elif program not in TEXT_ONLY:
        check_unknown(words, command, depth, loose)


def check_unknown(words, command, depth, loose):
    """The fallback. This program might run what it is given, so look inside."""
    for i, word in enumerate(words):
        if re.search(r"\s", word):              # a quoted string: tmux new "git ..."
            scan(word, depth + 1, loose=True)
        rest = set(words[i + 1:])               # separate words: flock file git ...
        if not loose and i and (base(word) in ("git", "hub") and rest & GIT_PUBLISHES
                                or base(word) in ("gh", "glab") and rest & HOST_PUBLISHES):
            raise Blocked(f"{base(words[0])} may run the publishing command in its arguments")
    for text in fed_to(command):
        scan(text, depth + 1, loose=True)


def fed_to(command):
    """Text this command reads: heredocs, here-strings and what is printed into its pipe."""
    source = command.piped_from
    return command.stdin + (printed(source) if source else [])


def printed(command):
    if not command.words or base(command.words[0]) not in PRINTS:
        return []
    args = [a.replace("\\n", "\n") for a in command.words[1:]]
    return [" ".join(args), *args, *command.stdin]


def printed_by(nested):
    for inner in nested:
        try:
            for command in read(inner)[0]:
                yield from printed(command)
        except Unreadable:
            pass                                # scan() reports this one


def base(word):
    name = word.rsplit("/", 1)[-1].lower()      # macOS runs GIT as git
    return name[:-4] if name.endswith(".exe") else name


def quote(word):
    return "'" + word.replace("'", "'\\''") + "'"


def remember(assignment, known):
    if assignment.startswith("GIT_") and not GIT_SAFE_ENV.fullmatch(assignment):
        raise Blocked(f"setting {assignment.split('=')[0]} can change what git runs")
    name, _, value = assignment.partition("=")
    known[name] = value


def check_git(args, via_xargs=False, loose=False):
    args = list(args)
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option in GIT_VALUE_OPTIONS:
            args[:1] = []
        elif option == "-c":
            if not args or not GIT_SAFE_CONFIG.fullmatch(args.pop(0)):
                raise Blocked("`git -c` can define an alias or run another program")
        elif option.startswith(("--config-env", "--exec-path=")):
            raise Blocked("this git option can define an alias or run another program")
    if not args:
        if via_xargs:
            raise Blocked("xargs would choose the git subcommand")
        return
    sub, rest = args[0], args[1:]
    if loose and sub not in GIT_PUBLISHES:
        return
    if sub in GIT_ALLOWED or (sub in GIT_CONDITIONAL and GIT_CONDITIONAL[sub](rest)):
        return
    raise Blocked(f"`git {sub}`, used this way, is not on the list of git commands agents may run")


def check_host_cli(tool, args, via_xargs=False):
    """gh and glab: reading is fine, everything else needs a person."""
    words, skip = [], False
    for arg in args:
        if not skip and not arg.startswith("-"):
            words.append(arg)
        skip = arg in ("-R", "--repo")
    if not via_xargs and (not words or words[0] in ("help", "version", "search")):
        return
    if words and words[0] in HOST_GROUPS:
        if (len(words) == 1 and not via_xargs) or (len(words) > 1 and words[1] in HOST_READ_VERBS):
            return
    raise Blocked(f"`{' '.join([tool, *words[:2]])}` can change the code host; agents may only read it")


def check_wrapper(program, args, command, depth, known):
    i = 0
    while i < len(args):
        arg = args[i]
        if program == "env" and arg.startswith(("-S", "--split-string")):
            first = re.sub(r"^(-S|--split-string=?)", "", arg)
            return scan(" ".join([first, *args[i + 1:]]), depth + 1)
        if arg in WRAPPERS[program]:
            i += 1
        elif program in ("env", "sudo") and ASSIGNMENT.match(arg):
            remember(arg, known)
        elif program.endswith("timeout") and re.fullmatch(r"[\d.]+[smhd]?", arg):
            pass
        elif not arg.startswith("-"):
            break
        i += 1
    if program == "watch":                      # watch hands its arguments to a shell
        return scan(" ".join(args[i:]), depth + 1)
    check_words(args[i:], command, depth, known, via_xargs=program == "xargs")


def check_shell(args, command, depth):
    for i, arg in enumerate(args):
        if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", arg):
            return scan(next((a for a in args[i + 1:] if not a.startswith("-")), ""), depth + 1)
        if not arg.startswith("-"):
            return                              # a script file: its contents are not read
    for text in fed_to(command):                # bash <<EOF, or echo "..." | bash
        scan(text, depth + 1)


def main():
    try:
        event = json.load(sys.stdin)
        by_agent = event.get("agent_id") or str(event.get("agent_type") or "").startswith(PLUGIN)
        if not by_agent:
            return 0
        tool, tool_input = event["tool_name"], event["tool_input"]
        if tool.startswith("mcp__"):
            if MCP_PUBLISHES.fullmatch(tool.rsplit("__", 1)[-1]):
                raise Blocked(f"the tool {tool} changes shared work")
        elif tool != "Monitor" or "command" in tool_input:    # Monitor may watch a socket
            scan(tool_input["command"])
        return 0
    except Blocked as reason:
        print(f"Blocked: {reason}. Agents do not publish. Leave the work uncommitted, list the "
              "changed files in your report, and let a person review and publish it.", file=sys.stderr)
    except Exception as problem:                # fail closed, on purpose
        print(f"Blocked: the publishing guard could not check this call ({type(problem).__name__}).",
              file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
