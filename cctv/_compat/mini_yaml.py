"""Tiny YAML-subset reader — fallback when PyYAML is unavailable.

Supports exactly what ``config.yaml`` uses:

* nested block mappings via indentation
* block sequences (``- item``, including sequence-of-mapping)
* flow lists ``[a, b]`` and flow maps ``{k: v}``
* scalars: ints, floats, booleans, quoted/plain strings, ``[]``/``{}``
* ``#`` comments and blank lines

It deliberately rejects anchors/tags/multiline strings. Exposes the familiar
``safe_load(text)`` API so callers can't tell the difference.
"""

from __future__ import annotations

import ast
import re
from typing import Any, List, Tuple

_BOOL_TRUE = {"true", "yes", "on"}
_BOOL_FALSE = {"false", "no", "off"}
_NULL_LIKE = {"", "~", "null", "Null", "NULL"}

_LINE_RE = re.compile(r"^( *)(?:-\s+(.*)|([^:]+):\s*(.*?))\s*$")


def _scalar(token: str) -> Any:
    token = token.strip()
    low = token.lower()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    if low in _NULL_LIKE:
        return None
    if token.startswith("["):
        try:
            return ast.literal_eval(token)
        except (ValueError, SyntaxError):
            return [_scalar(part) for part in token[1:-1].split(",")] \
                if token.endswith("]") else token
    if token.startswith("{") and token.endswith("}"):
        try:
            return ast.literal_eval(token)
        except (ValueError, SyntaxError):
            out = {}
            for part in token[1:-1].split(","):
                if ":" in part:
                    k, _, v = part.partition(":")
                    out[_scalar(k)] = _scalar(v)
            return out
    if token[:1] in "\"'" and token.endswith(token[0]):
        return token[1:-1]
    try:
        return int(token)
    except ValueError:
        pass
    try:
        return float(token)
    except ValueError:
        pass
    return token


def _strip_comment(line: str) -> str:
    """Drop trailing ``# comment`` outside quotes/brackets."""
    depth = 0
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "#" and depth == 0 and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _logical_lines(text: str) -> List[Tuple[int, str]]:
    out = []
    for raw in text.splitlines():
        stripped = _strip_comment(raw.expandtabs(2))
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        out.append((indent, stripped.strip()))
    return out


def safe_load(text: str) -> Any:
    lines = _logical_lines(text or "")
    if not lines:
        return None
    node, pos = _parse_block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise ValueError(f"Unexpected trailing content near line {pos + 1}")
    return node


def _parse_block(lines: List[Tuple[int, str]], pos: int, indent: int):
    """Parse mapping-or-sequence starting at ``pos`` with given indent."""
    container_is_seq = lines[pos][1].startswith("- ") or lines[pos][1] == "-"
    seq_out: list = []
    map_out: dict = {}

    while pos < len(lines):
        ind, content = lines[pos]
        if ind < indent:
            break
        if ind > indent:
            raise ValueError(f"Bad indentation at logical line {pos + 1}: {content!r}")

        if content.startswith("- ") or content == "-":
            if not container_is_seq:
                # A sequence nested under a mapping key at the same indent
                # (valid YAML: `key:` followed by `- item` lines). Attach it
                # to the pending key and absorb the whole sequence.
                last_key = next(reversed(map_out)) if map_out else None
                if last_key is None or map_out[last_key] is not None:
                    raise ValueError(
                        "Cannot mix sequence and mapping at one level")
                child, pos = _parse_block(lines, pos, ind)
                map_out[last_key] = child
                continue
            inner = content[2:].strip()
            pos += 1
            if not inner:
                # nested block belonging to this dash
                if pos < len(lines) and lines[pos][0] > ind:
                    child_indent = lines[pos][0]
                    child, pos = _parse_block(lines, pos, child_indent)
                    seq_out.append(child)
                else:
                    seq_out.append(None)
            elif ":" in inner and not inner.startswith(("\"", "'", "{", "[")):
                # inline start of a mapping: '- key: value'
                key, _, val = inner.partition(":")
                item_map = {_scalar(key): _scalar(val)}
                if pos < len(lines) and lines[pos][0] > ind:
                    child_indent = lines[pos][0]
                    child, pos = _parse_block(lines, pos, child_indent)
                    if isinstance(child, dict):
                        item_map.update(child)
                    else:
                        raise ValueError("Sequence item mixing map and list")
                seq_out.append(item_map)
            else:
                seq_out.append(_scalar(inner))
        else:
            if container_is_seq:
                # continuation keys of a mapping begun by a preceding '- k: v'
                if seq_out and isinstance(seq_out[-1], dict):
                    key, sep, val = content.partition(":")
                    if not sep:
                        raise ValueError(f"Expected ':' in {content!r}")
                    key_obj = _scalar(key.strip())
                    val = val.strip()
                    pos += 1
                    if val:
                        seq_out[-1][key_obj] = _scalar(val)
                    elif pos < len(lines) and lines[pos][0] > ind:
                        child_indent = lines[pos][0]
                        child, pos = _parse_block(lines, pos, child_indent)
                        seq_out[-1][key_obj] = child
                    else:
                        seq_out[-1][key_obj] = None
                    continue
                raise ValueError("Mapping keys mixed into a sequence")
            key, sep, val = content.partition(":")
            if not sep:
                raise ValueError(f"Expected ':' in {content!r}")
            key_obj = _scalar(key.strip())
            val = val.strip()
            pos += 1
            if val:
                map_out[key_obj] = _scalar(val)
            elif pos < len(lines) and lines[pos][0] > ind:
                child_indent = lines[pos][0]
                child, pos = _parse_block(lines, pos, child_indent)
                map_out[key_obj] = child
            else:
                map_out[key_obj] = None

    return (seq_out if container_is_seq else map_out), pos
