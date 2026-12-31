#!/usr/bin/env python3
"""Refresh active instructions and build or check host-neutral role packets.

Role meaning and authority remain in active vault Markdown. This tool starts no
workers, makes no semantic review judgment, and grants no permission to write.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from adapters import add_vault_argument
from contracts import (SOURCE_COMPLETENESS, canonical, digest, emit_json_utf8, exact_path,
                       freshness, json_text, relative_name, reparse, snapshot)
from note_chunks import frontmatter_fields, section, unfenced_lines


ROLE_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
RUNTIME = "memory/perspirator/Perspirator.md"
BOOTSTRAP = "memory/perspirator/Bootstrap.md"
ARGUMENT_POLICY = "memory/policies/Explanatory Argument Policy.md"
CORRECTION = "memory/perspirator/Error Correction role.md"
STARTUP = (BOOTSTRAP, RUNTIME, ARGUMENT_POLICY, "memory/policies/Recall.md", CORRECTION,
           "memory/perspirator/Optimism role.md")
STARTUP_PARTS = {"research": tuple(name for name in STARTUP if name != RUNTIME),
                 "runtime": (RUNTIME,)}
DELEGATION = "memory/perspirator/Role Delegation.md"
VERSION = 2


def required_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")


def active(text, label):
    fields = frontmatter_fields(text.removeprefix("\ufeff"))
    if fields.get("status") != "active":
        raise ValueError(f"{label} must have status: active")
    return fields


def refresh(vault, inputs, *, only=False):
    """Read active instructions, omitting only text the caller still holds."""
    vault = Path(vault).expanduser().resolve(strict=True)
    revisions = {}
    for spec in inputs:
        name, _, seen = spec.partition("=")
        name = relative_name(name)
        if not re.fullmatch(r"memory/(perspirator|policies)/[^/:=]+\.md", name):
            raise ValueError(f"expected an instruction path: {name}")
        if name in revisions:
            raise ValueError(f"duplicate instruction: {name}")
        revisions[name] = seen
    if only and not revisions:
        raise ValueError("--only needs at least one instruction path")
    result = {}
    if not only:
        revisions = dict.fromkeys(STARTUP, "") | revisions
    for name, seen in revisions.items():
        item = snapshot(name, exact_path(name, vault, inside=vault))
        active(item["text"], name)
        result[name] = {"sha256": item["sha256"]}
        if seen != item["sha256"]:
            result[name]["text"] = item["text"]
    return result


def role_metadata(item, vault):
    fields = active(item["text"], item["path"])
    role = fields.get("role", "")
    if not ROLE_ID.fullmatch(role) or fields.get("type") != "configuration":
        raise ValueError(f"malformed active role declaration: {item['path']}")
    required_text(fields.get("title"), "role title")
    clean = "\n".join(unfenced_lines(item["text"].removeprefix("\ufeff")))
    if sum(line.strip().casefold() == "## problem" for line in clean.splitlines()) != 1:
        raise ValueError(f"role requires one ## Problem section: {item['path']}")
    problem = section(clean, "## Problem")
    required_text(problem, "role problem")
    return {"id": role, "title": fields["title"], "problem": problem,
            "path": Path(item["path"]).relative_to(vault).as_posix(),
            "sha256": item["sha256"]}


def list_roles(vault):
    vault = Path(vault).expanduser().resolve(strict=True)
    base = vault / "memory/perspirator"
    if not base.is_dir() or reparse(base):
        raise ValueError(f"role directory unavailable or linked: {base}")
    roles = {}
    def scan_failed(error):
        raise ValueError(f"role directory scan unavailable: {error}") from error

    for current, directories, files in os.walk(base, followlinks=False, onerror=scan_failed):
        for name in list(directories):
            if reparse(Path(current) / name):
                raise ValueError(f"unobserved role directory: {Path(current) / name}")
        for name in sorted(files):
            if not name.endswith(".md"):
                continue
            path = exact_path(str(Path(current) / name), vault, inside=vault)
            item = snapshot("role", path)
            fields = frontmatter_fields(item["text"].removeprefix("\ufeff"))
            if "role" not in fields or fields.get("status") != "active":
                continue
            role = role_metadata(item, vault)
            if role["id"] in roles:
                raise ValueError(f"duplicate active role id: {role['id']}")
            roles[role["id"]] = role
    return sorted(roles.values(), key=lambda value: value["id"])


def review(vault, stream, sources, max_bytes):
    """Put a chat passage beside live criteria and selected originals, without a file."""
    if max_bytes <= 0:
        raise ValueError("max-bytes must be positive")
    raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("draft exceeds max-bytes")
    text = raw.decode("utf-8")
    required_text(text, "draft")
    vault = Path(vault).expanduser().resolve(strict=True)
    inputs, remaining = [], max_bytes - len(raw)
    criteria = (ARGUMENT_POLICY, CORRECTION)
    for name in dict.fromkeys([*criteria, *map(relative_name, sources)]):
        if not name.endswith(".md"):
            raise ValueError("review sources must be vault Markdown files")
        item = snapshot(name, exact_path(name, vault, inside=vault), remaining)
        if name in criteria:
            active(item["text"], name)
        remaining -= item["bytes"]
        inputs.append(item)
    result = {"draft": text, "draft_sha256": digest(raw), "inputs": inputs}
    if len(canonical(result)) + 1 > max_bytes:
        raise ValueError("review exceeds max-bytes; narrow the passage or sources")
    if any(item["status"] != "current" for item in freshness(inputs)):
        raise ValueError("input changed during review preparation")
    return result


def validate_request(request):
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    seed = request.get("seed")
    if not isinstance(seed, dict):
        raise ValueError("seed must contain text and provenance")
    required_text(seed.get("text"), "seed.text")
    if not isinstance(seed.get("provenance"), dict) or not seed["provenance"]:
        raise ValueError("seed.provenance must be a nonempty object")
    for field in ("question", "expected_return"):
        required_text(request.get(field), field)
    for field in ("sources", "policies", "dependencies"):
        if not isinstance(request.get(field), list):
            raise ValueError(f"{field} must be an explicit list")
    for value in request["policies"]:
        required_text(value, "selected policy path")
    if not isinstance(request.get("authority"), dict) or not request["authority"]:
        raise ValueError("authority must be an explicit nonempty object")
    for field, value in [("reviewed_target", request.get("reviewed_target")),
                         *[(f"sources/{i}", value)
                           for i, value in enumerate(request["sources"])]]:
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be an object")
        required_text(value.get("path"), f"{field}.path")
        if not isinstance(value.get("provenance"), dict) or not value["provenance"]:
            raise ValueError(f"{field}.provenance must be a nonempty object")
        if field.startswith("sources/"):
            required_text(value.get("completeness"), f"{field}.completeness")
            if (value["completeness"] not in SOURCE_COMPLETENESS
                    and not value.get("completeness_explanation")):
                raise ValueError(f"{field} nonstandard completeness requires completeness_explanation")


def input_paths(vault, role, request_path, request):
    """Enumerate exact inputs only; no locator execution or directory expansion."""
    paths = [("runtime", exact_path(RUNTIME, vault, inside=vault)),
             ("delegation_contract", exact_path(DELEGATION, vault, inside=vault)),
             ("role", exact_path(role["path"], vault, inside=vault)),
             ("request", request_path),
             ("reviewed_target", exact_path(request["reviewed_target"]["path"],
                                             request_path.parent))]
    for i, value in enumerate(request["policies"]):
        if Path(value).is_absolute():
            raise ValueError("selected policies must be vault-relative paths")
        paths.append((f"policies/{i}", exact_path(value, vault, inside=vault)))
    paths.extend((f"sources/{i}", exact_path(value["path"], request_path.parent))
                 for i, value in enumerate(request["sources"]))
    return paths


def packet_body(packet):
    return {key: value for key, value in packet.items() if key != "packet_id"}


def build_packet(vault, role_id, request_file, output, max_bytes):
    if max_bytes <= 0:
        raise ValueError("max-bytes must be positive")
    vault = Path(vault).expanduser().resolve(strict=True)
    roles = {value["id"]: value for value in list_roles(vault)}
    if role_id not in roles:
        raise ValueError(f"active role not found: {role_id}")
    request_path = exact_path(str(request_file), Path.cwd())
    request_item = snapshot("request", request_path, max_bytes)
    request = json_text(request_item["text"])
    validate_request(request)
    role = roles[role_id]
    paths = input_paths(vault, role, request_path, request)
    output = Path(os.path.abspath(Path(output).expanduser()))
    if output.exists():
        raise ValueError(f"output directory must be new: {output}")
    parent = output.parent.resolve(strict=True)
    if not parent.is_dir() or parent != output.parent:
        raise ValueError("output parent must be an existing directory without linked traversal")
    for identity, path in paths:
        if path == output or path.is_relative_to(output):
            raise ValueError("input is contained by output directory")
    artifacts, remaining = [], max_bytes
    for identity, path in paths:
        item = request_item if identity == "request" else snapshot(identity, path, remaining)
        remaining -= item["bytes"]
        if remaining < 0:
            raise ValueError("complete inputs exceed max-bytes; no content was truncated")
        artifacts.append(item)
    for item in artifacts:
        if item["id"] in {"runtime", "delegation_contract", "role"} or item["id"].startswith("policies/"):
            active(item["text"], item["id"])
    role_item = next(item for item in artifacts if item["id"] == "role")
    if role_metadata(role_item, vault) != role:
        raise ValueError("role changed during packet creation")
    packet = {"version": VERSION, "vault": str(vault), "role": role,
              "request": request, "artifacts": artifacts,
              "byte_limit": max_bytes}
    packet["packet_id"] = digest(canonical(packet))
    encoded = canonical(packet) + b"\n"
    if len(encoded) > max_bytes:
        raise ValueError(f"complete packet exceeds max-bytes ({len(encoded)} > {max_bytes}); no content was truncated")
    if any(item["status"] != "current" for item in freshness(artifacts)):
        raise ValueError("input changed before packet output")
    output.mkdir()
    path = output / "packet.json"
    created = False
    try:
        with path.open("xb") as stream:
            created = True
            stream.write(encoded)
        if any(item["status"] != "current" for item in freshness(artifacts)):
            raise ValueError("input changed during packet output")
    except Exception:
        if created and path.is_file():
            path.unlink()
        if not any(output.iterdir()):
            output.rmdir()
        raise
    return packet


def validate_packet(packet):
    if not isinstance(packet, dict) or packet.get("version") != VERSION:
        raise ValueError("unsupported packet format")
    if packet.get("packet_id") != digest(canonical(packet_body(packet))):
        raise ValueError("packet identity mismatch")
    artifacts = packet.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError("packet artifacts missing")
    indexed = {}
    for item in artifacts:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("invalid artifact identity")
        if item["id"] in indexed:
            raise ValueError("duplicate artifact identity")
        if not isinstance(item.get("text"), str):
            raise ValueError(f"{item['id']} text must be text")
        required_text(item.get("path"), f"{item['id']} path")
        raw = item["text"].encode("utf-8")
        if item.get("sha256") != digest(raw) or item.get("bytes") != len(raw):
            raise ValueError(f"snapshot identity mismatch: {item['id']}")
        if not Path(item["path"]).is_absolute():
            raise ValueError("snapshot paths must be absolute exact file paths")
        indexed[item["id"]] = item
    request = packet.get("request")
    validate_request(request)
    if "request" not in indexed or json_text(indexed["request"]["text"]) != request:
        raise ValueError("request snapshot differs from request")
    vault = Path(packet["vault"])
    if not vault.is_absolute():
        raise ValueError("vault path must be absolute")
    role = packet["role"]
    if not isinstance(role, dict) or not isinstance(role.get("path"), str) or Path(role["path"]).is_absolute() or ".." in Path(role["path"]).parts:
        raise ValueError("role path must be vault-relative without traversal")
    # Validate the declared file set lexically before reopening anything. Unlike
    # input_paths this must still work when an original input has disappeared.
    request_path = Path(indexed["request"]["path"])
    expected = {"runtime": vault / RUNTIME, "delegation_contract": vault / DELEGATION,
                "role": vault / role["path"], "request": request_path}
    def declared(value, base, bounded=False):
        required_text(value, "declared input path")
        path = Path(value).expanduser()
        if ".." in path.parts or (bounded and path.is_absolute()):
            raise ValueError("invalid declared relative path")
        return path if path.is_absolute() else base / path
    expected["reviewed_target"] = declared(request["reviewed_target"]["path"], request_path.parent)
    expected.update((f"policies/{i}", declared(value, vault, True))
                    for i, value in enumerate(request["policies"]))
    expected.update((f"sources/{i}", declared(value["path"], request_path.parent))
                    for i, value in enumerate(request["sources"]))
    if set(indexed) != set(expected):
        raise ValueError("artifact set differs from explicit request")
    for identity, path in expected.items():
        if Path(indexed[identity]["path"]) != path:
            raise ValueError(f"artifact path differs from declared input: {identity}")
        if identity in {"runtime", "delegation_contract", "role"} or identity.startswith("policies/"):
            active(indexed[identity]["text"], identity)
    if role_metadata(indexed["role"], vault) != role:
        raise ValueError("role metadata differs from role snapshot")
    return indexed


def validate_response(response, packet, indexed):
    if not isinstance(response, dict) or response.get("packet_id") != packet["packet_id"]:
        raise ValueError("response belongs to another packet")
    if response.get("reviewed_target_sha256") != indexed["reviewed_target"]["sha256"]:
        raise ValueError("response reviewed target identity mismatch")
    coverage = response.get("coverage")
    if not isinstance(coverage, dict) or coverage.get("status") not in {"complete", "partial", "unavailable"}:
        raise ValueError("coverage requires complete, partial or unavailable status")
    for key in ("inspected", "limits"):
        if not isinstance(coverage.get(key), list):
            raise ValueError(f"coverage.{key} must be a list")
    inspected = coverage["inspected"]
    if any(not isinstance(value, str) or value not in indexed for value in inspected):
        raise ValueError("coverage inspected identity is not in packet")
    if coverage["status"] == "complete":
        if set(inspected) != set(indexed):
            raise ValueError("complete coverage requires every packet artifact")
    else:
        if not coverage["limits"]:
            raise ValueError("incomplete coverage requires a reason")
        if coverage["status"] == "partial" and "reviewed_target" not in inspected:
            raise ValueError("partial coverage requires the reviewed target")
    for reason in coverage["limits"]:
        required_text(reason, "coverage limit")
    for key in ("findings", "unresolved"):
        if not isinstance(response.get(key), list):
            raise ValueError(f"response {key} must be an explicit list")
    return response


def check_packet(packet_file, response_file=None):
    path = exact_path(str(packet_file), Path.cwd())
    raw = snapshot("packet", path)
    packet = json_text(raw["text"])
    indexed = validate_packet(packet)
    limit = packet.get("byte_limit")
    if type(limit) is not int or raw["bytes"] > limit:
        raise ValueError("packet exceeds its declared byte limit")
    response = None
    if response_file is not None:
        response_path = exact_path(str(response_file), Path.cwd())
        response = validate_response(json_text(snapshot("response", response_path)["text"]), packet, indexed)
    observations = freshness(packet["artifacts"])
    return {"packet_id": packet["packet_id"], "structure": "valid",
            "freshness": observations,
            "current": all(item["status"] == "current" for item in observations),
            "response": response,
            "boundary": "Structural identity and declared coverage only; no semantic pass or authorization."}


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("refresh", help="read startup, research, correction and selected instructions")
    add_vault_argument(load)
    selection = load.add_mutually_exclusive_group()
    selection.add_argument("--only", action="store_true", help="read just the supplied paths")
    selection.add_argument("--part", choices=STARTUP_PARTS,
                           help="one startup read for bounded hosts. Read both parts separately")
    load.add_argument("inputs", nargs="*", metavar="PATH[=SHA256]",
                      help="vault-relative path, optionally with the revision still in context")
    listing = sub.add_parser("list", help="list active Markdown-marked roles")
    add_vault_argument(listing)
    draft = sub.add_parser("review", help="prepare a self-check from UTF-8 stdin, no files written")
    add_vault_argument(draft)
    draft.add_argument("--source", action="append", default=[], help="exact vault Markdown path (repeatable)")
    draft.add_argument("--max-bytes", type=int, default=16384)
    packet = sub.add_parser("packet", help="create a complete bounded packet.json")
    add_vault_argument(packet)
    packet.add_argument("--role", required=True)
    packet.add_argument("--request", required=True)
    packet.add_argument("--out", required=True)
    packet.add_argument("--max-bytes", required=True, type=int,
                        help="maximum UTF-8 bytes of the complete packet")
    check = sub.add_parser("check", help="check packet identity and all live input freshness")
    check.add_argument("--packet", required=True)
    check.add_argument("--response")
    return parser.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        if args.command == "refresh":
            if args.part and args.inputs:
                raise ValueError("use --only for additional paths after both startup reads")
            result = refresh(args.vault, STARTUP_PARTS.get(args.part, args.inputs),
                             only=args.only or args.part is not None)
        elif args.command == "list":
            result = {"roles": list_roles(args.vault)}
        elif args.command == "review":
            result = review(args.vault, sys.stdin.buffer, args.source, args.max_bytes)
            emit_json_utf8(result, compact=True)
            return 0
        elif args.command == "packet":
            packet = build_packet(args.vault, args.role, args.request, args.out, args.max_bytes)
            result = {"packet_id": packet["packet_id"], "output": str(Path(args.out).resolve())}
        else:
            result = check_packet(args.packet, args.response)
        emit_json_utf8(result)
        return 1 if args.command == "check" and not result["current"] else 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
