#!/usr/bin/env python3
"""Measure whether retrieval recovers relations the vault author already recorded.

An authored `[[wikilink]]` supplies a declared relation against which the shared
rankers can be checked. This tool reports their recall for that link sample.

What this measures and does not:

- **Recall has an identity and corpus limit.** The comparison uses lowercase
  bare stems and vault-only candidate units. Equal basenames and cross-corpus
  links are not resolved, so counts describe that approximation rather than
  every native Obsidian relation.
- **Precision is not measurable this way.** An unlinked result may be a genuine
  relation not yet noticed, which is the tool's whole purpose. Unlinked hits
  are therefore reported, never counted as errors.
- **Links are biased toward relations already noticed.** High recall means the
  ranker agrees with what is already known; it says nothing about the
  unnoticed relations that matter most.

Examples:
    python evaluate_retrieval.py --vault "<vault>"
    python evaluate_retrieval.py --vault "<vault>" --k 25 --sample 120
"""

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from adapters import add_vault_argument  # noqa: E402
from note_chunks import MEMORY_FOLDER, _stem_key, extract_links, iter_notes, read_note  # noqa: E402
from neighbour import (Embedder, lexical_scores, load_index,  # noqa: E402
                       merge_rankers)
from problem_half import parse_note  # noqa: E402


def authored_relations(vault, exempt):
    """note stem -> stems it links to, for vault Problem Notes (including title-only)."""
    stems = {}
    for path in iter_notes(vault, exempt):
        rel = path.relative_to(vault).as_posix()
        if rel == MEMORY_FOLDER or rel.startswith(MEMORY_FOLDER + "/"):
            continue
        text = read_note(path)
        if text is None:
            continue
        parsed = parse_note(text)
        if not parsed["has_separator"]:
            continue
        problem = parsed["problem"] or ""
        query = " ".join((path.stem + " " + problem).split()) if problem else path.stem
        stems[path.stem.casefold()] = {
            "path": rel,
            "query": query,
            "links": {_stem_key(t.split("#")[0]) for t in extract_links(text)
                      if _stem_key(t.split("#")[0])},
        }
    known = set(stems)
    for stem, record in stems.items():
        record["links"] &= known
        record["links"].discard(stem)
    return {stem: rec for stem, rec in stems.items() if rec["links"]}


def evaluate(vault, k, sample, seed):
    loaded = load_index(vault, refresh_index=False)
    config = loaded["config"]
    meta, vectors = loaded["meta"], loaded["vectors"]
    records = authored_relations(vault, config["exempt"])
    keys = sorted(records)
    if sample and sample < len(keys):
        random.Random(seed).shuffle(keys)
        keys = keys[:sample]

    embedder = Embedder(config["model"], config["formation"]["max-tokens"])

    modes = ("embedding", "lexical", "both")
    found = {mode: 0 for mode in modes}
    unlinked = {mode: 0 for mode in modes}
    total_links = 0

    stem_of = [Path(unit["note"]).stem.casefold() for unit in meta]
    query_vectors = embedder([records[key]["query"] for key in keys]) if keys else []
    for position, (key, query_vector) in enumerate(zip(keys, query_vectors)):
        record = records[key]
        cosine = vectors @ query_vector
        eligible = [i for i, unit in enumerate(meta)
                    if unit["corpus"] == "vault" and stem_of[i] != key]
        lexical = lexical_scores(record["query"], meta, eligible, cosine)
        total_links += len(record["links"])
        for mode in modes:
            order, _ = merge_rankers(eligible, meta, cosine, lexical, k, mode)
            hits = {stem_of[i] for i in order}
            found[mode] += len(record["links"] & hits)
            unlinked[mode] += len(hits - record["links"])
        if (position + 1) % 25 == 0:
            print(f"  ...{position + 1}/{len(keys)}", file=sys.stderr)

    return {"notes": len(keys), "links": total_links, "k": k,
            "found": found, "unlinked": unlinked}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    add_vault_argument(parser)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--sample", type=int, default=100)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    report = evaluate(Path(args.vault).expanduser().resolve(),
                      args.k, args.sample, args.seed)
    print(f"\n{report['notes']} problem notes, {report['links']} authored links, "
          f"top-{report['k']}\n")
    print(f"{'ranker':<12}{'links recovered':>18}{'recall':>9}"
          f"{'unlinked shown':>16}")
    for mode in ("embedding", "lexical", "both"):
        hit = report["found"][mode]
        recall = hit / report["links"] if report["links"] else 0.0
        print(f"{mode:<12}{hit:>18}{recall:>9.1%}{report['unlinked'][mode]:>16}")
    print("\nUnlinked results are not errors: an unlinked neighbour may be a "
          "relation\nnot yet noticed, which is what this index exists to "
          "surface.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
