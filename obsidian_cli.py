"""Native Obsidian link evidence for ranked retrieval and guarded renames.

This is one capability adapter, not retrieval policy. It preserves the exact
vault-relative ``path=`` contract and returns explicit unavailability instead
of silently confusing a closed app or stale CLI index with an empty result.
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote


_DISCONNECTED = "the cli is unable to find obsidian"


def _windows_clis():
    for root in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                 Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
                 / "Programs"):
        yield root / "Obsidian" / "Obsidian.com"


def default_executable():
    """Find the native CLI even when a Windows host inherited an old PATH."""
    on_path = shutil.which("obsidian")
    if on_path:
        return on_path
    if sys.platform == "win32":
        for candidate in _windows_clis():
            if candidate.is_file():
                return str(candidate)
    return "obsidian"


def _ensure_desktop(executable, vault):
    """Wait for an existing desktop or start the installed app once."""
    if (sys.platform != "win32" or Path(executable) not in _windows_clis()
            or not (vault / ".obsidian").is_dir()):
        return False
    processes = subprocess.run(
        [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/tasklist.exe",
         "/FI", "IMAGENAME eq Obsidian.exe", "/NH", "/FO", "CSV"],
        capture_output=True, timeout=5, check=True)
    if b'"obsidian.exe"' not in processes.stdout.lower():
        os.startfile(str(Path(executable).with_suffix(".exe")),
                     arguments="obsidian://open?vault=" + quote(vault.name, safe=""),
                     show_cmd=0)
    return True


def exact_path(value):
    """Normalize and validate an exact vault-relative path."""
    raw = str(value).replace("\\", "/")
    path = PurePosixPath(raw)
    if path.is_absolute() or PureWindowsPath(raw).drive or not raw or ".." in path.parts:
        raise ValueError(f"not a vault-relative exact path: {value}")
    return path.as_posix()


def parsed(stdout, *, as_json=False):
    """Parse structured JSON when offered; otherwise return bounded non-empty lines."""
    value = (stdout or "").strip()
    if not value:
        return []
    try:
        loaded = json.loads(value)
        if as_json or isinstance(loaded, (list, dict)):
            return loaded
    except json.JSONDecodeError:
        pass
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if (len(lines) == 1
            and re.fullmatch(r"no [a-z ]+ found\.", lines[0].lower())):
        return []
    return lines


def cli_error(stdout):
    """Recognize diagnostics Obsidian can print even on exit zero."""
    message = stdout.strip()
    lower = message.lower()
    if lower.startswith(_DISCONNECTED):
        return "unavailable", message
    if lower == "vault not found.":
        return "unavailable", message
    if lower.startswith("error: "):
        return "error", message
    return None


class ObsidianCLI:
    def __init__(self, vault, executable=None, timeout=5, limit=5,
                 runner=subprocess.run):
        self.vault = Path(vault).expanduser().resolve()
        self.vault_name = self.vault.name
        self.executable = default_executable() if executable is None else executable
        self.timeout = timeout
        self.limit = max(1, int(limit))
        self.runner = runner
        self._probe = None
        self._context_cache = {}
        self._name_index = None

    def _run(self, argv, *, preserve_lines=False):
        try:
            completed = self.runner(
                argv, cwd=str(self.vault), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout,
                shell=False)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            return {"ok": False, "status": "unavailable", "argv": argv,
                    "data": [], "error": f"{type(exc).__name__}: {exc}"}
        stdout = completed.stdout or ""
        stderr = (completed.stderr or "").strip()
        as_json = "format=json" in argv or "--json" in argv
        diagnostic = cli_error(stdout) or (cli_error(stderr) if stderr else None)
        if diagnostic:
            status, error = diagnostic
            return {"ok": False, "status": status, "argv": argv,
                    "data": [], "error": error}
        if completed.returncode != 0:
            return {"ok": False, "status": "error", "argv": argv,
                    "data": parsed(stdout, as_json=as_json), "error": stderr or
                    f"exit {completed.returncode}"}
        return {"ok": True, "status": "ok", "argv": argv,
                "data": stdout.splitlines() if preserve_lines else parsed(stdout, as_json=as_json),
                "error": None}

    def _desktop_probe(self):
        argv = [self.executable, f"vault={self.vault_name}", "vault", "info=path"]
        result = self._run(argv)
        if not (result["error"] or "").lower().startswith(_DISCONNECTED):
            return result
        try:
            if not _ensure_desktop(self.executable, self.vault):
                return result
        except (OSError, subprocess.SubprocessError) as exc:
            result["error"] = f"Obsidian startup check failed: {exc}"
            return result

        # The pipe opens before Obsidian registers the vault command.
        # Retry only this read. Never replay an operation that may have written.
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(0.5)
            result = self._run(argv)
            if result["ok"] and result["data"]:
                return result  # probe() must still verify the path
        detail = result["error"] or "no vault path"
        result.update(ok=False, status="unavailable",
                      error=f"Desktop still unavailable after retry: {detail}")
        return result

    def probe(self):
        """Ask the running application which vault it has open.

        The answer is state only a running Obsidian holds, so it separates
        "the app is closed" from "that subcommand failed" — the confusion this
        probe exists to prevent. It also proves the CLI is answering about the
        intended vault rather than another open one. Bare ``obsidian`` proves
        neither and costs a several-hundred-line help banner.
        """
        if self._probe is not None:
            return self._probe
        result = self._desktop_probe()
        if not result["ok"]:
            self._probe = result
            return result
        data = result["data"]
        opened = Path(data[0]) if isinstance(data, list) and len(data) == 1 else None
        result["vault_open"] = str(opened) if opened else None
        if opened is None or not opened.is_absolute():
            result.update(ok=False, status="unavailable",
                          error="Obsidian did not report an absolute vault path")
        elif opened.resolve() != self.vault:
            result.update(ok=False, status="wrong-vault",
                          error=f"CLI answers about {opened}, expected {self.vault}")
        self._probe = result
        return result

    def path_command(self, name, path, **options):
        """Read links or backlinks from the verified vault."""
        if name not in {"links", "backlinks"}:
            raise ValueError(f"not an Obsidian link command: {name}")
        rel = exact_path(path)
        probe = self.probe()
        if not probe["ok"]:
            return probe
        argv = [self.executable, f"vault={self.vault_name}", name, f"path={rel}"]
        for key, value in options.items():
            if value is None or value is False:
                continue
            argv.append(key if value is True else f"{key}={value}")
        return self._run(argv)

    def passage_links(self, path):
        """Batch native resolved links with positions and frontmatter keys.

        The links/backlinks CLI listings omit both. Only transfer metadata for
        the named file and its immediate neighbours. Treat paths as data.
        """
        probe = self.probe()
        if not probe["ok"]:
            raise ValueError(probe["error"])
        path = exact_path(path)
        encoded = base64.b64encode(path.encode()).decode()
        code = """(() => {
          const seed = new TextDecoder().decode(Uint8Array.from(atob('PATH64'),c=>c.charCodeAt(0)));
          const m=app.metadataCache, v=app.vault, graph=m.resolvedLinks;
          const files=new Set([seed,...Object.keys(graph[seed]||{})]);
          for(const [p,links] of Object.entries(graph)) if(links[seed])files.add(p);
          const result={};
          for(const p of files){
            if(!p.endsWith('.md'))continue;
            const f=v.getAbstractFileByPath(p), cache=f && m.getFileCache(f);
            if(!cache || f.path!==p){result[p]=null;continue}
            const links=[];
            for(const l of [...cache.links||[],...cache.embeds||[],...cache.frontmatterLinks||[]]){
              const target=m.getFirstLinkpathDest(l.link.split('#')[0],p)?.path;
              if(target===p || (target && !target.endsWith('.md')))continue;
              if(p!==seed && target!==seed && !l.key?.startsWith('criticisms'))continue;
              links.push({to:target||null,raw:l.original,key:l.key,line:l.position?.start.line});
            }
            result[p]={links,collection:cache.frontmatter?.collection};
          }
          return JSON.stringify(result);
        })()""".replace("PATH64", encoded).replace("\n", " ")
        result = self._run([self.executable, f"vault={self.vault_name}", "eval", f"code={code}"])
        if not result["ok"]:
            raise ValueError(result["error"])
        lines = result["data"]
        if not isinstance(lines, list) or len(lines) != 1 or not lines[0].startswith("=> "):
            raise ValueError("missing Obsidian link metadata")
        data = json.loads(lines[0][3:])
        if not isinstance(data, dict) or not data.get(path):
            raise ValueError("Obsidian could not verify this exact note")
        return data

    def sync_diff(self, path, version):
        path = exact_path(path)
        if version < 1:
            raise ValueError("Sync versions start at 1")
        if not self.probe()["ok"]:
            raise ValueError(self.probe()["error"])
        result = self._run([self.executable, f"vault={self.vault_name}", "diff",
                            f"path={path}", "filter=sync", f"from={version}"],
                           preserve_lines=True)
        lines = result["data"]
        if not result["ok"] or len(lines) < 2 or not lines[0].startswith(
                f"--- {path} (Sync #{version},") or lines[1] != f"+++ {path} (current)":
            raise ValueError(result["error"] or "unverified Sync diff, check the version and path")
        return "\n".join(lines)

    def search(self, query, limit, corpus=None):
        """Ask Obsidian for paths. One extra result distinguishes a full page from overflow."""
        probe = self.probe()
        if not probe["ok"]:
            raise ValueError(probe["error"])
        if corpus == "vault":
            query = rf"({query}) -path:/^memory\//"
        args = ["path=memory"] if corpus == "memory" else []
        result = self._run([self.executable, f"vault={self.vault_name}", "search",
                            f"query={query}", *args, f"limit={limit+1}", "format=json"],
                           preserve_lines=True)
        if not result["ok"]:
            raise ValueError(result["error"])
        raw = "\n".join(result["data"]).strip()
        paths = [] if raw == "No matches found." else json.loads(raw)
        if not isinstance(paths, list) or not all(
                isinstance(p, str) and p.lower().endswith(".md") and
                (corpus in (None, "all") or p.startswith("memory/") == (corpus == "memory"))
                for p in paths):
            raise ValueError("unexpected Obsidian search results or scope")
        return paths[:limit], len(paths) > limit

    def name_candidates(self, name):
        """Find every matching Markdown name or alias in Obsidian's listings."""
        wanted = str(name).strip().replace("\\", "/")
        literal_alias = wanted.casefold()
        if wanted.lower().endswith(".md"):
            wanted = wanted[:-3]
        if not wanted:
            raise ValueError("a name to resolve must be nonempty")
        key = wanted.casefold()
        probe = self.probe()
        if not probe["ok"]:
            return {"provider": "obsidian", "status": probe["status"],
                    "error": probe["error"], "candidates": []}
        base = [self.executable, f"vault={self.vault_name}"]
        # One listing serves every name in a run, as note context is cached.
        if self._name_index is None or not all(r["ok"] for r in self._name_index):
            self._name_index = (self._run([*base, "files", "ext=md"]),
                                self._run([*base, "aliases", "verbose"]))
        files, aliases = self._name_index
        failed = next((r for r in (files, aliases) if not r["ok"]), None)
        if failed:
            return {"provider": "obsidian", "status": failed["status"],
                    "error": failed["error"], "candidates": []}
        found = {}
        for path in files["data"]:
            stem_path = str(path)[:-3] if str(path).lower().endswith(".md") else str(path)
            if (stem_path.casefold() == key
                    or ("/" not in key
                        and PurePosixPath(stem_path).name.casefold() == key)):
                found.setdefault(str(path), []).append("name")
        for line in aliases["data"]:
            alias, _, path = str(line).partition("\t")
            if path.strip() and alias.strip().casefold() in {key, literal_alias}:
                found.setdefault(path.strip(), []).append("alias")
        candidates = [{"note": path, "matched_by": matched}
                      for path, matched in sorted(found.items())]
        status = ("unresolved" if not candidates
                  else "matched" if len(candidates) == 1 else "ambiguous")
        return {"provider": "obsidian", "status": status, "candidates": candidates}

    def note_context(self, path):
        """Links and backlinks for an exact note path."""
        rel = exact_path(path)
        if rel in self._context_cache:
            return self._context_cache[rel]
        probe = self.probe()
        if not probe["ok"]:
            return {"provider": "obsidian", "status": probe["status"],
                    "path": rel, "error": probe["error"], "probe": probe}
        calls = {
            "backlinks": self.path_command("backlinks", rel, format="json"),
            "links": self.path_command("links", rel),
        }
        failed = next((result for result in calls.values() if not result["ok"]), None)
        if failed:
            return {"provider": "obsidian", "status": failed["status"],
                    "path": rel, "error": failed["error"], "commands": calls}
        backlinks = calls["backlinks"]["data"]
        if isinstance(backlinks, list):
            backlinks = [item.get("file", item) if isinstance(item, dict) else item
                         for item in backlinks]
        links = calls["links"]["data"]
        result = {
            "provider": "obsidian", "status": "ok", "path": rel,
            "backlinks": list(backlinks)[:self.limit],
            "links": list(links)[:self.limit],
            "coverage": {
                "scope": "received-provider-response", "limit": self.limit,
                "received": {"links": len(links), "backlinks": len(backlinks)},
                "omitted": {"links": max(0, len(links) - self.limit),
                            "backlinks": max(0, len(backlinks) - self.limit)},
            },
        }
        self._context_cache[rel] = result
        return result
