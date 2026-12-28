"""Split shell text into simple commands, without running anything.

A small reader for the shell features people really use: quotes, chained commands,
pipes, subshells, $( ) and backticks, redirects, comments and heredocs. It is not a
full shell. Text it cannot read raises Unreadable.
"""
import re
from dataclasses import dataclass, field


class Unreadable(ValueError):
    pass


@dataclass
class Command:
    words: list = field(default_factory=list)
    stdin: list = field(default_factory=list)    # heredoc and here-string text
    nested: list = field(default_factory=list)   # text of its $( ), backticks and <( )
    piped_from: "Command" = None


ANSI_C = re.compile(r"\\(x[0-9a-fA-F]{1,2}|[0-7]{1,3}|.)", re.S)


def _ansi_c(text):
    """Decode the escapes in $'...'."""
    def one(match):
        code = match.group(1)
        if code[0] == "x" and len(code) > 1:
            return chr(int(code[1:], 16))
        if code[0] in "01234567":
            return chr(int(code, 8))
        return {"n": "\n", "t": "\t", "r": "\r"}.get(code, code)
    return ANSI_C.sub(one, text)


class _Reader:
    def __init__(self, text):
        self.text, self.i = text, 0
        self.commands, self.nested, self.heredocs = [], [], []
        self.command, self.word, self.redirect = Command(), None, None
        self.quoted = False

    def _add(self, text):
        self.word = (self.word or "") + text

    def _keep(self, inner):
        self.nested.append(inner)
        self.command.nested.append(inner)

    # -- substitutions -----------------------------------------------------
    def _until_paren(self):
        """self.i is just after '('. Return the text up to the matching ')'."""
        start, depth = self.i, 1
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == "\\":
                self.i += 1
            elif c == "'":
                self.i = self.text.find("'", self.i + 1)
                if self.i < 0:
                    raise Unreadable("unclosed quote")
            elif c == '"':
                self.i += 1
                while self.i < len(self.text) and self.text[self.i] != '"':
                    self.i += 2 if self.text[self.i] == "\\" else 1
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return self.text[start:self.i - 1]
            self.i += 1
        raise Unreadable("unclosed bracket")

    def _substitution(self):
        """Read $(...) or `...` at self.i if there is one, keeping its text for scanning."""
        if self.text.startswith("$(", self.i):
            self.i += 2
            self._keep(self._until_paren())
        elif self.text[self.i] == "`":
            end = self.i + 1
            while end < len(self.text) and self.text[end] != "`":
                end += 2 if self.text[end] == "\\" else 1
            if end >= len(self.text):
                raise Unreadable("unclosed backtick")
            self._keep(self.text[self.i + 1:end].replace("\\`", "`"))
            self.i = end + 1
        else:
            return False
        self._add("$()")
        return True

    # -- ends of things ----------------------------------------------------
    def _end_word(self):
        if self.word is None:
            return
        word, self.word = self.word, None
        kind, self.redirect = self.redirect, None
        if kind is None:
            self.command.words.append(word)
        elif kind == "<<<":
            self.command.stdin.append(word)
        elif kind in ("<<", "<<-"):
            self.heredocs.append((self.command, word, kind == "<<-", self.quoted))
        # any other redirect: the word is a file name, not part of the command

    def _end_command(self, pipe=False):
        self._end_word()
        self.redirect = None
        done = self.command
        if done.words or done.stdin:
            self.commands.append(done)
        self.command = Command(piped_from=done if pipe else None)

    def _heredoc_bodies(self):
        waiting, self.heredocs = self.heredocs, []
        for command, marker, strip_tabs, quoted in waiting:
            body = []
            while self.i < len(self.text):
                end = self.text.find("\n", self.i)
                end = len(self.text) if end < 0 else end
                line = self.text[self.i:end]
                self.i = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == marker:
                    break
                body.append(line)
            text = "\n".join(body)
            command.stdin.append(text)
            if not quoted:              # the shell runs $( ) inside an unquoted heredoc
                inner = _Reader(text)
                while inner.i < len(text):
                    if text[inner.i] == "\\":
                        inner.i += 2
                    elif not inner._substitution():
                        inner.i += 1
                self.nested += inner.nested

    # -- main loop ---------------------------------------------------------
    def read(self):
        text = self.text
        while self.i < len(text):
            c = text[self.i]
            if self.word is None:
                self.quoted = False
            if c == "\\":
                if text[self.i + 1:self.i + 2] != "\n":      # backslash-newline joins lines
                    self._add(text[self.i + 1:self.i + 2])
                    self.quoted = True
                self.i += 2
            elif c == "'" or text.startswith("$'", self.i):
                self._single_quoted(ansi=c == "$")
            elif c == '"':
                self._double_quoted()
            elif c == "`" or text.startswith("$(", self.i):
                self._substitution()
            elif c in " \t\r":
                self._end_word()
                self.i += 1
            elif c == "#" and self.word is None:
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif c in "<>":
                self._redirect(c)
            elif c == "&" and text[self.i + 1:self.i + 2] == ">":
                self._end_word()
                self.i += 1
            elif c in ";&|()\n":
                double = text[self.i:self.i + 2] in ("&&", "||")
                self._end_command(pipe=c == "|" and not double)
                self.i += 2 if double or text.startswith("|&", self.i) else 1
                if c == "\n":
                    self._heredoc_bodies()
            else:
                self._add(c)
                self.i += 1
        self._end_command()
        return self.commands, self.nested

    def _single_quoted(self, ansi):
        start = end = self.i + (2 if ansi else 1)
        while end < len(self.text) and self.text[end] != "'":
            end += 2 if ansi and self.text[end] == "\\" else 1
        if end >= len(self.text):
            raise Unreadable("unclosed quote")
        body = self.text[start:end]
        self._add(_ansi_c(body) if ansi else body)
        self.quoted, self.i = True, end + 1

    def _double_quoted(self):
        self._add("")
        self.quoted = True
        self.i += 1
        while self.i < len(self.text):
            c = self.text[self.i]
            if c == '"':
                self.i += 1
                return
            if c == "\\":
                following = self.text[self.i + 1:self.i + 2]
                if following != "\n":
                    self._add(following if following in '$`"\\' else "\\" + following)
                self.i += 2
            elif not self._substitution():
                self._add(c)
                self.i += 1
        raise Unreadable("unclosed double quote")

    def _redirect(self, c):
        if self.word is not None and self.word.isdigit():
            self.word = None            # the 2 in 2>file
        self._end_word()
        if self.text.startswith(("<(", ">("), self.i):
            self.i += 2
            self._keep(self._until_paren())
            self._add("$()")
            return
        for operator in ("<<<", "<<-", "<<", "<>", ">>", ">|", ">&", "<&", c):
            if self.text.startswith(operator, self.i):
                self.redirect = operator
                self.i += len(operator)
                return


def read(text):
    """Return (simple commands, texts of nested command substitutions)."""
    return _Reader(text).read()
