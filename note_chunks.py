#!/usr/bin/env python3
"""Form inspectable retrieval units from vault Markdown.

Processing is shared; formation is selected by note structure. A Problem Note
contributes its complete problem identity and normally one contextualized
conjecture. Long conjectures fall back through authored blocks before token
windows. Other notes retain heading-aware authored blocks.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from problem_half import parse_note  # noqa: E402

WIKILINK = re.compile(r"\[\[([^\]\|#]+)")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
LIST_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+\S")
FENCE = re.compile(r"^\s*```")
THEMATIC = re.compile(r"^\s*---\s*$")

# Two different questions were being answered by one flat list per tool, which
# is why four of them had drifted apart. Kept separate so a difference between
# tools is either explained or visibly a defect.
#
# Folders that structurally never hold authored notes. This is a fact about the
# vault's layout, not a policy, so no tool has a reason to differ — one that
# does is a bug. (`Neighbour Retrieval.md`'s `## Exempt` currently names the
# same four, but that is a configurable retrieval choice which happens to
# coincide; it is loaded and validated from Markdown, not from here.)
NON_NOTE_FOLDERS = (".obsidian", ".trash", ".perspirator", ".interest", "Attachments")

# Basic Memory's corpus. Whether it is in scope is a real corpus choice: the
# neighbour index includes it deliberately, while a tool that maps or writes
# root vault notes excludes it. Every exclusion of it should say why.
MEMORY_FOLDER = "memory"

DEFAULT_EXCLUDES = NON_NOTE_FOLDERS
DEFAULT_MAX_TOKENS = 256
FORMATION = {
    "problem": "identity-and-contextual-conjecture",
    "non-problem": "authored-blocks",
    "oversize": "authored-boundaries-then-token-windows",
    "embedding-oversize": "mean-pooled-token-windows",
    # Declared so an index formed under older rules refuses to refresh
    # rather than keep units these rules would no longer form.
    "empty-problem": "title-as-problem",
    "embedded-data": "payload-replaced-before-counting",
}


_FENCE_MARKER = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def unfenced_lines(text):
    """Blank fenced examples while preserving line positions for readers of instruction notes."""
    fence = None
    for line in text.splitlines():
        marker = _FENCE_MARKER.match(line)
        if fence:
            if (marker and marker.group(1)[0] == fence[0]
                    and len(marker.group(1)) >= len(fence)
                    and not marker.group(2).strip()):
                fence = None
            yield ""
        elif marker:
            fence = marker.group(1)
            yield ""
        else:
            yield line


def read_note(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeError as error:
        raise ValueError(f"note is not valid UTF-8: {path}") from error
    except OSError:
        return None


def extract_links(text):
    """Unique wikilink targets, first-seen order."""
    seen = {}
    for match in WIKILINK.finditer(text):
        target = match.group(1).strip()
        if target:
            seen.setdefault(target, None)
    return list(seen)


def _strip_yaml_comment(value):
    """Strip an unquoted YAML '# ...' inline comment."""
    value = value.strip()
    if not value:
        return value
    if value.startswith("[") and "]" in value:
        end = value.rfind("]") + 1
        if value[end:].lstrip().startswith("#"):
            return value[:end]
        if end == len(value):
            return value
    if value[0] in "'\"":
        quote = value[0]
        escaped = False
        for idx in range(1, len(value)):
            ch = value[idx]
            if escaped:
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif quote == "'" and ch == "'" and value[idx + 1:idx + 2] == "'":
                escaped = True
            elif ch == quote:
                tail = value[idx + 1:].lstrip()
                if not tail or tail.startswith("#"):
                    return value[:idx + 1]
                break
        return value
    match = re.search(r"(?:^|\s)#", value)
    if match:
        return value[:match.start()].rstrip()
    return value


def _scalar(value):
    """A YAML plain or quoted scalar's text, without a YAML dependency."""
    value = _strip_yaml_comment(value)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        if value[0] == "'":
            value = value[1:-1].replace("''", "'").strip()
        else:
            try:
                value = json.loads(value).strip()
            except ValueError:
                value = value[1:-1].strip()
    return value


def frontmatter_entries(fm):
    """Top-level frontmatter keys in authored order, without a YAML dependency.

    Yields ``(key, inline, items, other)``: the raw text after the colon, the
    raw text of each block-sequence item beneath the key (indented or not, as
    YAML allows) and any other nonblank lines beneath it, such as a nested
    mapping. The one structural reader for list-valued keys; each caller
    interprets its own key.
    """
    lines = (fm or "").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        key, colon, inline = line.partition(":")
        if line[:1].isspace() or line.startswith("-") or not colon:
            continue
        items, other = [], []
        while i < len(lines) and (lines[i].startswith("-") or not lines[i][:1].strip()):
            item = lines[i].strip()
            if item.startswith("- ") or item == "-":
                items.append(item[1:].strip())
            elif item and not item.startswith("#"):
                other.append(item)
            i += 1
        yield _scalar(key), inline.strip(), items, other


_YAML_NULL = ("", "~", "null", "Null", "NULL")


def _entries(inline, items):
    """A key's authored entries, still quoted: a flow list's parts, the inline
    scalar, or the block items under an empty or null value."""
    inline = _strip_yaml_comment(inline)
    if inline.startswith("[") and inline.endswith("]"):
        # A comma inside a quoted title/alias is content, not a list boundary.
        parts, start, quote, escaped = [], 1, None, False
        for i in range(1, len(inline)-1):
            ch = inline[i]
            if escaped:
                escaped = False
            elif quote == '"' and ch == '\\':
                escaped = True
            elif quote:
                if quote == "'" and ch == "'" and inline[i+1:i+2] == "'":
                    escaped = True
                elif ch == quote:
                    quote = None
            elif ch in "\"'" and not inline[start:i].strip():
                quote = ch
            elif ch == ',':
                parts.append(inline[start:i].strip())
                start = i + 1
        if quote:
            return [inline]  # malformed value; never invent shorter entries
        parts.append(inline[start:-1].strip())
        return parts if parts[-1] else parts[:-1]
    return items if inline in _YAML_NULL else [inline, *items]


def _values(inline, items):
    """A key's scalar values. An unquoted null is YAML's empty value, as in
    Interest; a quoted "null" is text."""
    return [_scalar(entry) for entry in _entries(inline, items) if entry not in _YAML_NULL]


def _deck_entries(inline, items, other):
    """Reject non-text category values instead of inventing deck names."""
    if other:
        return None
    values = []
    for entry in _entries(inline, items):
        value = _strip_yaml_comment(entry)
        if (value in _YAML_NULL or value in ("true", "True", "TRUE", "false", "False", "FALSE")
                or value.startswith(("{", "[")) or (": " in value and not value.startswith(("'", '"')))
                or re.fullmatch(r"[+-]?(?:0x[\da-fA-F]+|0o[0-7]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", value)):
            return None
        values.append(_scalar(value))
    return values


def projection_fields(fm):
    """The frontmatter keys that decide a note's Anki projection.

    Mirrors Interest's scanner, which owns the rule: any ``collection:`` key
    (even empty) or ``exclude_resurface: true`` withdraws the note from Anki;
    ``category:`` names one deck as a string or a one-item list, and absence
    means Default. Returns ``{"category", "category_error", "collection",
    "exclude_resurface"}`` where ``collection`` is None when the key is absent
    and a string (possibly empty) when present.
    """
    fields = {
        "category": None,
        "category_error": None,
        "collection": None,
        "exclude_resurface": False,
    }
    seen = set()
    for key, inline, items, other in frontmatter_entries(fm):
        if key and not key.startswith("#"):
            # Interest's YAML parser rejects a repeated key, and with it the
            # whole discovery, so the note has no deck at all.
            if key in seen:
                fields["category_error"] = (
                    f"frontmatter repeats the key {key}: Interest rejects the note")
            seen.add(key)
        if key not in ("category", "collection", "exclude_resurface"):
            continue
        if key == "exclude_resurface":
            raw = _strip_yaml_comment(inline)
            if not items and raw in ("true", "True", "TRUE"):
                fields["exclude_resurface"] = True
            continue
        values = _values(inline, items) if key == "collection" else _deck_entries(inline, items, other)
        if values is None:
            fields["category_error"] = "category must name one deck as text"
            continue
        names = list(dict.fromkeys(name for name in values if name))
        if key == "collection":
            fields["collection"] = names[0] if names else ""
        elif len(names) == 1 and fields["category"] is None:
            fields["category"] = names[0]
        elif len(names) > 1:
            fields["category_error"] = "category must name one deck"
    return fields


def parent_links(fm):
    """Distinct up: parents in authored order."""
    up = [link for key, inline, items, _ in frontmatter_entries(fm) if key == "up"
          for value in [inline, *items] for link in extract_links(value)]
    return list(dict.fromkeys(up))


CRITICISMS_KEY = "criticisms"
_WHOLE_LINK = re.compile(r"^\[\[([^\]|]+)(?:\|[^\]]+)?\]\]$")
_CRITICISMS_SHAPE = 'criticisms must be links to notes, like "[[Note]]"'


def criticism_targets(fm):
    """Link targets in ``criticisms:``, or the reason the property is unusable.

    Interest's ``CardCriticisms.parse`` owns the rule and
    ``fixtures/criticisms_conformance.json`` pins this reader to it: each
    entry is one whole ``[[link]]``; null and blank entries are skipped; any
    other entry makes the whole property an error rather than a shorter list,
    because dropping an objection would claim it is not there. Returns
    ``(targets, error)``; a target keeps any ``#heading`` it names.
    """
    entries = [entry[1:] for entry in frontmatter_entries(fm) if entry[0] == CRITICISMS_KEY]
    if not entries:
        return [], None
    if len(entries) > 1:
        return [], "frontmatter repeats the key criticisms: Interest rejects the note"
    inline, items, other = entries[0]
    if other:  # a nested mapping, which Interest also refuses
        return [], _CRITICISMS_SHAPE
    targets = []
    for value in _values(inline, items):
        if not value:
            continue
        match = _WHOLE_LINK.match(value)
        target = match.group(1).strip() if match else ""
        if not target:
            return [], _CRITICISMS_SHAPE
        targets.append(target)
    return targets, None


def frontmatter_fields(text):
    """Every top-level ``key: value`` in the frontmatter block, as text."""
    fm = parse_note(text)["frontmatter"]
    if fm is None:
        return {}
    out = {}
    for key, inline, items, _ in frontmatter_entries(fm):
        cleaned_inline = _strip_yaml_comment(inline)
        if items:
            out[key] = ", ".join(_values(cleaned_inline, items))
        elif cleaned_inline in _YAML_NULL:
            out[key] = ""
        else:
            out[key] = _scalar(cleaned_inline)
    return out


def section(text, heading):
    """Lines under a ``##`` heading, up to the next heading, ignoring code fences."""
    out, collecting = [], False
    for line in unfenced_lines(text.replace("\r\n", "\n").replace("\r", "\n")):
        if line.startswith("## ") or line.startswith("# "):
            collecting = line.strip().lower() == heading.lower()
            continue
        if collecting:
            out.append(line)
    return "\n".join(out).strip()


def bullets(body):
    return [b.strip()[2:].strip() for b in body.split("\n")
            if b.strip().startswith("- ")]


def _blocks(body):
    """Return ``(start, text)`` authored blocks; multi-line lists stay whole."""
    lines = body.split("\n")
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1

    blocks, current, start, in_fence = [], [], None, False

    def flush():
        nonlocal current, start
        if current and "\n".join(current).strip():
            blocks.append((start, "\n".join(current).strip()))
        current, start = [], None

    for idx, line in enumerate(lines):
        if FENCE.match(line):
            in_fence = not in_fence
            if start is None:
                start = offsets[idx]
            current.append(line)
            if not in_fence:
                flush()
            continue
        if in_fence:
            current.append(line)
            continue
        if not line.strip():
            flush()
            continue
        if line.strip() == "***" or THEMATIC.match(line):
            flush()
            blocks.append((offsets[idx], line.strip()))
            continue
        if LIST_ITEM.match(line) and current and LIST_ITEM.match(current[0] or ""):
            flush()
        if start is None:
            start = offsets[idx]
        current.append(line)
    flush()
    return blocks


# An embedded image or file (``data:<type>;base64,...``) is bytes, not prose.
# Counted and embedded as text it dominated a note's units (one 2.4 MB note
# formed a 512,607-character unit and stalled every index refresh) while
# offering nothing a question could match. Units keep their source offsets and
# lose only the payload, so provenance still points at the real span.
INLINE_DATA = re.compile(r"(data:[\w.+-]+/[\w.+-]+;base64,)[A-Za-z0-9+/=]{64,}")


def without_inline_data(text):
    return INLINE_DATA.sub("\\1\u2026", text) if text else text


def rough_token_length(text):
    """Deterministic fallback used outside the embedding runtime."""
    return len(re.findall(r"\w+|[^\w\s]", text, re.UNICODE)) + 2


def _trimmed_span(full_text, start, end):
    raw = full_text[start:end]
    left = len(raw) - len(raw.lstrip())
    right = len(raw.rstrip())
    return start + left, start + right, raw.strip()


def _unit(path, vault_root, text, start, end, side, unit, strategy,
          heading=None, embedding_text=None):
    rel = path.relative_to(vault_root).as_posix()
    text = without_inline_data(text)
    embedding_text = without_inline_data(embedding_text)
    return {
        "note": rel,
        "stem": path.stem,
        "heading": list(heading or []),
        "start": start,
        "end": end,
        "text": text,
        "embedding_text": embedding_text if embedding_text is not None else text,
        "side": side,
        "unit": unit,
        "strategy": strategy,
        "corpus": "memory" if rel == "memory" or rel.startswith("memory/") else "vault",
        "links": extract_links(text),
    }


def _heading_blocks(body, absolute_start):
    """Authored content blocks with their enclosing heading paths."""
    out, headings = [], []
    for rel_start, block in _blocks(body):
        head = HEADING.match(block)
        if head:
            level = len(head.group(1))
            headings = [(old_level, title) for old_level, title in headings
                        if old_level < level]
            headings.append((level, head.group(2).strip()))
            continue
        if block in ("***", "---"):
            continue
        out.append({"start": absolute_start + rel_start,
                    "end": absolute_start + rel_start + len(block),
                    "text": block, "heading": [title for _, title in headings]})
    return out


def _windows(full_text, start, end, budget, token_length):
    """Last-resort whitespace windows whose text stays slice-inspectable."""
    out = []
    cursor = start
    while cursor < end:
        while cursor < end and full_text[cursor].isspace():
            cursor += 1
        if cursor >= end:
            break
        lo, hi, best = cursor + 1, end, cursor + 1
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate_end = mid
            if mid < end:
                gap = full_text.rfind(" ", cursor, mid + 1)
                newline = full_text.rfind("\n", cursor, mid + 1)
                boundary = max(gap, newline)
                if boundary > cursor:
                    candidate_end = boundary
            candidate = full_text[cursor:candidate_end].strip()
            if candidate and token_length(candidate) <= budget:
                best = candidate_end
                lo = mid + 1
            else:
                hi = mid - 1
        if best <= cursor:
            best = min(end, cursor + 1)
        window_end = best
        while window_end < end and not full_text[window_end].isspace():
            window_end += 1
        s, e, value = _trimmed_span(full_text, cursor, window_end)
        if value:
            out.append((s, e, value))
        cursor = max(window_end, cursor + 1)
    return out


def _conjecture_units(path, vault_root, parsed, identity, max_tokens, token_length):
    conjecture = parsed["conjecture"] or ""
    if not conjecture:
        return []
    prefix = f"{path.stem}\n{identity}\n***\n"
    full_embedding = prefix + conjecture
    if token_length(conjecture) <= max_tokens:
        return [_unit(path, vault_root, conjecture,
                      parsed["conjecture_start"], parsed["conjecture_end"],
                      "answer", "conjecture", "whole-conjecture",
                      embedding_text=full_embedding)]

    blocks = _heading_blocks(conjecture, parsed["conjecture_start"])
    segments = []
    for block in blocks:
        if token_length(block["text"]) <= max_tokens:
            segments.append(block)
            continue
        payload_budget = max_tokens
        for start, end, value in _windows(parsed["normalized"], block["start"],
                                           block["end"], payload_budget, token_length):
            segments.append({"start": start, "end": end, "text": value,
                             "heading": block["heading"], "window": True})

    packed, current = [], []
    for segment in segments:
        if segment.get("window"):
            if current:
                packed.append(current)
                current = []
            packed.append([segment])
            continue
        trial = current + [segment]
        start, end = trial[0]["start"], trial[-1]["end"]
        _, _, value = _trimmed_span(parsed["normalized"], start, end)
        if current and token_length(value) > max_tokens:
            packed.append(current)
            current = [segment]
        else:
            current = trial
    if current:
        packed.append(current)

    out = []
    for group in packed:
        start, end = group[0]["start"], group[-1]["end"]
        start, end, value = _trimmed_span(parsed["normalized"], start, end)
        strategy = ("token-window" if len(group) == 1 and group[0].get("window")
                    else FORMATION["oversize"])
        out.append(_unit(path, vault_root, value, start, end, "answer",
                         "conjecture", strategy, group[0]["heading"],
                         prefix + value))
    return out


def chunks_for_note(path, vault_root, text=None, max_tokens=DEFAULT_MAX_TOKENS,
                    token_length=None):
    """Form retrieval units for one note with complete provenance."""
    text = read_note(path) if text is None else text
    if text is None:
        return []
    parsed = parse_note(text)
    normalized = parsed["normalized"]
    count = token_length or rough_token_length

    def token_length(value):
        return count(without_inline_data(value))

    if parsed["has_separator"]:
        identity = parsed["problem"] or ""
        out = []
        if identity:
            out.append(_unit(path, vault_root, identity,
                             parsed["problem_start"], parsed["problem_end"],
                             "problem", "problem_identity", FORMATION["problem"],
                             embedding_text=f"{path.stem}\n{identity}"))
        else:
            # Titles have become the questions, so an empty problem side
            # leaves the title as the note's problem. Its span is empty
            # because the title is not part of the body.
            out.append(_unit(path, vault_root, path.stem,
                             parsed["problem_start"], parsed["problem_start"],
                             "problem", "problem_identity", "title-as-problem"))
        out.extend(_conjecture_units(path, vault_root, parsed, identity,
                                     max_tokens, token_length))
        return out

    out = []
    for block in _heading_blocks(parsed["body"], parsed["body_start"]):
        if token_length(block["text"]) <= max_tokens:
            out.append(_unit(path, vault_root, block["text"], block["start"],
                             block["end"], "none", "block", FORMATION["non-problem"],
                             block["heading"]))
            continue
        for start, end, value in _windows(normalized, block["start"], block["end"],
                                           max_tokens, token_length):
            out.append(_unit(path, vault_root, value, start, end, "none", "block",
                             "token-window", block["heading"]))
    return out


def iter_notes(vault_root, excludes=DEFAULT_EXCLUDES):
    excludes = DEFAULT_EXCLUDES if excludes is None else excludes
    for path in sorted(Path(vault_root).rglob("*.md")):
        rel = path.relative_to(vault_root).as_posix()
        if any(rel == e or rel.startswith(e + "/") for e in excludes):
            continue
        yield path


def all_chunks(vault_root, corpus=None, side=None, excludes=DEFAULT_EXCLUDES,
               **formation):
    vault_root = Path(vault_root)
    out = []
    for path in iter_notes(vault_root, excludes):
        for chunk in chunks_for_note(path, vault_root, **formation):
            if corpus and chunk["corpus"] != corpus:
                continue
            if side and chunk["side"] != side:
                continue
            out.append(chunk)
    return out


def _stem_key(target):
    leaf = target.replace("\\", "/").split("/")[-1].strip()
    if leaf.lower().endswith(".md"):
        leaf = leaf[:-3]
    return leaf.casefold()


def vault_links(vault_root, excludes=DEFAULT_EXCLUDES):
    """casefolded target stem -> referring paths, existing stems, and enumerated notes."""
    vault_root = Path(vault_root)
    refs, existing = {}, set()
    notes = list(iter_notes(vault_root, excludes))
    for path in notes:
        existing.add(path.stem.casefold())
    for path in notes:
        text = read_note(path)
        if text is None:
            continue
        for target in extract_links(text):
            key = _stem_key(target)
            if key:
                refs.setdefault(key, set()).add(path)
    return refs, existing, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("vault")
    parser.add_argument("--corpus", choices=("memory", "vault"))
    parser.add_argument("--side", choices=("problem", "answer", "none"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()

    root = Path(args.vault).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"error: not a directory: {root}")
    found = all_chunks(root, args.corpus, args.side)
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    print(f"{len(found)} units  corpus={args.corpus or 'all'} side={args.side or 'all'}")
    for chunk in found[:args.limit]:
        where = " > ".join(chunk["heading"]) or "(no heading)"
        print(f"\n[{chunk['corpus']}/{chunk['side']}/{chunk['unit']}] "
              f"{chunk['note']} :: {where}")
        print(f"  {chunk['text'][:160]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
