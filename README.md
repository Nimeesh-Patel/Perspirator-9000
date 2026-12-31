# Perspirator 9000

Perspirator follows the consequences of a supplied explanation through an
Obsidian vault and other sources. The vault owns the research instructions.
This repository supplies the tools and host adapters.

## One owner for each role

| Role | Canonical owner |
|---|---|
| Host discovery | installed adapter generated from `SKILL.md` |
| Run loading and scope selection | `<vault>/memory/perspirator/Bootstrap.md` |
| On-demand mechanism routes | `<vault>/memory/perspirator/Tool Routes.md` |
| Theory of LLMs and division of work | `<vault>/memory/perspirator/Perspirator.md` |
| Research arguments and retrieval decisions | `<vault>/memory/policies/Explanatory Argument Policy.md` and `Recall.md` |
| Pre-delivery draft criticism | `<vault>/memory/perspirator/Error Correction role.md` |
| Selective role execution and parallel delegation | `<vault>/memory/perspirator/Role Delegation.md` |
| Institutional correction from supplied knowledge | `<vault>/memory/perspirator/Optimism role.md` |
| Task-specific context and explanatory reconstruction | `<vault>/memory/perspirator/Context Recovery role.md` |
| Evolving working understanding of problems and their connections | `<vault>/memory/Thales/*.md`, maintained under `Note Placement.md` |
| Working problem records, handoffs and delivery | `<vault>/memory/policies/Error Correction.md` |
| Editable semantic and write policies | `<vault>/memory/policies/*.md` |
| Executable mechanisms and enforced invariants | this repository |
| Evidence retention | `<vault>/memory/policies/Note Deletion.md` |

Each installed adapter points to this shared checkout and the configured
vault. Run `doctor.py` from the checkout to validate both pointers and the
toolkit. These checks cover installation and declared contracts. Retained
execution evidence supports claims about past work.

## Runtime and tools

Start with the configured vault's `Bootstrap.md`. It loads the active runtime
and selects material for the current task. Look up a mechanism in
`Tool Routes.md` when needed. Each command's `--help`, code and tests own its
detailed interface.
`Role Delegation.md` owns selecting and running roles in separate contexts.
`Vault Evolution.md` owns the open-system boundary between the vault and
bounded native providers.

Use Obsidian for Thales search, file lists and links. The installation
check reports unreadable notes.
The installed skill runs `role_harness.py refresh --vault "/path/to/vault"`
with `--part research` and `--part runtime` in separate calls so a host's
output preview can show both. Together they return the same six documents
as plain `refresh`. Read the originals if a result is clipped.
Use `--only` with explicit paths for additional instructions. With either
plain or `--only` reads, `path=sha256` suppresses text still held at that revision.
The caller holds the text. No session state is stored. Separate workers
read the same `packet.json` that `check` verifies. Rebuild earlier handoffs
for this single-file format.
`context_query.py nominate` checks names, aliases and source revisions.
Read known paths directly in Obsidian. For discovery try

```bash
python context_query.py nominate --vault "/path/to/vault" --brief --max-bytes 4096 --name "Example"
```

Combine `--search "distinctive phrase"` (Obsidian) with `--text "broader question"`
(ranked index). Each can repeat and has its own `--k` per query. Native search
alone skips the model. `has_more` signals a partial native result. The brief view
groups paths by question and keeps name ambiguity, scope and errors. Open
the originals before using them. Omit `--brief` for full manifests with
hashes, previews or graph context. `--path` checks an exact Markdown path.
For excerpts use `--passages` instead of `--brief`. It groups matched
blocks by question and shows openings for native and named matches.
Problem Notes show only the problem side. Excerpts marked `…` are cut.
All views check revisions and refuse oversized manifests.

For a temporary draft, pipe UTF-8 text to
`python role_harness.py review --vault "/path/to/vault" --source "Example.md"`.
Repeat `--source` for exact vault notes. The host receives the passage,
current review instructions and originals within `--max-bytes` (default
16384). The command writes no files and makes no judgement. Separate
workers still use `packet` and `check`.

On Windows, if the installed CLI cannot reach Obsidian, Perspirator checks
for an existing process and opens the app once if closed. It retries only
the vault path check during startup. A mismatched vault blocks the operation.

Two on-demand reads share that entry point. Neither needs the embedding model.

```bash
python context_query.py chats --text "distinctive phrase"
python context_query.py chats --at "<locator from a result>"
python context_query.py revisit --vault "/path/to/vault" --path "Draft.md"
python context_query.py revisit --vault "/path/to/vault" --path "Question.md" --from-sync 3
```

`chats` scans local Claude Code project logs, Codex rollout logs and Gemini
Antigravity brain transcripts. Compressed Codex logs use the same optional
`zstandard` package as Anki backups. Search covers literal phrases in visible
user turns by default. Use `--thread <ID>` alone to list a known thread.
Add `--include-replies` for both speakers or `--since YYYY-MM-DD` for local dates.
Gemini uses the full transcript when available. A locator checks the logical
source, line and message text, including for older compact references.
Compact reads report partial coverage. To continue a long turn, repeat
`--at` with `--offset` set to its `next_offset`. Only the first page includes neighbours.
Surrounding messages follow log order and can include quotations or branches.
Chat results exclude tool records, even when all visible turns were recovered.
Read coverage and truncation before using a passage. Results may be private.
There is no persistent index, network service or export of transcripts.

`revisit` uses the running Obsidian desktop app to locate link passages and
explicit objections. It also follows criticisms on linked questions and
children that name an Output in `up`. When `passage_truncated` is true, reopen
the source at the given line for the rest of the excerpt.
For a comparison, choose the numbered
version from Obsidian's current Sync history for that path. Version numbers
can move. Check the date in the returned header. Use `--offset` to continue
a page. The results describe references and text changes. The vault's
`Recall` policy governs interpretation.

Local agents use the shared tools directly. Reinstall an adapter when its
template changes or either directory moves.

## Install and verify

Python 3 is required. From this repository:

```bash
python install.py --target All --vault "/path/to/vault"
python doctor.py --target All --vault "/path/to/vault"
```

Targets are `ClaudeCode` (default), `Codex`, `All`, and `Custom`. `Custom`
requires `--destination`; directory overrides are available through
`--claude-dir`, `--codex-dir`, and `--destination`.

Installation writes a small entry point for each target. When upgrading a
copy-based installation, it retires only files whose hashes still match the
old installer manifest. Switch any external consumers of those copies to the
checkout before upgrading. The adapter declaration in `adapters.py` owns
host names, aliases, directories, invocation text, and validation options.
The same module owns the required toolkit inventory, including
contract declarations and canonical fixtures.

For live vault operations, enable **Command line interface** in Obsidian's
General settings and make the official Obsidian plugin available in the host.
`/perspirate` loads the relevant Obsidian instructions when a task needs
them. See [Obsidian's connector setup](https://obsidian.md/help/connectors).

Native providers also need their own application setup. Calibre requires a
literal-loopback Content Server with local write disabled; the adapter never
opens `metadata.db` or mutates the library. Anki and Obsidian availability must
likewise be established through their own providers.

For supported operations, dependencies and observation limits, start with the
relevant command's `--help`. Calibre/document reading and native annotation
ownership are explained in the vault's `Reading Integration` note. The code,
emitted scope and tests own exact coverage and locator contracts.

## Dependencies and tests

The standard library is sufficient for structural, EPUB-provider, source, and
transaction tools. Native PDF annotation recovery additionally uses the
explicit dependency in `requirements-pdf.txt`; without it only that capability
reports `unavailable`. Neighbour retrieval uses `numpy`, `torch`, and
`transformers`. Obsidian CLI is an optional provider, not an installation
prerequisite.

`anki_query.py compare` reads two explicitly selected dated collection
backups (or closed SQLite copies), compares note/card/review records by ID,
and reports bounded records with complete totals and omissions. It makes no
live collection or scheduling changes. Compressed AnkiDroid backups need
`python -m pip install -r requirements-anki.txt`; other Anki queries do not
import that optional dependency. `compare --help` lists input, database, row
and output limits. Caller-supplied dates and a shared collection identity are
not independently established by a file name or an ID overlap.

Install the bounded PDF annotation dependency with:

```bash
python -m pip install --user --requirement requirements-pdf.txt
```

Run the complete repository suite with:

```bash
python -m unittest discover -p "test_*.py"
```

The documented discovery command also runs the chunking and neighbour contract
checks; they must not survive solely behind standalone __main__ entry points.
The tests use synthetic fixtures; neighbour tests use a stub embedder and do
not download a model. Run `doctor.py` to check the target entry points against
the shared checkout.

## Repository entry points

- [SKILL.md](SKILL.md) — minimal host-neutral locator template;
- [install.py](install.py) and [adapters.py](adapters.py) — generated host packaging;
- [doctor.py](doctor.py) — runtime, contract, and entry-point validation;
- [role_harness.py](role_harness.py) — small role discovery surface, bounded exact
  handoff snapshots and response identity/freshness checks;
- [context_query.py](context_query.py) — task-derived, identity-labelled vault
  nominations using the shared batch rankers and original source readback;
- [contracts.py](contracts.py) — shared provider contracts, local source identity and revision checks
- each tool's `--help` plus its tests — canonical executable interface.

For current behaviour, begin with the configured vault's `Bootstrap.md`, not
with repository prose.
