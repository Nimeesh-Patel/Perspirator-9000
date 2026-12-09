#!/usr/bin/env python3
"""List live Thales paths, or inspect note structure on demand."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import sys

from adapters import add_vault_argument
from contracts import emit_json_utf8
from note_chunks import frontmatter_fields, read_note, section
from problem_half import parse_note

THALES_DIR = ("memory", "Thales")
DEFAULT_MAX_CHARS = 220
BLOAT_BYTES = 12000
CATALOG_PATH_BYTES = 4096


def _first_paragraph(text):
    """First non-heading body paragraph after optional frontmatter."""
    body = parse_note(text)["body"] or ""
    lines = []
    started = False
    for raw in body.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = raw.strip()
        if not started:
            if not line or line.startswith("#") or line.startswith("---"):
                continue
            started = True
            lines.append(line)
        else:
            if not line or line.startswith("#"):
                break
            lines.append(line)
    return " ".join(lines)


def _compress(text, max_chars):
    collapsed = re.sub(r"\s+", " ", (text or "")).strip()
    if max_chars <= 0 or len(collapsed) <= max_chars:
        return collapsed
    cut = collapsed[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
    if not cut:
        cut = collapsed[: max_chars - 1]
    return cut + "…"


def _format_kb(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} B"
    return f"{num_bytes / 1024:.1f} KB"


def thales_paths(vault):
    """Return the vault root and note paths in its flat Thales directory."""
    vault = Path(vault).expanduser().resolve(strict=False)
    directory = vault.joinpath(*THALES_DIR)
    paths = sorted(
        (path for path in directory.iterdir()
         if path.suffix.casefold() == ".md" and not path.is_dir()),
        key=lambda path: (path.name.casefold(), path.name),
    )
    return vault, paths


def path_catalog(vault, paths, *, max_bytes=CATALOG_PATH_BYTES):
    """Bound the path list without opening any of its notes."""
    entries = []
    used_bytes = 0
    for path in paths:
        entry = path.relative_to(vault).as_posix() + "\n"
        used_bytes += len(entry.encode("utf-8"))
        if used_bytes > max_bytes:
            break
        entries.append(entry)
    lines = [f"Thales note paths ({len(entries)} of {len(paths)} shown):\n", *entries]
    if len(entries) < len(paths):
        lines.append("List shortened; use scoped Obsidian search for more paths.\n")
    return "".join(lines)


def thales_surface(vault, *, max_chars=DEFAULT_MAX_CHARS):
    """Read note details, returning readable records and per-path errors."""
    vault, paths = thales_paths(vault)
    records = []
    errors = []
    for path in paths:
        relative = path.relative_to(vault).as_posix()
        try:
            text = read_note(path)
            if text is None:
                errors.append({"path": relative, "error": "note is unreadable"})
                continue
            stat = path.stat()
        except (OSError, ValueError) as exc:
            errors.append({"path": relative, "error": str(exc)})
            continue

        fields = frontmatter_fields(text)
        problem = section(text, "## Problem").strip()
        records.append({
            "title": fields.get("title", "").strip() or path.stem,
            "stem": path.stem,
            "path": relative,
            "bytes": stat.st_size,
            "updated": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).date().isoformat(),
            "has_problem": bool(problem),
            "summary": _compress(problem or _first_paragraph(text), max_chars),
        })
    return records, errors


def audit_summary(records, *, bloat_bytes=BLOAT_BYTES):
    """Report structural diagnostics for the notes that could be read."""
    total_bytes = sum(rec["bytes"] for rec in records)
    return {
        "count": len(records),
        "total_bytes": total_bytes,
        "estimated_tokens": round(total_bytes / 4),
        "large_notes": [
            {"path": rec["path"], "bytes": rec["bytes"]}
            for rec in sorted(records, key=lambda rec: -rec["bytes"])
            if rec["bytes"] >= bloat_bytes
        ],
        "missing_problem_heading": [
            rec["path"] for rec in records if not rec["has_problem"]
        ],
    }


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_vault_argument(parser)
    parser.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS,
        help=f"maximum characters per audit or JSON summary (default: {DEFAULT_MAX_CHARS})",
    )
    parser.add_argument(
        "--audit", action="store_true",
        help="inspect note size, problem leads, and read failures",
    )
    parser.add_argument(
        "--bloat-bytes", type=int, default=BLOAT_BYTES,
        help=f"byte threshold for the large-note diagnostic (default: {BLOAT_BYTES})",
    )
    parser.add_argument("--json", action="store_true", help="emit a detailed UTF-8 JSON audit")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        if not args.audit and not args.json:
            vault, paths = thales_paths(args.vault)
            sys.stdout.buffer.write(path_catalog(vault, paths).encode("utf-8"))
            return 0
        records, errors = thales_surface(args.vault, max_chars=args.max_chars)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"STOP: {exc}") from None

    status = "partial" if errors else "complete"
    summary = audit_summary(records, bloat_bytes=args.bloat_bytes)
    if args.json:
        emit_json_utf8({
            "status": status, "summary": summary, "notes": records, "errors": errors,
        })
        return 0

    lines = [
        f"Thales working memory ({status}): {len(records)} of "
        f"{len(records) + len(errors)} notes readable, {_format_kb(summary['total_bytes'])}",
        "",
    ]
    for rec in records:
        lines.append(
            f"- **{rec['title']}** ({_format_kb(rec['bytes'])}, {rec['updated']}) — "
            f"{rec['summary']}"
        )

    large = ", ".join(
        f"{Path(item['path']).stem} ({_format_kb(item['bytes'])})"
        for item in summary["large_notes"]
    ) or "none"
    lines.extend([
        "",
        "## Structural audit",
        f"- Large (>= {_format_kb(args.bloat_bytes)}): {large}",
        f"- Without a ## Problem lead: {len(summary['missing_problem_heading'])}",
        "- Check incoming links in Obsidian before merging or deleting a note.",
    ])
    if errors:
        lines.append("- Unreadable entries:")
        lines.extend(f"  - {error['path']}: {error['error']}" for error in errors)

    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
