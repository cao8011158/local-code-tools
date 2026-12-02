"""Normalize search queries using the configured DOC terminology table."""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

_START = "<!-- retrieval-terms:start -->"
_END = "<!-- retrieval-terms:end -->"
_HEADER = ("中文标准名", "English standard", "代码标识", "搜索别名", "权威定义")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_BEFORE_WORD = r"(?<![A-Za-z0-9_])(?<![A-Za-z0-9_]\.)"
_AFTER_WORD = r"(?![A-Za-z0-9_]|\.[A-Za-z0-9_])"
_INLINE_CODE = r"(?<!`)(?P<ticks>`+)[^\r\n]*?(?P=ticks)(?!`)"


@dataclass(frozen=True)
class _Terminology:
    """Compiled substitutions for one revision of a DOC terminology table."""

    pattern: re.Pattern[str]
    translations: dict[str, tuple[str, str]]


def _cells(path: Path, line_number: int, line: str) -> tuple[str, ...]:
    """Read the five cells of a pipe-delimited terminology row."""
    line = line.strip()
    if not (line.startswith("|") and line.endswith("|")):
        raise ValueError(f"{path}:{line_number}: expected a Markdown terminology table row")
    cells = tuple(cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1]))
    if len(cells) != len(_HEADER):
        raise ValueError(f"{path}:{line_number}: expected five terminology table columns")
    return cells


def _entries(cell: str) -> list[str]:
    """Split a list of terms, accepting empty cells and the Markdown dash placeholder."""
    return [item.strip() for item in cell.split("；") if item.strip() not in {"", "—"}]


def _key(term: str) -> str:
    """Use a common case and horizontal whitespace for alias lookup."""
    return re.sub(r"[ \t]+", " ", term).casefold()


def _bounded_pattern(term: str) -> str:
    """Protect ASCII word and dotted identifier boundaries while allowing Chinese prose."""
    body = r"[ \t]+".join(re.escape(part) for part in term.split(" "))
    before = _BEFORE_WORD if term[0].isascii() and term[0].isalnum() else ""
    after = _AFTER_WORD if term[-1].isascii() and term[-1].isalnum() else ""
    return before + body + after


@lru_cache(maxsize=16)
def _load(path: Path, signature: tuple[int, ...]) -> _Terminology:
    """Read and compile a marked table for the supplied file revision."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot read terminology table {path}: {exc}") from exc
    starts = [i for i, line in enumerate(lines) if line.strip() == _START]
    ends = [i for i, line in enumerate(lines) if line.strip() == _END]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError(f"{path}: expected one ordered retrieval-terms marker pair")
    rows = [_cells(path, i + 1, lines[i]) for i in range(starts[0] + 1, ends[0])]
    if (
        len(rows) < 3
        or rows[0] != _HEADER
        or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1])
    ):
        raise ValueError(f"{path}:{starts[0] + 2}: invalid terminology table header or no entries")

    translations: dict[str, tuple[str, str]] = {}
    identifiers: set[str] = set()
    origins: dict[str, int] = {}
    for line_number, (zh, en, code, aliases, definition) in enumerate(rows[2:], starts[0] + 4):
        if any(cell in {"", "—"} for cell in (zh, en, definition)):
            raise ValueError(f"{path}:{line_number}: standard names and authority are required")
        for identifier in _entries(code):
            if identifier.startswith("`") and identifier.endswith("`"):
                identifier = identifier[1:-1]
            if not _IDENTIFIER.fullmatch(identifier):
                raise ValueError(f"{path}:{line_number}: invalid code identifier {identifier!r}")
            identifiers.add(identifier)
        for term in (zh, en, *_entries(aliases)):
            key = _key(term)
            if key in translations and translations[key] != (zh, en):
                first = origins[key]
                raise ValueError(
                    f"{path}:{line_number}: ambiguous term {term!r} (first at {first})"
                )
            translations[key] = (zh, en)
            origins.setdefault(key, line_number)

    patterns = [_INLINE_CODE]
    if identifiers:
        codes = "|".join(
            re.escape(item) for item in sorted(identifiers, key=lambda s: (-len(s), s))
        )
        patterns.append(f"{_BEFORE_WORD}(?:{codes}){_AFTER_WORD}")
    aliases = "|".join(
        _bounded_pattern(term) for term in sorted(translations, key=len, reverse=True)
    )
    patterns.append(f"(?P<term>(?i:{aliases}))")
    return _Terminology(re.compile("|".join(patterns)), translations)


def normalize_query(path: Path, query: str, *, language: Literal["en", "zh"]) -> str:
    """Replace known terms in one pass and preserve code and other query text.

    Read the exact configured path on the first query or when its file signature changes.
    Raise ValueError with the path if the terminology table is unavailable or malformed.
    """
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError(f"Cannot read terminology table {path}: {exc}") from exc
    signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    table = _load(path, signature)
    column = 1 if language == "en" else 0

    def replace(match: re.Match[str]) -> str:
        """Leave a code match as it appeared and render a matched term in the target language."""
        term = match.group("term")
        names = table.translations.get(_key(term)) if term is not None else None
        if names is None:
            return match.group()
        return names[column]

    return table.pattern.sub(replace, query)
