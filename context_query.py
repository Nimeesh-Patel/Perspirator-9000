#!/usr/bin/env python3
"""Find vault sources to open in Obsidian for a specific question.

Exact source paths and rankings are evidence, not a current-situation account or
a decision about relevance. This tool neither runs a worker nor grants writes.
"""

import argparse
from datetime import datetime, timezone
import os
import re
from pathlib import Path
from urllib.parse import quote

from adapters import add_vault_argument
from contracts import (canonical, emit_json_utf8, exact_path, freshness, provider_result,
                       relative_name, reparse, snapshot)
from note_chunks import frontmatter_fields
from problem_half import parse_note


VERSION = 4
PREVIEW_CHARS = 220


def markdown_path(value):
    value = relative_name(value)
    if not value.lower().endswith(".md"):
        raise ValueError(f"expected an exact vault-relative Markdown path: {value}")
    return value


def note_observation(vault, value, *, brief=False):
    """Read the exact revision behind a preview."""
    value = markdown_path(value)
    path = exact_path(value, vault, inside=vault)
    item = snapshot(value, path)
    source = {"note": path.relative_to(vault).as_posix(), "path": str(path),
              "sha256": item["sha256"], "bytes": item["bytes"], "observation_status": "current"}
    if brief:
        return source
    text = item["text"].removeprefix("\ufeff")
    parsed = parse_note(text)
    is_problem = parsed["has_separator"]
    preview_text = parsed["problem"] if is_problem else parsed["body"]
    # A marked excerpt supports nomination only; original sources are retained
    # as exact paths for the existing complete role packet, never this preview.
    preview_text = preview_text or ""
    preview = preview_text[:PREVIEW_CHARS]
    return {
        **source,
        "locator": ("obsidian://open?vault=" + quote(vault.name, safe="")
                    + "&file=" + quote(source["note"], safe="")),
        "declared": frontmatter_fields(text),
        "preview": {"text": preview, "characters": len(preview),
                    "total_characters": len(preview_text),
                    "truncated": len(preview_text) > PREVIEW_CHARS,
                    "side": "problem" if is_problem else "body",
                    "conjecture_omitted": is_problem},
    }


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


def nominate(vault, *, texts=(), searches=(), names=(), paths=(), k=10, graph="none", corpus=None,
             rank="both", refresh_index=True, max_bytes, brief=False, passages=False):
    """Return bounded nominations, preserving independent supplied facets.

    Only text facets load the neighbour index and embedding model.
    """
    if max_bytes <= 0:
        raise ValueError("max-bytes must be positive")
    if k <= 0:
        raise ValueError("k must be positive")
    if brief and passages:
        raise ValueError("choose one of --brief and --passages")
    if (brief or passages) and graph != "none":
        raise ValueError("omit --brief and --passages to include graph context")
    if rank not in ("both", "embedding", "lexical"):
        raise ValueError("unknown ranker selection")
    if graph not in ("configured", "obsidian", "filesystem", "none"):
        raise ValueError("unknown graph selection")
    if corpus not in (None, "all", "vault", "memory"):
        raise ValueError("unknown corpus selection")
    texts, searches = list(texts), list(dict.fromkeys(searches))
    names, paths = [relative_name(value) for value in names], [markdown_path(value) for value in paths]
    if not (texts or searches or names or paths):
        raise ValueError("supply at least one --name, --path, --search, or --text")
    if any(not isinstance(text, str) or not text.strip() for text in texts + searches):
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
            source = note_observation(vault, value, brief=brief)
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

    if names or searches:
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
    native = []
    for query in searches:
        entry = {"query": query, "paths": []}
        native.append(entry)
        try:
            hits, more = cli.search(query, k, corpus)
        except ValueError as exc:
            errors.append({"channel": "obsidian", "query": query, "error": str(exc)})
            entry["status"] = "unavailable"
            continue
        entry["has_more"] = more
        for path in hits:
            note = nominate_path(path, {"channel": "obsidian", "query": query})
            if note:
                entry["paths"].append(note)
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
    for entry in native:
        entry["paths"] = [p for p in entry["paths"] if candidates[p]["observation_status"] == "current"]
    if index_header is not None:
        revisions = index_header.pop("source_sha256", {})
        for facet in ranked:
            rejected = verify_ranking(facet, observations, candidates, revisions)
            errors.extend({"channel": "ranked", "query_index": facet["query_index"], **hit}
                          for hit in rejected)
    limits = [
        "Nominations do not establish relevance, current priorities, or exhaustive coverage.",
        "Source identity is SHA-256 of the raw file. Declared fields are top-level text; authorship and adoption are not interpreted.",
        "Previews normalize newlines and omit frontmatter; open originals before interpretation.",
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
    channels = {"named": named_channel, "ranked": ranked}
    if native:
        channels["obsidian"] = native
    result = provider_result(
        "vault-context-query", "nominate",
        "partial" if errors or graph_partial or missing_nominations or any(
            entry.get("has_more") for entry in native) else "complete",
        scope={"vault": str(vault), "names": names, "paths": paths, "text_facets": texts,
               "ambient": {"enabled": bool(texts or searches), "k_per_facet": k,
                           "rank": rank, "corpus": corpus or "all", "graph": graph},
               "unobserved": limits},
        freshness={"observed_at": observed_at, "index": index_header,
                   "selected_source_checks": current},
        records=list(candidates.values()), errors=errors,
        version=VERSION, channels=channels, index_refresh=refresh, byte_limit=max_bytes)
    if brief or passages:
        result = reading_list(result, passages=passages)
    encoded = canonical(result) + b"\n"
    if len(encoded) > max_bytes:
        raise ValueError(f"complete nomination manifest exceeds max-bytes ({len(encoded)} > {max_bytes}); no content was truncated")
    return result


def reading_list(result, *, passages=False):
    """Project verified channels only. Raw nomination reasons can include stale hits."""
    scope, fresh = result["scope"], result["freshness"]
    facets = []
    show = set()
    for query in result["channels"]["ranked"]:
        hits = query.get("results", [])
        entry = {"question": query["text"], "paths": [h["note"] for h in hits]}
        if passages:
            entry["matches"] = {h["note"]: h["snippet"] for h in hits
                                if h.get("snippet") and h.get("unit") == "block"}
            show.update(set(entry["paths"]) - entry["matches"].keys())
        if "status" in query:
            entry["status"] = query["status"]
        if "candidate_ranking" in query:
            entry["named_order"] = query["candidate_ranking"]
        facets.append(entry)
    paths = {k: result["channels"][k] for k in ("named", "obsidian") if k in result["channels"]}
    if passages:
        show.update(c["note"] for q in paths["named"] for c in q["candidates"])
        show.update(p for q in paths.get("obsidian", []) for p in q["paths"])
        openings = paths["openings"] = {}
        for source in result["records"]:
            if source["note"] in show and source["observation_status"] == "current":
                preview = source["preview"]
                openings[source["note"]] = preview["text"] + ("…" if preview["truncated"] else "")
    return provider_result(result["provider"], "reading-list", result["status"],
                           scope={"vault": scope["vault"], **scope["ambient"]},
                           freshness={"observed_at": fresh["observed_at"],
                                      "index": (fresh["index"] or {}).get("freshness")},
                           records=facets, errors=result["errors"], **paths)


def link_passage(text, number, link):
    """Keep wrapped prose together within the excerpt budget."""
    lines = text.splitlines()
    line = lines[number]
    index = line.index(link)

    def prose(i, *, wrapped=False):
        s = lines[i].strip()
        if not s or s in ("***", "---") or s.startswith(("#", "~~~", "```")):
            return False
        return not wrapped or not re.match(r"(?:[-*+>]|\d+[.)])\s|!?\[\[[^\]]+\]\]$", s)

    if line.strip() != link:
        # Preserve the original line excerpt. Only spend spare room on wrapped prose.
        width = 360 + len(link) + 100
        if len(line) > width:
            left = max(0, min(index - 360, len(line) - width))
            return line[left:left + width], True
        start, end = number, number + 1
        if prose(number, wrapped=True):
            while start and prose(start - 1, wrapped=True):
                start -= 1
            while end < len(lines) and prose(end, wrapped=True):
                end += 1
        prefix = sum(len(s) + 1 for s in lines[start:number])
        paragraph = "\n".join(lines[start:end])
        left = max(0, min(prefix, len(paragraph) - width))
        return paragraph[left:left + width], len(paragraph) > width
    end = number
    while end and (not lines[end-1].strip() or re.fullmatch(
            r"!?\[\[[^\]]+\]\]", lines[end-1].strip())):
        end -= 1
    start = end
    while start and prose(start - 1):
        start -= 1
    context = "\n".join(lines[start:end])
    return (context[-360:] + "\n" + link if context else link), len(context) > 360


def revisit(vault, path, *, from_sync=None, limit=10, offset=0):
    """Show the actual passages around a question without inferring dependencies."""
    from obsidian_cli import ObsidianCLI

    if not 1 <= limit <= 30 or offset < 0:
        raise ValueError("use limit 1..30 and nonnegative offset")
    vault = Path(vault).expanduser().resolve(strict=True)
    seed = markdown_path(path)
    client = ObsidianCLI(vault, timeout=15)
    original = snapshot(seed, exact_path(seed, vault, inside=vault))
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
    sources, records = {seed: original}, []
    for edge in edges[offset:offset + limit]:
        name = edge["source"]
        try:
            if name not in sources:
                sources[name] = snapshot(name, exact_path(name, vault, inside=vault))
            text = sources[name]["text"]
            if edge["line"]:
                edge["passage"], clipped = link_passage(text, edge["line"] - 1, edge["link"])
                if clipped:
                    edge["passage_truncated"] = True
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
                           records=records, errors=errors[:5], sync_diff=diff)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    again = sub.add_parser("revisit", help="inspect draft passages, objections and a Sync revision")
    add_vault_argument(again)
    again.add_argument("--path", required=True, help="exact vault-relative Markdown file")
    again.add_argument("--from-sync", type=int, help="compare this numbered Sync version with current")
    again.add_argument("--limit", type=int, default=10)
    again.add_argument("--offset", type=int, default=0)
    from conversation_query import STORES
    chats = sub.add_parser("chats", help="find local ChatGPT Work/Codex, Claude Code and Antigravity exchanges")
    select = chats.add_mutually_exclusive_group()
    select.add_argument("--text", action="append", help="literal phrase, repeat to require all")
    select.add_argument("--at", help="reopen a result with two visible turns on either side")
    chats.add_argument("--host", choices=STORES)
    chats.add_argument("--thread", help="list one exact thread ID, optionally filtered by --text")
    chats.add_argument("--since", help="search from YYYY-MM-DD inclusive, computer's local time")
    chats.add_argument("--include-replies", action="store_true", help="also search assistant messages")
    chats.add_argument("--limit", type=int, default=6, help="search results per page, 1..20 (default 6)")
    chats.add_argument("--offset", type=int, default=0,
                       help="skip results, or use the selected turn's next_offset with --at")
    command = sub.add_parser("nominate", help="check paths and names, search Obsidian or rank questions")
    add_vault_argument(command)
    command.add_argument("--text", action="append", default=[],
                         help="text facet for neighbour retrieval (repeatable)")
    command.add_argument("--search", action="append", default=[],
                         help="native Obsidian search, separate from ranked results (repeatable)")
    command.add_argument("--name", action="append", default=[],
                         help="note name or alias, with or without .md (repeatable)")
    command.add_argument("--path", action="append", default=[],
                         help="exact vault-relative Markdown path (repeatable)")
    command.add_argument("--k", type=int, default=10)
    command.add_argument("--graph", choices=("configured", "obsidian", "filesystem", "none"),
                         default="none", help="optional graph expansion for ranked text facets")
    command.add_argument("--corpus", choices=("memory", "vault", "all"),
                         help="scope for --search and --text")
    command.add_argument("--rank", choices=("both", "embedding", "lexical"), default="both")
    command.add_argument("--no-refresh", action="store_true")
    view = command.add_mutually_exclusive_group()
    view.add_argument("--brief", action="store_true", help="paths grouped by question")
    view.add_argument("--passages", action="store_true",
                      help="compact matched blocks and note openings, problem side first")
    command.add_argument("--max-bytes", type=int, required=True)
    command.add_argument("--out", help="new manifest file; existing files are never replaced")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        if args.command == "revisit":
            emit_json_utf8(revisit(args.vault, args.path, from_sync=args.from_sync,
                                   limit=args.limit, offset=args.offset))
            return 0
        if args.command == "chats":
            from conversation_query import lookup
            result = lookup(terms=args.text or (), at=args.at, host=args.host,
                            include_replies=args.include_replies, limit=args.limit,
                            offset=args.offset, thread=args.thread, since=args.since)
            emit_json_utf8(result)
            return int(result["status"] == "unavailable")
        result = nominate(args.vault, texts=args.text, searches=args.search, names=args.name,
                          paths=args.path, k=args.k,
                          graph=args.graph, corpus=args.corpus, rank=args.rank,
                          refresh_index=not args.no_refresh, max_bytes=args.max_bytes,
                          brief=args.brief, passages=args.passages)
        if args.out:
            output = Path(os.path.abspath(Path(args.out).expanduser()))
            for candidate in (output, *output.parents):
                if candidate.exists() and reparse(candidate):
                    raise ValueError(f"reparse output boundary: {candidate}")
            output.parent.resolve(strict=True)
            with output.open("xb") as stream:
                stream.write(canonical(result) + b"\n")
        else:
            emit_json_utf8(result, compact=True)
        return 0
    except (OSError, ValueError) as exc:
        emit_json_utf8({"status": "unavailable", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
