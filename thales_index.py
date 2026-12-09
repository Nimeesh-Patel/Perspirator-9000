#!/usr/bin/env python3
"""Expose the live memory/Thales/ working-memory surface without a maintained index.

`memory/Thales/` is Perspirator's flat working memory. This script scans the
directory on demand so every run can see all active Thales accounts in a couple
of thousand tokens (and read only the relevant ones in full) without keeping a
separate index note in sync.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

from adapters import add_vault_argument
from contracts import emit_json_utf8
from note_chunks import extract_links, frontmatter_fields, read_note, section
from problem_half import parse_note

THALES_DIR = ("memory", "Thales")
DEFAULT_MAX_CHARS = 220
BLOAT_BYTES = 12000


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


def thales_surface(vault, *, max_chars=DEFAULT_MAX_CHARS):
    """Scan memory/Thales/*.md live and return structured note records."""
    vault = Path(vault).expanduser().resolve(strict=False)
    directory = vault.joinpath(*THALES_DIR)
    if not directory.is_dir():
        raise ValueError(f"Thales directory does not exist: {directory}")

    paths = sorted(directory.glob("*.md"), key=lambda item: item.name.casefold())
    by_stem = {path.stem.casefold(): path.stem for path in paths}

    records = []
    errors = []
    for path in paths:
        try:
            text = read_note(path)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if text is None:
            errors.append(f"unreadable: {path.name}")
            continue
        fields = frontmatter_fields(text)
        title = fields.get("title", "").strip() or path.stem
        problem = section(text, "## Problem").strip()
        has_problem = bool(problem)
        lead_raw = problem if has_problem else _first_paragraph(text)
        lead = _compress(lead_raw, max_chars)

        stat = path.stat()
        updated = datetime.fromtimestamp(
            stat.st_mtime, tz=timezone.utc
        ).strftime("%Y-%m-%d")

        links = []
        seen = set()
        self_key = path.stem.casefold()
        for target in extract_links(text):
            stem = target.split("#", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
            if stem.lower().endswith(".md"):
                stem = stem[:-3]
            key = stem.strip().casefold()
            if key in by_stem and key != self_key and key not in seen:
                seen.add(key)
                links.append(by_stem[key])

        records.append({
            "title": title,
            "stem": path.stem,
            "path": path.relative_to(vault).as_posix(),
            "bytes": stat.st_size,
            "updated": updated,
            "has_problem": has_problem,
            "summary": lead,
            "thales_links": sorted(links, key=str.casefold),
        })

    if errors:
        raise ValueError("; ".join(errors))

    inlinks = {rec["stem"].casefold(): 0 for rec in records}
    for rec in records:
        for target in rec["thales_links"]:
            key = target.casefold()
            if key in inlinks:
                inlinks[key] += 1
    for rec in records:
        rec["inlinks"] = inlinks[rec["stem"].casefold()]

    return records


def audit_summary(records, *, bloat_bytes=BLOAT_BYTES):
    """Compute structural hygiene diagnostics for end-of-task CRUD passes."""
    total_bytes = sum(rec["bytes"] for rec in records)
    return {
        "count": len(records),
        "total_bytes": total_bytes,
        "estimated_tokens": round(total_bytes / 4),
        "large_notes": [
            {"path": rec["path"], "bytes": rec["bytes"]}
            for rec in sorted(records, key=lambda r: -r["bytes"])
            if rec["bytes"] >= bloat_bytes
        ],
        "missing_problem_heading": [
            rec["path"] for rec in records if not rec["has_problem"]
        ],
        "zero_thales_inlinks": [
            rec["path"] for rec in records if rec["inlinks"] == 0
        ],
    }


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_vault_argument(parser)
    parser.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS,
        help=f"maximum characters per summary (default: {DEFAULT_MAX_CHARS})",
    )
    parser.add_argument(
        "--audit", action="store_true",
        help="append size/hygiene diagnostics for end-of-task CRUD reconciliation",
    )
    parser.add_argument(
        "--bloat-bytes", type=int, default=BLOAT_BYTES,
        help=f"byte threshold for --audit large-note flags (default: {BLOAT_BYTES})",
    )
    parser.add_argument("--json", action="store_true", help="emit UTF-8 JSON")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        records = thales_surface(args.vault, max_chars=args.max_chars)
    except ValueError as exc:
        raise SystemExit(f"STOP: {exc}") from None

    summary = audit_summary(records, bloat_bytes=args.bloat_bytes)
    if args.json:
        emit_json_utf8({"summary": summary, "notes": records})
        return 0

    lines = [
        f"Thales working memory: {summary['count']} notes, "
        f"{_format_kb(summary['total_bytes'])} (~{summary['estimated_tokens']:,} tokens full)",
        "",
    ]
    for rec in records:
        tag = "" if rec["has_problem"] else " [no ## Problem]"
        lines.append(
            f"- **{rec['title']}** ({_format_kb(rec['bytes'])}, {rec['updated']}{tag}) — "
            f"{rec['summary']}"
        )

    if args.audit:
        lines.append("")
        lines.append("## CRUD Audit")
        if summary["large_notes"]:
            large = ", ".join(
                f"{Path(item['path']).stem} ({_format_kb(item['bytes'])})"
                for item in summary["large_notes"]
            )
            lines.append(f"- Large (>= {_format_kb(args.bloat_bytes)}): {large}")
        else:
            lines.append(f"- Large (>= {_format_kb(args.bloat_bytes)}): none")
        lines.append(
            f"- Missing ## Problem: {len(summary['missing_problem_heading'])}"
        )
        if summary["zero_thales_inlinks"]:
            orphans = ", ".join(
                Path(p).stem for p in summary["zero_thales_inlinks"]
            )
            lines.append(f"- Zero inlinks from memory/Thales/: {orphans}")
        else:
            lines.append("- Zero inlinks from memory/Thales/: none")

    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
