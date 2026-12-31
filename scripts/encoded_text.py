"""Review Unicode SQL, JSON and TOML as text without running or rewriting the source."""
from __future__ import annotations

from bisect import bisect_left
import codecs
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Final, NamedTuple, TypedDict

from snapshot import Change, Hunk


TEXT_EXTENSIONS: Final = (
    ".sql", ".tsql", ".psql", ".pgsql", ".plsql", ".mysql", ".mssql", ".sqlcmd",
    ".ddl", ".dml", ".pks", ".pkb", ".hql",
    ".json", ".jsonc", ".json5", ".jsonl", ".ndjson", ".geojson", ".webmanifest", ".toml",
)
SAMPLE_BYTES: Final = 4096
MAX_LINE_PAIRS: Final = 65_536
CONTROLS: Final = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\ufffe\uffff]")


def structured_file(path: str) -> bool:
    return path.lower().endswith(TEXT_EXTENSIONS)


def wide_encoding(sample: bytes) -> str | None:
    """Recognize a BOM or consistent alternating NULs in unmarked text."""
    if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return None
    if sample.startswith(codecs.BOM_UTF16_LE):
        return "utf-16-le"
    if sample.startswith(codecs.BOM_UTF16_BE):
        return "utf-16-be"
    sample = sample[:SAMPLE_BYTES]
    even, odd = sample[::2].count(0), sample[1::2].count(0)
    # At least four ASCII characters and a clear byte order are required
    # before trying strict decoding of a BOM-less file.
    if max(even, odd) < max(4, len(sample) // 4) or min(even, odd) * 8 > max(even, odd):
        return None
    return "utf-16-le" if odd > even else "utf-16-be"


def encoding_name(codec: str) -> str:
    return {"utf-16-le": "UTF-16 LE", "utf-16-be": "UTF-16 BE", "utf-8": "UTF-8"}[codec]


def decode_text(raw: bytes, codec: str, *, first: bool = True) -> str:
    return _checked_text(raw.decode(codec), first)


def _checked_text(text: str, first: bool) -> str:
    if CONTROLS.search(text):
        raise UnicodeError("Binary data in text.")
    return text.removeprefix("\ufeff") if first else text


class TextPreview(TypedDict):
    text: str
    encoding: str


@dataclass(slots=True)
class EncodedPage:
    """Validate the whole byte stream, keeping only one requested page of text."""
    codec: str | None = None
    decoder: codecs.IncrementalDecoder | None = None
    text: str = ""

    def read(self, block: bytes, selected: bool) -> None:
        if not block:
            return
        first = self.decoder is None
        if self.decoder is None:
            self.codec = wide_encoding(block) or "utf-8"
            self.decoder = codecs.getincrementaldecoder(self.codec)()
        value = _checked_text(self.decoder.decode(block), first)
        if selected:
            self.text = value

    def finish(self) -> TextPreview:
        if self.decoder is not None:
            self.decoder.decode(b"", final=True)
        return TextPreview(text=self.text, encoding=encoding_name(self.codec) if self.codec else "")


def large_text(change: Change) -> Change:
    return {**change, "view": "encoded", "note": "Large text file"}


def _lines(text: str) -> list[str]:
    # Include the exact line terminator in the comparison, but omit it
    # from the text handed to the viewer, just like a parsed Git patch.
    parts = text.split("\n")
    last = parts.pop()
    lines = [line + "\n" for line in parts]
    if last:
        lines.append(last)
    return lines


def _visible(lines: list[str]) -> list[str]:
    return [line.removesuffix("\n").removesuffix("\r") for line in lines]


@dataclass(frozen=True, slots=True)
class _Match:
    old: int
    new: int
    previous: _Match | None


def _anchors(old: list[str], new: list[str]) -> Iterator[tuple[int, int]]:
    # Long generated files can repeat GO or the same INSERT thousands
    # of times. Pair equal occurrences in order, then keep the longest
    # increasing sequence of positions. This bounds matching to O(n log n).
    positions: dict[str, list[int]] = {}
    for index in reversed(range(len(new))):
        positions.setdefault(new[index], []).append(index)
    ends: list[int] = []
    chains: list[_Match] = []
    for left, line in enumerate(old):
        available = positions.get(line)
        if not available:
            continue
        right = available.pop()
        length = bisect_left(ends, right)
        match = _Match(left, right, chains[length - 1] if length else None)
        if length == len(ends):
            ends.append(right)
            chains.append(match)
            continue
        ends[length] = right
        chains[length] = match

    last = chains[-1] if chains else None
    matches: list[tuple[int, int]] = []
    while last is not None:
        matches.append((last.old, last.new))
        last = last.previous
    yield from reversed(matches)


class _Edit(NamedTuple):
    old_start: int
    old_end: int
    new_start: int
    new_end: int


def _edits(old: list[str], new: list[str]) -> Iterator[_Edit]:
    # Trim common ends before comparing the changed region.
    start = 0
    left, right = len(old), len(new)
    while start < min(left, right) and old[start] == new[start]:
        start += 1
    while min(left, right) > start and old[left-1] == new[right-1]:
        left -= 1
        right -= 1
    if start == left == right:
        return
    if start == left or start == right:
        yield _Edit(start, left, start, right)
        return

    before, after = old[start:left], new[start:right]
    if len(before) * len(after) <= MAX_LINE_PAIRS:
        # Repeated lines are meaningful even in small files.
        matcher = SequenceMatcher(None, before, after, autojunk=False)
        yield from (_Edit(start+a, start+b, start+c, start+d)
                    for op, a, b, c, d in matcher.get_opcodes() if op != "equal")
        return

    a = b = start
    for x, y in _anchors(before, after):
        if start+x > a or start+y > b:
            yield _Edit(a, start+x, b, start+y)
        a, b = start+x+1, start+y+1
    if left > a or right > b:
        yield _Edit(a, left, b, right)


def _endings(lines: list[str], hunks: list[Hunk], side: int) -> list[int]:
    return [n for starts, edits in hunks
            for n in range(starts[side], starts[side] + len(edits[side]))
            if lines[n-1].endswith(("\r\n", "\r"))]


def _line_count(text: str) -> int:
    return text.count("\n") + int(bool(text) and not text.endswith("\n"))


def decode_change(change: Change, before: bytes, after: bytes, line_limit: int, *, detail: bool) -> Change | None:
    left, right = wide_encoding(before), wide_encoding(after)
    if not left and not right and change.get("view") != "bytes":
        return None
    try:
        previous = decode_text(before, left or "utf-8")
        current = decode_text(after, right or "utf-8")
    except UnicodeError:
        return None
    old_count, new_count = _line_count(previous), _line_count(current)
    if old_count + new_count > line_limit:
        return large_text(change)

    result = change.copy()
    if not detail and (not previous or not current):
        result["counts"] = (new_count, old_count)
        return result
    old, new = _lines(previous), _lines(current)
    edits = list(_edits(old, new))
    added = sum(edit.new_end - edit.new_start for edit in edits)
    removed = sum(edit.old_end - edit.old_start for edit in edits)
    result["counts"] = (added, removed)
    if not detail:
        return result
    hunks: list[Hunk] = [((a + 1, c + 1), (_visible(old[a:b]), _visible(new[c:d]))) for a, b, c, d in edits]
    result.pop("view", None)
    result.update(note=None, hunks=hunks)
    formats = [encoding_name(codec or "utf-8") for raw, codec in ((before, left), (after, right)) if raw]
    result["encoding"] = " → ".join(dict.fromkeys(formats))
    if not hunks and change["kind"] in ("A", "D"):
        result["note"] = "Empty file"
        return result
    if not hunks:
        result["note"] = "Encoding changed" if before != after else "No text changes"
        return result

    if change["kind"] == "M":
        result["decodedBase"] = _visible(old)
    missing = [bool(text) and not text.endswith("\n") for text in (previous, current)]
    if any(missing):
        result["noNewline"] = missing
    carriage_returns = [_endings(old, hunks, 0), _endings(new, hunks, 1)]
    if 0 < sum(map(len, carriage_returns)) < added + removed:
        result["crlf"] = carriage_returns
    return result
