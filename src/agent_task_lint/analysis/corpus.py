"""Answer the question "does the agent get told about X?".

A :class:`Corpus` wraps the instruction text and, optionally, the text of every
file the agent can see in its environment. Matching is deliberately lenient
(case-insensitive, whitespace-normalized, several renderings for numbers and
formats) so that the unstated-requirement rules only report literals that are
genuinely absent.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from functools import lru_cache

NUMBER_WORDS = {
    0: "zero",
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
    15: "fifteen",
    20: "twenty",
    30: "thirty",
    60: "sixty",
    100: "hundred",
}
ISO_MENTIONS = ("iso 8601", "iso-8601", "iso8601", "rfc 3339", "rfc3339", "rfc-3339")
ISO_SAMPLES = (
    "2026-01-31",
    "2026-01-31T09:30:00Z",
    "2026-01-31T09:30:00",
    "2026-01-31T09:30:00+00:00",
    "2026-01-31 09:30:00",
    "2026-01-31T09:30:00.123456Z",
)
STRFTIME_REGEX = {
    "Y": r"\d{4}",
    "y": r"\d{2}",
    "m": r"\d{1,2}",
    "d": r"\d{1,2}",
    "H": r"\d{1,2}",
    "I": r"\d{1,2}",
    "M": r"\d{2}",
    "S": r"\d{2}",
    "f": r"\d{1,6}",
    "j": r"\d{3}",
    "z": r"[+-]\d{2}:?\d{2}",
    "Z": r"[A-Za-z]+",
    "b": r"[A-Za-z]{3}",
    "B": r"[A-Za-z]+",
    "a": r"[A-Za-z]{3}",
    "A": r"[A-Za-z]+",
    "p": r"(?:AM|PM|am|pm)",
    "T": r"\d{2}:\d{2}:\d{2}",
    "F": r"\d{4}-\d{2}-\d{2}",
    "%": "%",
}
STRFTIME_HUMAN = {
    "Y": "YYYY",
    "y": "YY",
    "m": "MM",
    "d": "DD",
    "H": "HH",
    "I": "hh",
    "M": "MM",
    "S": "SS",
    "f": "ffffff",
    "%": "%",
}


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


@lru_cache(maxsize=4096)
def _token_pattern(token: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(token) + r"(?![A-Za-z0-9_-])", re.I)


class Corpus:
    """Text the agent is shown: the instruction, plus environment files if enabled."""

    def __init__(self, instruction: str, environment: Iterable[str] = ()) -> None:
        self.instruction = instruction
        self.environment = "\n".join(environment)
        self._texts = [t for t in (instruction, self.environment) if t]
        self._normalized = [normalize(t) for t in self._texts]

    def contains_text(self, value: str) -> bool:
        needle = normalize(value)
        return bool(needle) and any(needle in text for text in self._normalized)

    def contains_token(self, token: str) -> bool:
        pattern = _token_pattern(token)
        return any(pattern.search(text) for text in self._texts)

    def contains_number(self, value: float, context: str = "") -> bool:
        """Is the number stated? Small integers are everywhere in prose, so for exit codes,
        status codes, rounding and time limits the number must come with its context."""
        return any(
            any(pattern.search(text) for text in self._texts)
            for pattern in number_patterns(value, context)
        )

    def has_regex_example(self, pattern: str) -> bool:
        """True when the pattern itself, or text matching it, appears in the corpus."""
        if self.contains_text(pattern):
            return True
        body = re.sub(r"^(\^|\\A)", "", pattern)
        body = re.sub(r"(\$|\\Z|\\z)$", "", body)
        try:
            compiled = re.compile(body, re.MULTILINE)
        except re.error:
            return True
        if any(compiled.search(text) for text in self._texts):
            return True
        return self._mentions_iso() and any(re.fullmatch(body, s) for s in ISO_SAMPLES)

    def has_strftime_example(self, fmt: str) -> bool:
        if self.contains_text(fmt):
            return True
        human = strftime_human(fmt)
        if human and self.contains_text(human):
            return True
        return self.has_regex_example(strftime_to_regex(fmt))

    def _mentions_iso(self) -> bool:
        return any(any(m in text for m in ISO_MENTIONS) for text in self._normalized)


def _num(text: str) -> str:
    return r"(?<![\d.])" + re.escape(text) + r"(?![\d])"


def _plain_renderings(value: float) -> list[str]:
    out: list[str] = []
    if isinstance(value, float) and value.is_integer():
        out.append(str(int(value)))
    out += [repr(value), f"{value:g}"]
    if isinstance(value, float):
        out.append(f"{value:f}".rstrip("0").rstrip("."))
    return list(dict.fromkeys(out))


def number_patterns(value: float, context: str = "") -> list[re.Pattern[str]]:
    """Regexes that match the ways a number may be stated in prose for a given context."""
    plain = [_num(r) for r in _plain_renderings(value)]
    integral = isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    word = NUMBER_WORDS.get(int(value)) if integral else None
    either = "|".join(plain + ([rf"\b{word}\b"] if word else []))
    patterns: list[str] = []
    if context in ("exit code", "status code"):
        patterns.append(rf"\b(exit|exits|status|return|code)\b[^.\n]{{0,40}}?({either})")
    elif context == "rounding" and integral:
        unit = r"\s*(decimal|digit|places|dp\b)"
        patterns.append(rf"({either}){unit}")
        patterns.append(re.escape(f".{int(value)}f"))
    elif context == "time limit":
        patterns.append(rf"({either})\s*(s\b|sec|second)")
        if 0 < value < 1:
            millis = f"{value * 1000:g}"
            patterns.append(rf"{_num(millis)}\s*(ms\b|millisecond)")
    else:
        patterns += plain
        if word:
            patterns.append(rf"\b{word}\b")
        if isinstance(value, float) and 0 < abs(value) < 1:
            exponent = math.log10(abs(value))
            if abs(exponent - round(exponent)) < 1e-9:
                digits = -round(exponent)
                name = NUMBER_WORDS.get(digits, str(digits))
                for text in (f"1e-{digits}", f"1e-0{digits}", f"10^-{digits}", f"10**-{digits}"):
                    patterns.append(re.escape(text))
                patterns.append(rf"({digits}|{name})\s*decimal")
    return [_compiled(p) for p in patterns]


@lru_cache(maxsize=4096)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I)


def strftime_to_regex(fmt: str) -> str:
    parts: list[str] = []
    index = 0
    while index < len(fmt):
        char = fmt[index]
        if char == "%" and index + 1 < len(fmt):
            parts.append(STRFTIME_REGEX.get(fmt[index + 1], ".+?"))
            index += 2
            continue
        parts.append(re.escape(char))
        index += 1
    return "".join(parts)


def strftime_human(fmt: str) -> str | None:
    out: list[str] = []
    index = 0
    while index < len(fmt):
        char = fmt[index]
        if char == "%" and index + 1 < len(fmt):
            human = STRFTIME_HUMAN.get(fmt[index + 1])
            if human is None:
                return None
            out.append(human)
            index += 2
            continue
        out.append(char)
        index += 1
    return "".join(out)
