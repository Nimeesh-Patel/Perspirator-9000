#!/usr/bin/env python3
"""Stable contracts shared by source and evidence-provider adapters."""

import hashlib
import json
import math
import os
import re
import stat
import sys
from pathlib import Path, PurePosixPath


LOCATOR = re.compile(r"^[a-z][a-z0-9+.\-]*://\S+$", re.IGNORECASE)
SOURCE_COMPLETENESS = {"complete", "partial", "indeterminate"}
WITHDRAWAL_STATES = {"active", "withdrawn"}
PROVIDER_STATUSES = {"complete", "partial", "unavailable", "stale",
                     "indeterminate"}


def emit_json_utf8(value, *, indent=2, stream=None, compact=False):
    """Write a provider result as UTF-8. Compact output matches bounded manifests."""
    stream = sys.stdout if stream is None else stream
    payload = (canonical(value) if compact else
               json.dumps(value, ensure_ascii=False, indent=indent).encode("utf-8")) + b"\n"
    binary = getattr(stream, "buffer", None)
    if binary is not None:
        binary.write(payload)
    else:  # StringIO and other embedding streams have no binary layer.
        stream.write(payload.decode("utf-8"))


def source_record(source_id, text, locator, *, provider, completeness="complete",
                  withdrawal_state="active", provenance=None, **fields):
    record = {
        "id": str(source_id).strip(),
        "text": text,
        "locator": locator,
        "provenance": provenance or {"provider": provider},
        "completeness": completeness,
        "withdrawal_state": withdrawal_state,
    }
    record.update(fields)
    return validate_source_record(record)


def validate_source_record(record):
    if not isinstance(record, dict):
        raise ValueError("source record is not an object")
    missing = [key for key in ("id", "text", "locator", "provenance",
                                "completeness", "withdrawal_state")
               if key not in record]
    if missing:
        raise ValueError("source record missing: " + ", ".join(missing))
    if not isinstance(record["id"], str) or not record["id"].strip():
        raise ValueError("source record id is empty")
    if not isinstance(record["text"], str) or not record["text"].strip():
        raise ValueError(f"source {record['id']} text is empty")
    if (not isinstance(record["locator"], str)
            or not LOCATOR.fullmatch(record["locator"])):
        raise ValueError(f"source {record['id']} needs a locator URI")
    provenance = record["provenance"]
    if (not isinstance(provenance, dict)
            or not isinstance(provenance.get("provider"), str)
            or not provenance["provider"].strip()):
        raise ValueError(f"source {record['id']} needs provenance.provider")
    if (record["completeness"] not in SOURCE_COMPLETENESS
            and not record.get("completeness_explanation")):
        raise ValueError(
            f"source {record['id']} has nonstandard completeness without explanation")
    if (record["withdrawal_state"] not in WITHDRAWAL_STATES
            and not record.get("withdrawal_explanation")):
        raise ValueError(
            f"source {record['id']} has nonstandard withdrawal_state without explanation")
    return record


def provider_result(provider, capability, status, *, scope, freshness,
                    records=None, errors=None, status_explanation=None, **fields):
    result = {
        "provider": provider,
        "capability": capability,
        "status": status,
        "scope": scope,
        "freshness": freshness,
        "records": list(records or []),
        "errors": list(errors or []),
    }
    if status_explanation:
        result["status_explanation"] = status_explanation
    result.update(fields)
    return validate_provider_result(result)


def validate_provider_result(result):
    if not isinstance(result, dict):
        raise ValueError("provider result is not an object")
    for key in ("provider", "capability", "status", "scope", "freshness",
                "records", "errors"):
        if key not in result:
            raise ValueError(f"provider result missing: {key}")
    if (not isinstance(result["provider"], str)
            or not result["provider"].strip()
            or not isinstance(result["capability"], str)
            or not result["capability"].strip()):
        raise ValueError("provider and capability must be non-empty text")
    if (not isinstance(result["status"], str)
            or not result["status"].strip()):
        raise ValueError("provider status must be non-empty text")
    if (result["status"] not in PROVIDER_STATUSES
            and not result.get("status_explanation")):
        raise ValueError("nonstandard provider status needs status_explanation")
    if not isinstance(result["scope"], dict) or not isinstance(result["freshness"], dict):
        raise ValueError("provider scope and freshness must be objects")
    if not isinstance(result["records"], list) or not isinstance(result["errors"], list):
        raise ValueError("provider records and errors must be lists")
    return result


def status_for(records, errors, incomplete=False):
    if errors or incomplete:
        return "partial" if records else "unavailable"
    return "complete"


# Shared local source identity and revision checks.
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


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def finite_json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"non-finite JSON number: {value}")
    return number


def json_text(text):
    try:
        return json.loads(text.removeprefix("\ufeff"), object_pairs_hook=unique_object,
                          parse_float=finite_json_float, parse_constant=finite_json_float)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def reparse(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0)
                                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def exact_path(value, base, *, inside=None):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("file path must be nonempty text")
    supplied = Path(value).expanduser()
    # Explicit external paths are supported. Relative paths cannot escape their
    # declared base, including through a link/junction.
    if ".." in supplied.parts:
        raise ValueError(f"parent traversal in file path: {value}")
    lexical = Path(os.path.abspath(supplied if supplied.is_absolute() else base / supplied))
    for candidate in (lexical, *lexical.parents):
        if candidate.exists() and reparse(candidate):
            raise ValueError(f"reparse boundary: {candidate}")
    resolved = lexical.resolve(strict=True)
    boundary = inside if inside is not None else (base if not supplied.is_absolute() else None)
    if boundary is not None and not resolved.is_relative_to(boundary):
        raise ValueError(f"file escapes declared root: {value}")
    if not resolved.is_file():
        raise ValueError(f"input is not a regular file: {resolved}")
    return resolved


def _revision(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def snapshot(identity, path, max_bytes=None):
    before = _revision(path)
    if max_bytes is not None and before[0] > max_bytes:
        raise ValueError(f"input exceeds max-bytes without truncation: {path}")
    with path.open("rb") as stream:
        raw = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError(f"input exceeds max-bytes without truncation: {path}")
    if before != _revision(path):
        raise ValueError(f"input changed while reading: {path}")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise ValueError(f"input is not valid UTF-8: {path}") from exc
    return {"id": identity, "path": str(path), "sha256": digest(raw),
            "bytes": len(raw), "text": text}


def freshness(artifacts):
    observations = []
    for item in artifacts:
        try:
            path = exact_path(item["path"], Path(item["path"]).parent)
            before = _revision(path)
            current = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    current.update(chunk)
            if before != _revision(path):
                raise ValueError(f"input changed while checking: {path}")
            status = "current" if current.hexdigest() == item["sha256"] else "changed"
        except (OSError, ValueError) as exc:
            observations.append({"id": item["id"], "status": "unavailable", "error": str(exc)})
        else:
            observations.append({"id": item["id"], "status": status})
    return observations
