"""Local transcript lookup for context_query. No persistent index or writes."""

from collections import deque
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re

from contracts import provider_result
from role_harness import reparse

STORES = {
    "claude": (".claude/projects", "*/*.jsonl"),
    "codex": (".codex/sessions", "*/*/*/rollout-*.jsonl*"),
    "gemini": (".gemini/antigravity/brain", "*/.system_generated/logs/transcript.jsonl"),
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


def lookup(*, terms=(), at=None, host=None, include_replies=False, limit=6, offset=0,
           home=None):
    """Search literal phrases or reopen one verified turn with its adjacent messages."""
    home = home or Path.home()
    terms = [" ".join(t.casefold().split()) for t in terms]
    if bool(at) == bool(terms) or not all(terms) or not 1 <= limit <= 20 or offset < 0:
        raise ValueError("supply nonempty --text or --at, limit 1..20 and nonnegative offset")
    if at and not re.fullmatch(r"[0-9a-f]{20}:\d+:[0-9a-f]{20}", at):
        raise ValueError("use the exact locator from a search result")
    matches, errors, counts = [], [], {}
    total = skipped = 0
    for name, (directory, pattern) in STORES.items():
        if host and name != host:
            continue
        root = home / directory
        counts[name] = 0
        for path in sorted(root.glob(pattern)):
            if not (path.name.endswith(".jsonl") or path.name.endswith(".jsonl.zst")):
                continue
            relative = path.relative_to(home).as_posix()
            key = digest(relative.removesuffix(".zst"))
            if at and key != at.split(":")[0]:
                continue
            if not path.is_file() or any(reparse(p) for p in (path, *path.parents) if p.is_relative_to(home)):
                errors.append([relative, "not a regular local log"])
                continue
            thread = path.parents[2].name if name == "gemini" else path.name.split(".")[0]
            previous = None
            nearby = deque(maxlen=2)
            remaining = None
            try:
                with open_log(path) as stream:
                    counts[name] += 1
                    for line, raw in enumerate(stream, 1):
                        try:
                            row = json.loads(raw)
                            if row.get("type") == "session_meta":
                                thread = row["payload"]["id"]
                                continue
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
                        locator = f"{key}:{line}:{digest(role + chr(0) + text)}"
                        if not at:
                            if role != "user" and not include_replies:
                                continue
                            folded = " ".join(text.casefold().split())
                            if not all(t in folded for t in terms):
                                continue
                            text_out = " ".join(text.split())
                            start = max(0, folded.find(terms[0]) - 120)
                            size = 420
                        else:
                            text_out, start, size = text, offset if locator == at else 0, 2400
                        record = dict(host=name, thread=thread, source=relative, line=line,
                                      at=locator,
                                      date=row.get("timestamp") or row.get("created_at"),
                                      role=role, text=text_out[start:start+size],
                                      start=start, characters=len(text_out),
                                      truncated=start > 0 or len(text_out) > size)
                        if at:
                            if locator == at:
                                matches.extend(nearby)
                                record["selected"] = True
                                remaining = 3
                            if remaining is not None:
                                matches.append(record)
                                remaining -= 1
                                if not remaining:
                                    break
                            nearby.append(record)
                        else:
                            total += 1
                            matches.append(record)
                            matches.sort(key=lambda m: m["date"] or "", reverse=True)
                            del matches[offset+limit:]
            except Exception as exc:
                errors.append([relative, type(exc).__name__ + ": " + str(exc)[:140]])
        if not counts[name] and not at:
            errors.append([name, "no local transcripts opened"])
    if at and not matches:
        errors.append(["locator", "source unavailable or selected message changed"])
    status = "partial" if skipped or errors else "complete"
    if not sum(counts.values()) or at and not matches:
        status = "unavailable"
    return provider_result("local-conversations", "exchange" if at else "search", status,
                           scope=dict(files=counts, malformed_rows=skipped, errors=len(errors),
                                      matches=total if not at else None, offset=offset,
                                      messages="visible adjacent turns" if at else
                                      "user and assistant" if include_replies else "user"),
                           freshness={"read_at": datetime.now(timezone.utc).isoformat()},
                           records=matches if at else matches[offset:], errors=errors[:5])
