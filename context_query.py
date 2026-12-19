#!/usr/bin/env python3
"""Nominate a bounded vault frontier; select full originals with role_harness.

Exact source paths and rankings are evidence, not a current-situation account or
a decision about relevance. This tool neither runs a worker nor grants writes.
"""

import argparse
from datetime import datetime, timezone
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
from urllib.parse import quote

from adapters import add_vault_argument
from contracts import emit_json_utf8, provider_result
from note_chunks import frontmatter_fields
from problem_half import parse_note
from role_harness import canonical, exact_path, freshness, reparse, snapshot


VERSION = 4
PREVIEW_CHARS = 220


def relative_name(value):
    """Normalize a name or path without inferring which the user supplied."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("named note must be nonempty text")
    value = value.strip().replace("\\", "/")
    path = PurePosixPath(value)
    if (path.is_absolute()
            or re.match(r"^[A-Za-z]:(?:/|\Z)", value)
            or ".." in path.parts):
        raise ValueError(f"named note must stay inside the vault: {value}")
    return path.as_posix()


def markdown_path(value):
    value = relative_name(value)
    if not value.lower().endswith(".md"):
        raise ValueError(f"expected an exact vault-relative Markdown path: {value}")
    return value


def note_observation(vault, value):
    """Read one exact original using the existing role snapshot mechanism."""
    value = markdown_path(value)
    path = exact_path(value, vault, inside=vault)
    item = snapshot(value, path)
    fields = frontmatter_fields(item["text"].removeprefix("\ufeff"))
    parsed = parse_note(item["text"].removeprefix("\ufeff"))
    is_problem = parsed["has_separator"]
    preview_text = parsed["problem"] if is_problem else parsed["body"]
    # A marked excerpt supports nomination only; original sources are retained
    # as exact paths for the existing complete role packet, never this preview.
    preview_text = preview_text or ""
    preview = preview_text[:PREVIEW_CHARS]
    source = {
        "note": path.relative_to(vault).as_posix(), "path": str(path),
        "sha256": item["sha256"], "bytes": item["bytes"],
        "locator": ("obsidian://open?vault=" + quote(vault.name, safe="")
                    + "&file=" + quote(path.relative_to(vault).as_posix(), safe="")),
        "observation_status": "current",
        "declared": fields,
        "preview": {"text": preview, "characters": len(preview),
                    "total_characters": len(preview_text),
                    "truncated": len(preview_text) > PREVIEW_CHARS,
                    "side": "problem" if is_problem else "body",
                    "conjecture_omitted": is_problem},
    }
    return source


def verify_ranking(facet, observations, records, revisions):
    """Only carry scores and excerpts supported by the observed revision."""
    rejected = {}
    for key in ("results", "candidate_ranking"):
        if key not in facet:
            continue
        checked = []
        for hit in facet[key]:
            note = hit["note"]
            observed = observations.get(note, {})
            source = records.get(observed.get("note"), observed)
            status = source.get("observation_status", "unavailable")
            if status == "current":
                if hit.get("status") == "not-indexed" or revisions.get(note) == source["sha256"]:
                    checked.append(hit)
                    continue
                status = "stale-index" if revisions.get(note) else "unverified-index"
            rejected[note] = {"note": note, "status": status}
            if key == "candidate_ranking":
                checked.append(rejected[note])
        facet[key] = checked
    graph = facet["graph"]
    if any(item["path"] in rejected for item in graph.get("notes", [])):
        facet["graph"] = {**graph, "status": "partial", "notes": [
            item for item in graph["notes"] if item["path"] not in rejected]}
    return rejected.values()


def nominate(vault, *, texts=(), names=(), paths=(), k=10, graph="none", corpus=None,
             rank="both", refresh_index=True, max_bytes):
    """Return bounded nominations, preserving independent supplied facets.

    Only text facets load the neighbour index and embedding model.
    """
    if max_bytes <= 0:
        raise ValueError("max-bytes must be positive")
    if k <= 0:
        raise ValueError("k must be positive")
    if rank not in ("both", "embedding", "lexical"):
        raise ValueError("unknown ranker selection")
    if graph not in ("configured", "obsidian", "filesystem", "none"):
        raise ValueError("unknown graph selection")
    if corpus not in (None, "all", "vault", "memory"):
        raise ValueError("unknown corpus selection")
    texts = list(texts)
    names, paths = [relative_name(value) for value in names], [markdown_path(value) for value in paths]
    if not (texts or names or paths):
        raise ValueError("supply at least one --name, --path, or --text")
    if any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("every text facet must be nonempty")
    supplied_vault = Path(os.path.abspath(Path(vault).expanduser()))
    if not supplied_vault.is_dir():
        raise ValueError(f"vault directory unavailable: {supplied_vault}")
    for candidate in (supplied_vault, *supplied_vault.parents):
        if reparse(candidate):
            raise ValueError(f"reparse boundary: {candidate}")
    vault = supplied_vault.resolve(strict=True)
    observed_at = datetime.now(timezone.utc).isoformat()
    observations, errors = {}, []

    def observe(value):
        if value in observations:
            return observations[value]
        try:
            source = note_observation(vault, value)
        except (OSError, ValueError) as exc:
            error = {"note": value, "status": "unavailable", "error": str(exc)}
            errors.append(error)
            observations[value] = error
            return error
        observations[value] = source
        return source

    named_channel, candidates = [], {}

    def nominate_path(value, reason):
        source = observe(value)
        if source.get("observation_status") != "current":
            return
        entry = candidates.setdefault(source["note"], {**source, "reasons": []})
        entry["reasons"].append(reason)
        return source["note"]

    for value in paths:
        note = nominate_path(value, {"channel": "path", "requested": value})
        named_channel.append({"requested": value, "kind": "path",
                              "status": "matched" if note else "unavailable",
                              "candidates": [{"note": note}] if note else []})

    if names:
        from obsidian_cli import ObsidianCLI
        cli = ObsidianCLI(vault, timeout=20)
    for value in names:
        resolved = cli.name_candidates(value)
        if resolved["status"] in ("unavailable", "error", "wrong-vault"):
            errors.append({"named": value, "status": resolved["status"],
                           "error": resolved.get("error")})
        found = []
        for item in resolved["candidates"]:
            note = nominate_path(item["note"], {
                "channel": "name", "requested": value})
            if note:
                found.append({**item, "note": note})
        entry = {"requested": value, "kind": "name", "status": resolved["status"],
                 "candidates": found}
        if len(found) != len(resolved["candidates"]):
            entry.update(status="partial", provider_status=resolved["status"])
        named_channel.append(entry)
    ambiguous = sorted({item["note"] for entry in named_channel
                        if (entry.get("provider_status") or entry["status"]) == "ambiguous"
                        for item in entry["candidates"]})

    ranked, index_header, refresh = [], None, None
    if texts:
        # Keep exact source intake independent of neighbour dependencies.
        try:
            from neighbour import match_batch
            batch = match_batch(str(vault), [{"text": text, "note": None, "file": None,
                                              "candidates": ambiguous}
                                             for text in texts], k=k, graph=graph,
                                corpus=corpus, rank=rank, refresh_index=refresh_index)
            if len(batch["queries"]) != len(texts):
                raise ValueError("ranked batch returned a different facet count")
        except (ImportError, OSError, ValueError, SystemExit) as exc:
            failure = {"status": "unavailable", "error": str(exc),
                       "error_type": type(exc).__name__}
            errors.append({"channel": "ranked", **failure})
            ranked = [{"query_index": number, "text": text, **failure,
                       "graph": {"provider": "unobserved", "status": "unavailable"}}
                      for number, text in enumerate(texts, 1)]
        else:
            index_header, refresh = dict(batch["header"]), batch["refresh"]
            for number, (text, result) in enumerate(zip(texts, batch["queries"]), 1):
                for hit in result["results"]:
                    nominate_path(hit["note"], {"channel": "ranked", "query_index": number})
                ranked.append({**result, "query_index": number, "text": text})

    # Check precisely the revision retained in each output record. A later
    # observation through another spelling must not certify an older preview.
    current = freshness([{"id": entry["note"], "path": entry["path"],
                          "sha256": entry["sha256"]}
                         for entry in candidates.values()])
    for entry, check in zip(candidates.values(), current):
        entry["observation_status"] = check["status"]
        if check["status"] != "current":
            errors.append({"note": entry["note"], **check})
    for entry in named_channel:
        if any(candidates[item["note"]]["observation_status"] != "current"
               for item in entry["candidates"]):
            entry.setdefault("provider_status", entry["status"])
            entry["status"] = "partial"
    if index_header is not None:
        revisions = index_header.pop("source_sha256", {})
        for facet in ranked:
            rejected = verify_ranking(facet, observations, candidates, revisions)
            errors.extend({"channel": "ranked", "query_index": facet["query_index"], **hit}
                          for hit in rejected)
    limits = [
        "Nominations do not establish relevance, current priorities, or exhaustive coverage.",
        "Source identity is SHA-256 of the raw file. Declared fields are top-level text; authorship and adoption are not interpreted.",
        "Previews normalize newlines and omit frontmatter; give selected original paths to role_harness packet.",
        "Ranked excerpts and scores require the indexed revision to match the source read.",
    ]
    if any((entry.get("provider_status") or entry["status"]) == "ambiguous" for entry in named_channel):
        limits.append("Ambiguous names retain their candidate paths. A question facet can rank "
                      "those paths for reading; a write needs an exact path.")
    if texts and not refresh_index:
        limits.append("Ambient retrieval used the existing index without refreshing it.")
    graph_partial = any(query["graph"].get("status") not in ("ok", "disabled")
                        for query in ranked)
    missing_nominations = bool(index_header and
                               index_header["freshness"].get("missing_paths"))
    result = provider_result(
        "vault-context-query", "nominate",
        "partial" if errors or graph_partial or missing_nominations else "complete",
        scope={"vault": str(vault), "names": names, "paths": paths, "text_facets": texts,
               "ambient": {"enabled": bool(texts), "k_per_facet": k,
                           "rank": rank, "corpus": corpus or "all", "graph": graph},
               "unobserved": limits},
        freshness={"observed_at": observed_at, "index": index_header,
                   "selected_source_checks": current},
        records=list(candidates.values()), errors=errors,
        version=VERSION, channels={"named": named_channel, "ranked": ranked},
        index_refresh=refresh, byte_limit=max_bytes)
    encoded = canonical(result) + b"\n"
    if len(encoded) > max_bytes:
        raise ValueError(f"complete nomination manifest exceeds max-bytes ({len(encoded)} > {max_bytes}); no content was truncated")
    return result


def link_passage(text, number, link):
    """Keep standalone forward links beside the preceding paragraph on the same side."""
    lines = text.splitlines()
    line = lines[number]
    index = line.index(link)
    if line.strip() != link:
        return line[max(0, index-360):index+len(link)+100]
    end = number
    while end and (not lines[end-1].strip() or re.fullmatch(
            r"!?\[\[[^\]]+\]\]", lines[end-1].strip())):
        end -= 1
    start = end
    while start:
        prior = lines[start-1].strip()
        if not prior or prior in ("***", "---") or prior.startswith(("#", "~~~", "```")):
            break
        start -= 1
    context = "\n".join(lines[start:end])[-360:]
    return context + "\n" + link if context else link


def selected_passage(text, quote, line):
    """Verify an editor selection, never relocate an outdated request by similarity."""
    if line is None and quote is None:
        return None
    if not quote or not quote.strip() or line is None or line < 1:
        raise ValueError("provide a nonempty --quote and its 1-based --line together")
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    quote = quote.replace("\r\n", "\n")
    end = line + quote.count("\n")
    block = "\n".join(lines[line-1:end])
    start = block.find(quote)
    if start < 0 or block.find(quote, start+1) >= 0:
        raise ValueError("passage changed or ambiguous on that line; reopen the source and select again")
    return dict(line=line, end_line=end, quote=quote,
                before="\n".join(lines[max(0, line-4):line-1]+[block[:start]])[-480:],
                after="\n".join([block[start+len(quote):]]+lines[end:end+3])[:480])


def revisit(vault, path, *, from_sync=None, limit=10, offset=0, line=None, quote=None):
    """Show the actual passages around a question without inferring dependencies."""
    from obsidian_cli import ObsidianCLI

    if not 1 <= limit <= 30 or offset < 0:
        raise ValueError("use limit 1..30 and nonnegative offset")
    vault = Path(vault).expanduser().resolve(strict=True)
    seed = markdown_path(path)
    client = ObsidianCLI(vault, timeout=15)
    original = snapshot(seed, exact_path(seed, vault, inside=vault))
    focus = selected_passage(original["text"], quote, line)
    graph = client.passage_links(seed)
    errors, edges = [], []
    output = set()
    for source, node in graph.items():
        if not node:
            errors.append(f"missing metadata: {source}")
            continue
        collection = node.get("collection")
        if "Output" in (collection if isinstance(collection, list) else [collection]):
            output.add(source)
        for link in node["links"]:
            target = link["to"]
            key = link.get("key", "body")
            objection = key.split(".")[0] == "criticisms"
            if source != seed and target != seed and not objection:
                continue
            if not target:
                errors.append(f"unresolved in {source}: {link['raw'][:140]}")
                continue
            edges.append(dict(source=source, target=target, field=key,
                              line=link["line"]+1 if "line" in link else None,
                              link=link["raw"], objection=objection))
    # Outputs can point at a problem in prose, or be named only by its up field.
    linked = {e["target"] for e in edges if e["source"] == seed}
    if seed in output:
        linked.update(e["source"] for e in edges if e["target"] == seed
                      and e["field"].split(".")[0] == "up")
    edges = [e for e in edges if seed in (e["source"], e["target"]) or e["source"] in linked]
    for edge in edges:
        edge["outputs"] = sorted({edge["source"], edge["target"]} & output)
        if seed not in (edge["source"], edge["target"]):
            edge["via"] = "linked problem" if any(
                e["source"] == seed and e["target"] == edge["source"] for e in edges
            ) else "problem names output in up"
    edges.sort(key=lambda e: (not e["objection"], not e["outputs"],
                              e["source"].startswith("memory/"), e["field"] != "body",
                              e["source"], e["line"] or 0))
    if focus:
        # Keep objections discoverable even when the selection itself contains no links.
        edges.sort(key=lambda e: not (e["source"] == seed and e["line"]
                                       and line <= e["line"] <= focus["end_line"]))
    sources, records = {seed: original}, []
    for edge in edges[offset:offset + limit]:
        name = edge["source"]
        try:
            if name not in sources:
                sources[name] = snapshot(name, exact_path(name, vault, inside=vault))
            text = sources[name]["text"]
            if edge["line"]:
                edge["passage"] = link_passage(text, edge["line"] - 1, edge["link"])
            elif edge["link"] not in (parse_note(text.lstrip("\ufeff"))["frontmatter"] or ""):
                raise ValueError("metadata link changed")
            records.append(edge)
        except (IndexError, OSError, ValueError) as exc:
            errors.append(f"verify source again: {name}: {exc}")
    diff = None
    if from_sync is not None:
        try:
            diff = client.sync_diff(seed, from_sync)
            if len(diff) > 4000:
                errors.append("diff excerpt only, read the full version in Obsidian")
                diff = diff[:4000]
        except ValueError as exc:
            errors.append(str(exc))
    if any(f["status"] != "current" for f in freshness(sources.values())):
        raise ValueError("source changed during lookup, repeat with current notes")
    return provider_result("obsidian", "revisit", "partial" if errors else "complete",
                           scope={"path": seed, "links": len(edges), "offset": offset,
                                  "next_offset": offset+limit if offset+limit < len(edges) else None,
                                  "errors": len(errors), "from_sync": from_sync},
                           freshness={"source_sha256": {p: s["sha256"] for p, s in sources.items()}},
                           records=records, errors=errors[:5], sync_diff=diff,
                           **({"focus": focus} if focus else {}))


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    again = sub.add_parser("revisit", help="inspect draft passages, objections and a Sync revision")
    add_vault_argument(again)
    again.add_argument("--path", required=True, help="exact vault-relative Markdown file")
    again.add_argument("--line", type=int, help="first line of the selection, starting at 1")
    again.add_argument("--quote", help="literal passage on --line, including any following lines")
    again.add_argument("--from-sync", type=int, help="compare this numbered Sync version with current")
    again.add_argument("--limit", type=int, default=10)
    again.add_argument("--offset", type=int, default=0)
    from conversation_query import STORES
    chats = sub.add_parser("chats", help="find local exchanges without copying transcripts")
    select = chats.add_mutually_exclusive_group(required=True)
    select.add_argument("--text", action="append", help="literal phrase, repeat to require all")
    select.add_argument("--at", help="reopen a search result with surrounding visible messages")
    chats.add_argument("--host", choices=STORES)
    chats.add_argument("--thread", help="search one exact thread ID")
    chats.add_argument("--since", help="search from YYYY-MM-DD inclusive, computer's local time")
    chats.add_argument("--include-replies", action="store_true", help="also search assistant messages")
    chats.add_argument("--limit", type=int, default=6)
    chats.add_argument("--offset", type=int, default=0,
                       help="skip results, or skip characters of the selected turn with --at")
    command = sub.add_parser("nominate", help="check exact note paths and nominate by ranked facets")
    add_vault_argument(command)
    command.add_argument("--text", action="append", default=[],
                         help="text facet for neighbour retrieval (repeatable)")
    command.add_argument("--name", action="append", default=[],
                         help="note name or alias, with or without .md (repeatable)")
    command.add_argument("--path", action="append", default=[],
                         help="exact vault-relative Markdown path (repeatable)")
    command.add_argument("--k", type=int, default=10)
    command.add_argument("--graph", choices=("configured", "obsidian", "filesystem", "none"),
                         default="none", help="optional graph expansion for ranked text facets")
    command.add_argument("--corpus", choices=("memory", "vault", "all"),
                         help="scope for ranked text facets")
    command.add_argument("--rank", choices=("both", "embedding", "lexical"), default="both")
    command.add_argument("--no-refresh", action="store_true")
    command.add_argument("--max-bytes", type=int, required=True)
    command.add_argument("--out", help="new manifest file; existing files are never replaced")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        if args.command == "revisit":
            emit_json_utf8(revisit(args.vault, args.path, from_sync=args.from_sync,
                                   limit=args.limit, offset=args.offset, line=args.line, quote=args.quote))
            return 0
        if args.command == "chats":
            from conversation_query import lookup
            result = lookup(terms=args.text or (), at=args.at, host=args.host,
                            include_replies=args.include_replies, limit=args.limit,
                            offset=args.offset, thread=args.thread, since=args.since)
            emit_json_utf8(result)
            return int(result["status"] == "unavailable")
        result = nominate(args.vault, texts=args.text, names=args.name, paths=args.path, k=args.k,
                          graph=args.graph, corpus=args.corpus, rank=args.rank,
                          refresh_index=not args.no_refresh, max_bytes=args.max_bytes)
        if args.out:
            output = Path(os.path.abspath(Path(args.out).expanduser()))
            for candidate in (output, *output.parents):
                if candidate.exists() and reparse(candidate):
                    raise ValueError(f"reparse output boundary: {candidate}")
            output.parent.resolve(strict=True)
            with output.open("xb") as stream:
                stream.write(canonical(result) + b"\n")
        else:
            # Emit the identical compact UTF-8 representation whose byte limit
            # was checked, rather than a larger pretty-printed substitute.
            encoded = canonical(result) + b"\n"
            binary = getattr(sys.stdout, "buffer", None)
            if binary is not None:
                binary.write(encoded)
            else:
                sys.stdout.write(encoded.decode("utf-8"))
        return 0
    except (OSError, ValueError) as exc:
        emit_json_utf8({"status": "unavailable", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
