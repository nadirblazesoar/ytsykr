# free signals: https://194-242-56-10.sslip.io/m/gh
"""One-command-per-line grammar shared by the planner, instant matcher and executor.

Coordinates are screenshot pixels (the executor scales them to screen pixels).
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

BUTTONS = ("left", "right", "middle")
_KEY_RE = re.compile(r"^[a-z0-9_=\-\[\];',./\\]+$")


class CommandError(ValueError):
    """Raised when a command line is malformed or unknown."""


@dataclass(frozen=True)
class Command:
    verb: str
    args: tuple = ()
    text: str | None = None
    raw: str = field(default="", compare=False)

    def __str__(self) -> str:  # canonical rendering, used in logs
        if self.raw:
            return self.raw
        parts = [self.verb, *(str(a) for a in self.args)]
        if self.text is not None:
            parts.append(f'"{self.text}"')
        return " ".join(parts)


def _ints(tokens, count, verb, allow_negative=()):
    if len(tokens) != count:
        raise CommandError(f"{verb} expects {count} number(s), got: {' '.join(tokens)!r}")
    out = []
    for i, tok in enumerate(tokens):
        try:
            value = int(tok)
        except ValueError:
            raise CommandError(f"{verb}: {tok!r} is not an integer") from None
        if value < 0 and i not in allow_negative:
            raise CommandError(f"{verb}: coordinate must be >= 0, got {value}")
        out.append(value)
    return tuple(out)


def _element_index(token, verb):
    match = re.fullmatch(r"#([1-9][0-9]*)", token)
    if not match:
        raise CommandError(
            f"{verb}: {token!r} is not an element reference like #3")
    return int(match.group(1))


def _quoted(tokens, verb):
    if len(tokens) != 1:
        raise CommandError(f'{verb} expects one quoted string, e.g. {verb} "text"')
    return tokens[0]


def parse_command(line: str) -> Command:
    """Parse one command line. Raises CommandError on anything malformed."""
    raw = line.strip()
    if not raw:
        raise CommandError("empty command line")
    # Strip markdown fences / bullets a model might add despite instructions.
    raw = raw.strip("`").lstrip("-* ").strip()
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        raise CommandError(f"unbalanced quotes in {line!r}: {exc}") from None
    if not tokens:
        raise CommandError("empty command line")
    verb, rest = tokens[0].lower(), tokens[1:]

    if verb == "click":
        button = "left"
        if rest and rest[-1].lower() in BUTTONS:
            button, rest = rest[-1].lower(), rest[:-1]
        x, y = _ints(rest, 2, verb)
        return Command("click", (x, y, button), raw=raw)
    if verb in ("double", "move"):
        x, y = _ints(rest, 2, verb)
        return Command(verb, (x, y), raw=raw)
    if verb == "drag":
        return Command("drag", _ints(rest, 4, verb), raw=raw)
    if verb == "scroll":
        # DX/DY are wheel notches; negative DY scrolls down.
        return Command("scroll", _ints(rest, 4, verb, allow_negative=(2, 3)), raw=raw)
    if verb == "type" and rest and rest[0].startswith("#"):
        # Background mode: type into UI Automation element #N.
        index = _element_index(rest[0], verb)
        return Command("type_element", (index,),
                       text=_quoted(rest[1:], verb), raw=raw)
    if verb in ("type", "open", "say", "done"):
        return Command(verb, (), text=_quoted(rest, verb), raw=raw)
    if verb == "focus":
        if len(rest) != 1:
            raise CommandError("focus expects one element, e.g. focus #3")
        return Command("focus_element", (_element_index(rest[0], verb),),
                       raw=raw)
    if verb == "press":
        if len(rest) == 1 and rest[0].startswith("#"):
            # Background mode: invoke UI Automation element #N.
            return Command("press_element",
                           (_element_index(rest[0], verb),), raw=raw)
        if len(rest) != 1:
            raise CommandError("press expects one key combo, e.g. press ctrl+t")
        combo = rest[0].lower()
        keys = combo.split("+")
        if not keys or any(not _KEY_RE.match(k) for k in keys):
            raise CommandError(f"press: invalid key combo {rest[0]!r}")
        return Command("press", (combo,), raw=raw)
    if verb == "wait":
        (ms,) = _ints(rest, 1, verb)
        if ms > 60_000:
            raise CommandError("wait: maximum is 60000 ms")
        return Command("wait", (ms,), raw=raw)
    if verb == "point":
        if len(rest) < 3:
            raise CommandError('point expects: point X Y "label"')
        x, y = _ints(rest[:2], 2, verb)
        return Command("point", (x, y), text=_quoted(rest[2:], verb), raw=raw)
    if verb == "circle":
        x, y, r = _ints(rest, 3, verb)
        if r == 0:
            raise CommandError("circle: radius must be > 0")
        return Command("circle", (x, y, r), raw=raw)
    if verb == "arrow":
        return Command("arrow", _ints(rest, 4, verb), raw=raw)
    if verb == "box":
        x1, y1, x2, y2 = _ints(rest, 4, verb)
        return Command("box", (x1, y1, x2, y2), raw=raw)
    if verb == "note":
        if len(rest) < 3:
            raise CommandError('note expects: note X Y "text"')
        x, y = _ints(rest[:2], 2, verb)
        return Command("note", (x, y), text=_quoted(rest[2:], verb), raw=raw)
    if verb in ("click_at_cursor", "double_at_cursor"):
        button = rest[0].lower() if rest else "left"
        if button not in BUTTONS or len(rest) > 1:
            raise CommandError(f"{verb} expects an optional button: {BUTTONS}")
        return Command(verb, (button,), raw=raw)
    raise CommandError(f"unknown command verb: {verb!r}")


GRAMMAR_HELP = """\
click X Y [left|right|middle]   double X Y        move X Y
drag X1 Y1 X2 Y2                scroll X Y DX DY  (DY negative = down)
type "text"                     press KEY[+KEY]   wait MS
open "app name" or "https://…"  say "short reply" point X Y "label"
press #N                        focus #N          type #N "text"
circle X Y R                    arrow X1 Y1 X2 Y2 box X1 Y1 X2 Y2
note X Y "text"                 done "summary\""""
# press/focus/type #N act on the numbered UI Automation element table and
# are the only acting verbs allowed in background mode (pointer stays put).
