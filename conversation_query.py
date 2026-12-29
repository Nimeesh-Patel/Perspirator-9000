"""Local transcript lookup for context_query. No persistent index or writes."""

from bisect import insort
from collections import deque
from datetime import date, datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re

from contracts import provider_result, reparse

STORES = {
    "claude": (".claude/projects", "*/*.jsonl"),
    "codex": (".codex/sessions", "*/*/*/rollout-*.jsonl*"),
    "gemini": (".gemini/antigravity/brain", "*/.system_generated/logs"),
}


def visible_turn(host, row):
    """Use public messages only. Do not ingest tools, thinking or skill expansions."""
    kind = row.get("type")
    if host == "gemini":
        text = row.get("content", "")
        if kind == "USER_INPUT":
            request = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
            if request:
                return "user", request[1]
        elif kind == "PLANNER_RESPONSE" and text:
            return "assistant", text
        return
    if host == "claude":
        if kind not in ("user", "assistant") or row.get("isMeta") or row.get("isSidechain"):
            return
        role, content = kind, row["message"]["content"]
    else:
        data = row.get("payload", {})
        if kind == "event_msg" and data.get("type") in ("user_message", "agent_message"):
            return ("user" if data["type"] == "user_message" else "assistant"), data["message"]
        if kind != "response_item" or data.get("type") != "message":
            return
        role, content = data.get("role"), data["content"]
        if role not in ("user", "assistant") or data.get("phase") == "commentary":
            return
    text = content if isinstance(content, str) else "\n".join(
        block["text"] for block in content if block.get("type") in ("text", "input_text", "output_text"))
    if role == "user":
        if text.startswith(("<command-message>", "<command-name>")):
            args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
            return ("user", args[1]) if args else None
        if text.startswith(("<local-command", "<task-notification", "<system-reminder",
                            "<environment_context>", "# AGENTS.md instructions", "<skill>",
                            "This session is being continued", "<ide_opened_file")):
            return
    if text:
        return role, text


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def open_log(path):
    if path.suffix != ".zst":
        return path.open("rb")
    try:
        import zstandard
    except ImportError as exc:
        raise OSError("compressed sessions need zstandard") from exc
    return io.BufferedReader(zstandard.open(path, "rb"))


def logs(root, pattern, name, at):
    for path in sorted(root.glob(pattern)):
        if name == "gemini":
            full = path / "transcript_full.jsonl"
            compact = path / "transcript.jsonl"
            if full.exists():
                yield full
                if not at or not compact.exists():
                    continue
            yield compact
        elif path.name.endswith((".jsonl", ".jsonl.zst")):
            yield path


def lookup(*, terms=(), at=None, host=None, include_replies=False, limit=6, offset=0,
           thread=None, since=None, home=None):
    """Search literal phrases, list a thread or reopen a verified exchange."""
    home = home or Path.home()
    terms = [" ".join(t.casefold().split()) for t in terms]
    if thread is not None and not thread.strip():
        raise ValueError("--thread needs an exact thread ID")
    if not (at or terms or thread) or (at and terms) or not all(terms):
        raise ValueError("supply --text, an exact --thread, or --at. Omit --text to list a thread")
    if not 1 <= limit <= 20 or offset < 0:
        raise ValueError("use --limit 1..20 and a nonnegative --offset")
    if at and not re.fullmatch(r"[0-9a-f]{20}:\d+:[0-9a-f]{20}", at):
        raise ValueError("use the exact locator from a search result")
    if at and (thread or since):
        raise ValueError("--thread and --since filter searches only")
    cutoff = date.fromisoformat(since) if since else None
    matches, errors, counts = [], [], {}
    total = skipped = truncated = 0
    for name, (directory, pattern) in STORES.items():
        if host and name != host:
            continue
        root = home / directory
        counts[name] = 0
        for path in logs(root, pattern, name, at):
            if at and matches:
                break
            relative = path.relative_to(home).as_posix()
            # Both Gemini representations share the old logical path. Recheck
            # line and text digest before accepting either as the selected turn.
            identity = path.with_name("transcript.jsonl") if name == "gemini" else path
            key = digest(identity.relative_to(home).as_posix().removesuffix(".zst"))
            if at and key != at.split(":")[0]:
                continue
            session = path.parents[2].name if name == "gemini" else path.name.split(".")[0]
            if thread and name != "codex" and session != thread:
                continue
            if not path.is_file() or any(reparse(p) for p in (path, *path.parents) if p.is_relative_to(home)):
                errors.append([relative, "not a regular local log"])
                continue
            if name == "gemini" and path.name == "transcript.jsonl":
                errors.append([relative, "compact Gemini transcript may omit content"])
            previous = None
            # Continuations need only the selected turn.
            nearby = deque(maxlen=0 if offset else 2)
            remaining = None
            try:
                with open_log(path) as stream:
                    for line, raw in enumerate(stream, 1):
                        try:
                            row = json.loads(raw)
                            if name == "codex" and row.get("type") == "session_meta":
                                session = row["payload"]["id"]
                                if thread and session != thread:
                                    break
                                continue
                            if thread and session != thread:
                                continue
                            if (name == "gemini" and row.get("type") in ("USER_INPUT", "PLANNER_RESPONSE")
                                    and "content" in (row.get("truncated_fields") or [])):
                                truncated += 1
                            turn = visible_turn(name, row)
                            if not turn or not turn[1].strip():
                                continue
                            role, text = turn
                            text = text.strip()
                        except (KeyError, AttributeError, TypeError, ValueError):
                            skipped += 1
                            continue
                        # Older Codex logs mirror a message in both event and response rows.
                        kind = row.get("type")
                        if (name == "codex" and previous and previous[:2] == (role, text)
                                and previous[2] != kind):
                            previous = None
                            continue
                        previous = role, text, kind
                        stamp = row.get("timestamp") or row.get("created_at")
                        if not at:
                            if role != "user" and not include_replies:
                                continue
                            folded = " ".join(text.casefold().split())
                            if not all(t in folded for t in terms):
                                continue
                            try:
                                when = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
                                day = when.astimezone().date() if when else None
                                order = -when.timestamp() if when else float("inf")
                            except (TypeError, ValueError, AttributeError, OverflowError, OSError):
                                day, order = None, float("inf")
                            if not day and (stamp or cutoff):
                                skipped += 1
                            if cutoff and (not day or day < cutoff):
                                continue
                            text_out = " ".join(text.split())
                            start = max(0, folded.find(terms[0]) - 120) if terms else 0
                            size = 420
                        locator = f"{key}:{line}:{digest(role + chr(0) + text)}"
                        if at:
                            text_out, start, size = text, offset if locator == at else 0, 2400
                        record = dict(host=name, thread=session, source=relative, line=line,
                                      at=locator, date=stamp,
                                      role=role, text=text_out[start:start+size],
                                      start=start, characters=len(text_out),
                                      truncated=start > 0 or len(text_out) > size,
                                      has_more=start+size < len(text_out))
                        if at:
                            if locator == at:
                                matches.extend(nearby)
                                record["selected"] = True
                                if record["has_more"]:
                                    record["next_offset"] = start + size
                                remaining = nearby.maxlen + 1
                            if remaining is not None:
                                matches.append(record)
                                remaining -= 1
                                if not remaining:
                                    break
                            nearby.append(record)
                        else:
                            total += 1
                            insort(matches, (order, record), key=lambda item: item[0])
                            del matches[offset+limit:]
                    if not thread or session == thread:
                        counts[name] += 1
            except Exception as exc:
                errors.append([relative, type(exc).__name__ + ": " + str(exc)[:140]])
        if not counts[name] and not at and not thread:
            errors.append([name, "no local transcripts opened"])
    if at and not matches:
        errors.append(["locator", "source unavailable or selected message changed"])
    if thread and not sum(counts.values()):
        errors.append(["thread", "no matching local transcript opened"])
    status = "partial" if skipped or truncated or errors else "complete"
    if not sum(counts.values()) or at and not matches:
        status = "unavailable"
    return provider_result("local-conversations", "exchange" if at else "search", status,
                           scope=dict(files=counts, malformed_rows=skipped, truncated_rows=truncated,
                                      errors=len(errors), tool_results_included=False,
                                      since=since, thread=thread,
                                      matches=total if not at else None, offset=offset,
                                      messages="selected turn" if at and offset else
                                      "visible adjacent turns" if at else
                                      "user and assistant" if include_replies else "user"),
                           freshness={"read_at": datetime.now(timezone.utc).isoformat()},
                           records=matches if at else [r for _, r in matches[offset:]], errors=errors[:5])
