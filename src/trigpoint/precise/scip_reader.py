"""A small reader for SCIP index files (https://github.com/scip-code/scip).

SCIP is a protobuf format. We only need a handful of fields, so this decodes
the wire format directly instead of pulling in protobuf + generated code:

    Index        { 2: repeated Document documents }
    Document     { 1: relative_path, 2: repeated Occurrence occurrences,
                   3: repeated SymbolInformation symbols, 4: language }
    Occurrence   { 1: repeated int32 range (packed), 2: symbol, 3: symbol_roles,
                   7: repeated int32 enclosing_range }
    SymbolInformation { 1: symbol, 4: repeated Relationship relationships, 6: display_name }
    Relationship { 1: symbol, 2: is_reference, 3: is_implementation,
                   4: is_type_definition, 5: is_definition }

Ranges are [start_line, start_char, end_char] or
[start_line, start_char, end_line, end_char], zero-based.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ROLE_DEFINITION = 0x1
ROLE_IMPORT = 0x2


@dataclass
class Occurrence:
    line: int  # zero-based
    col: int
    end_col: int
    symbol: str
    roles: int


@dataclass
class Relationship:
    symbol: str
    is_implementation: bool = False
    is_reference: bool = False


@dataclass
class SymbolInfo:
    symbol: str
    display_name: str = ""
    relationships: list[Relationship] = field(default_factory=list)


@dataclass
class Document:
    path: str
    language: str = ""
    occurrences: list[Occurrence] = field(default_factory=list)
    symbols: list[SymbolInfo] = field(default_factory=list)


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def _fields(buf: bytes):
    """Yield (field number, wire type, value) for one message."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 2:
            ln, i = _varint(buf, i)
            v = buf[i:i + ln]
            i += ln
        elif wt == 1:
            v = buf[i:i + 8]
            i += 8
        elif wt == 5:
            v = buf[i:i + 4]
            i += 4
        else:  # groups are not used by SCIP
            raise ValueError(f"unsupported wire type {wt}")
        yield num, wt, v


def _packed(v, wt) -> list[int]:
    if wt == 0:
        return [v]
    out, i = [], 0
    while i < len(v):
        x, i = _varint(v, i)
        out.append(x)
    return out


def _occurrence(buf: bytes) -> Occurrence | None:
    rng: list[int] = []
    symbol, roles = "", 0
    for num, wt, v in _fields(buf):
        if num == 1:
            rng.extend(_packed(v, wt))
        elif num == 2:
            symbol = v.decode("utf-8", "replace")
        elif num == 3:
            roles = v
    if len(rng) == 3:
        return Occurrence(rng[0], rng[1], rng[2], symbol, roles)
    if len(rng) == 4:
        return Occurrence(rng[0], rng[1], rng[3] if rng[2] == rng[0] else rng[1], symbol, roles)
    return None


def _symbol_info(buf: bytes) -> SymbolInfo:
    info = SymbolInfo("")
    for num, _, v in _fields(buf):
        if num == 1:
            info.symbol = v.decode("utf-8", "replace")
        elif num == 6:
            info.display_name = v.decode("utf-8", "replace")
        elif num == 4:
            rel = Relationship("")
            for n2, _, v2 in _fields(v):
                if n2 == 1:
                    rel.symbol = v2.decode("utf-8", "replace")
                elif n2 == 2:
                    rel.is_reference = bool(v2)
                elif n2 == 3:
                    rel.is_implementation = bool(v2)
            info.relationships.append(rel)
    return info


def read_index(path: Path):
    """Yield the documents of a SCIP index file."""
    data = path.read_bytes()
    for num, wt, v in _fields(data):
        if num != 2 or wt != 2:
            continue
        doc = Document("")
        for n2, _, v2 in _fields(v):
            if n2 == 1:
                doc.path = v2.decode("utf-8", "replace")
            elif n2 == 2:
                occ = _occurrence(v2)
                if occ is not None:
                    doc.occurrences.append(occ)
            elif n2 == 3:
                doc.symbols.append(_symbol_info(v2))
            elif n2 == 4:
                doc.language = v2.decode("utf-8", "replace")
        yield doc


def is_local(symbol: str) -> bool:
    return symbol.startswith("local ")
