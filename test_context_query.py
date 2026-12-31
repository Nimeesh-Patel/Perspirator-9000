"""Bounded vault nomination without model downloads or a second context store."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import context_query as cq
from obsidian_cli import ObsidianCLI
import neighbour as nb


class ContextQueryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.write("One.md", "---\ntitle: Shared title\ntype: note\nstatus: conjectural\n---\nWhy one?\n***\nAn answer.\n")
        self.write("nested/Two.md", "---\ntitle: Shared title\n---\nWhy two?\n***\nA different answer.\n")

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def nominate(self, **kwargs):
        return cq.nominate(self.vault, max_bytes=1000000, **kwargs)

    @patch.object(ObsidianCLI, "probe", return_value={"ok": True})
    @patch.object(ObsidianCLI, "_run")
    @patch.object(nb, "match_batch")
    def test_native_and_ranked_have_independent_limits(self, batch, run, probe):
        run.return_value = dict(ok=True, data=['["nested/Two.md","One.md"]'])
        digest = hashlib.sha256((self.vault / "One.md").read_bytes()).hexdigest()
        batch.return_value = dict(header=dict(freshness={}, source_sha256={"One.md": digest}),
                                  queries=[dict(results=[{"note": "One.md"}],
                                                graph={"status": "disabled"})], refresh=None)
        result = self.nominate(searches=["answer"], texts=["broad question"], brief=True, k=1)
        self.assertIn("limit=2", run.call_args.args[0])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["obsidian"], [dict(query="answer", paths=["nested/Two.md"], has_more=True)])
        self.assertEqual(result["records"][0]["paths"], ["One.md"])

    @patch.object(ObsidianCLI, "probe", return_value={"ok": True})
    @patch.object(ObsidianCLI, "_run")
    @patch.object(nb, "match_batch")
    def test_native_distinguishes_empty_failed_and_out_of_scope(self, batch, run, probe):
        run.side_effect = [dict(ok=True, data=[s]) for s in ("No matches found.", "", '["One.md"]')]
        result = self.nominate(searches=["none", "broken", "outside"], corpus="memory", brief=True)
        batch.assert_not_called()
        self.assertIn("path=memory", run.call_args.args[0])
        empty, broken, outside = result["obsidian"]
        self.assertEqual(empty, dict(query="none", paths=[], has_more=False))
        for entry in (broken, outside):
            self.assertEqual(entry["status"], "unavailable")
            self.assertEqual(entry["paths"], [])
        self.assertEqual(result["status"], "partial")

    def test_standalone_link_stays_with_its_paragraph(self):
        text = "Question\n***\nOlder\n\nFirst line\nSecond line\n\n[[A]]\n[[B]]"
        self.assertEqual(cq.link_passage(text, 8, "[[B]]"), ("First line\nSecond line\n[[B]]", False))
        for boundary in ("***", "## New topic", "---"):
            self.assertEqual(cq.link_passage(f"Other\n{boundary}\n\n[[A]]", 3, "[[A]]"), ("[[A]]", False))
        self.assertEqual(cq.link_passage("a"*361 + "\n[[A]]", 1, "[[A]]"), ("a"*360 + "\n[[A]]", True))

    def test_wrapped_passage_keeps_the_argument_on_its_own_side(self):
        body = "An attempt to solve\n[[A]] failed because\n[[B]] assumed the answer."
        text = "Question\n***\n" + body + "\n\nAnother claim."
        self.assertEqual(cq.link_passage(text, 3, "[[A]]"), (body, False))
        self.assertEqual(cq.link_passage("- x\n- [[A]]\n- y", 1, "[[A]]"), ("- [[A]]", False))
        self.assertEqual(cq.link_passage("- x\n\n[[A]]", 2, "[[A]]"), ("- x\n[[A]]", False))
        text = "[[A]] " + "x"*500 + "\nOriginal [[A]]\ncontinues."
        excerpt, clipped = cq.link_passage(text, 1, "[[A]]")
        self.assertTrue(clipped)
        self.assertTrue(excerpt.endswith("Original [[A]]\ncontinues."))
        line = "[[A]] " + "x"*400
        excerpt, clipped = cq.link_passage("a"*500 + "\n" + line + "\nmore", 1, "[[A]]")
        self.assertTrue(clipped)
        self.assertIn(line, excerpt)

    def test_inline_passage_borrows_unused_space_without_losing_the_link(self):
        for before, after in ((0, 460), (400, 60), (50, 150), (500, 500), (461, 0), (0, 461)):
            line = "a"*before + "[[A]]" + "b"*after
            excerpt, clipped = cq.link_passage(line, 0, "[[A]]")
            self.assertIn("[[A]]", excerpt)
            self.assertIn(excerpt, line)
            self.assertEqual(len(excerpt), min(len(line), 465))
            self.assertEqual(clipped, before + after > 460)

    def test_windows_link_and_history_paths_use_same_identity(self):
        cli = ObsidianCLI(self.vault)
        with patch.object(cli, "probe", return_value={"ok": True}), patch.object(cli, "_run") as run:
            run.return_value = dict(ok=True, data=['=> {"folder/A.md":{"links":[]}}'])
            self.assertIn("folder/A.md", cli.passage_links(r"folder\A.md"))
            headers = ["--- folder/A.md (Sync #2, yesterday)", "+++ folder/A.md (current)"]
            run.return_value = dict(ok=True, data=headers, error=None)
            self.assertEqual(cli.sync_diff(r"folder\A.md", 2), "\n".join(headers))
            self.assertIn("path=folder/A.md", run.call_args.args[0])
            with self.assertRaises(ValueError):
                cli.sync_diff("folder/B.md", 2)

    @patch("obsidian_cli.ObsidianCLI")
    def test_revisit_distinguishes_passage_parent_and_objection(self, cli):
        self.write("Essay.md", "---\ncollection: Output\n---\nClaim here.\n\n[[One]]")
        self.write("Question.md", "---\nup: '[[Essay]]'\ncriticisms: ['[[Gap]]']\n---\nQ\n***\nA")
        graph = {"Essay.md": dict(collection=["Output"], links=[
                    dict(to="One.md", raw="[[One]]", line=5)]),
                 "Question.md": dict(links=[dict(to="Essay.md", key="up", raw="[[Essay]]"),
                                            dict(to="Gap.md", key="criticisms.0", raw="[[Gap]]")])}
        cli.return_value.passage_links.return_value = graph
        cli.return_value.sync_diff.return_value = "older version"
        first = cq.revisit(self.vault, "Essay.md", from_sync=3, limit=1)
        self.assertEqual(first["records"][0]["via"], "problem names output in up")
        self.assertTrue(first["records"][0]["objection"])
        self.assertEqual(first["sync_diff"], "older version")
        rest = cq.revisit(self.vault, "Essay.md", offset=first["scope"]["next_offset"])
        self.assertEqual(rest["records"][0]["passage"], "Claim here.\n[[One]]")
        self.assertNotIn("passage_truncated", rest["records"][0])
        self.assertEqual(rest["records"][1]["field"], "up")
        self.assertEqual(rest["status"], "complete")
        self.write("Essay.md", "---\ncollection: Output\n---\n" + "x"*500 + "\n\n[[One]]")
        clipped = cq.revisit(self.vault, "Essay.md", offset=1)
        self.assertTrue(clipped["records"][0]["passage_truncated"])
        self.write("Essay.md", "changed")
        cli.return_value.sync_diff.side_effect = ValueError("unavailable version")
        result = cq.revisit(self.vault, "Essay.md", from_sync=9)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["scope"]["errors"], 2)
        self.assertTrue(all("passage" not in row for row in result["records"]))

    @patch("obsidian_cli.ObsidianCLI")
    def test_revisit_does_not_spread_to_incidental_backlinks(self, cli):
        cli.return_value.passage_links.return_value = {
            "One.md": dict(links=[dict(to=None, raw="[[missing]]")]),
            "Other.md": dict(links=[dict(to="unrelated.md", raw="[[unrelated]]", key="criticisms")])}
        result = cq.revisit(self.vault, "One.md")
        self.assertEqual(result["records"], [])
        self.assertIn("unresolved", result["errors"][0])
        with self.assertRaises(ValueError):
            cq.revisit(self.vault, "../One.md")

    def test_named_paths_open_only_the_supplied_originals_without_the_model(self):
        with patch.object(nb, "match_batch", side_effect=AssertionError("ranker loaded")), \
                patch.object(cq, "note_observation", wraps=cq.note_observation) as observe:
            result = self.nominate(paths=["nested/Two.md", "missing.md"])
        named = result["channels"]["named"]
        self.assertEqual([entry["status"] for entry in named], ["matched", "unavailable"])
        self.assertEqual([item["note"] for item in result["records"]], ["nested/Two.md"])
        self.assertEqual([call.args[1] for call in observe.call_args_list],
                         ["nested/Two.md", "missing.md"])
        self.assertIsNone(result["freshness"]["index"])

    def ambiguous_name(self, name):
        return {"provider": "obsidian", "status": "ambiguous",
                "candidates": [{"note": "One.md", "matched_by": ["name"]},
                               {"note": "nested/Two.md", "matched_by": ["alias"]}]}

    def test_brief_cli_preserves_ambiguity_within_its_own_byte_limit(self):
        args = ["nominate", "--vault", str(self.vault), "--name", "One",
                "--brief", "--max-bytes", "960"]
        with patch.object(ObsidianCLI, "name_candidates", side_effect=self.ambiguous_name), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cq.main(args), 0)
        raw = output.getvalue()
        self.assertLessEqual(len(raw.encode()), 960)
        entry, = json.loads(raw)["named"]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(entry["candidates"], self.ambiguous_name("One")["candidates"])
        self.assertNotIn("Why one?", raw)
        with self.assertRaisesRegex(ValueError, "no content was truncated"):
            cq.nominate(self.vault, paths=["One.md"], brief=True, max_bytes=10)
        with self.assertRaisesRegex(ValueError, "graph"):
            self.nominate(brief=True, paths=["One.md"], graph="obsidian")

    def test_a_bare_name_nominates_every_note_it_can_mean(self):
        import obsidian_cli
        with patch.object(obsidian_cli.ObsidianCLI, "name_candidates",
                          side_effect=self.ambiguous_name), \
                patch.object(nb, "match_batch", side_effect=AssertionError("ranker loaded")):
            result = self.nominate(names=["One.md"])
        entry = result["channels"]["named"][0]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(sorted(item["note"] for item in result["records"]),
                         ["One.md", "nested/Two.md"])
        self.assertEqual(result["channels"]["ranked"], [])

    def test_the_question_orders_an_ambiguous_name(self):
        import obsidian_cli
        seen = {}

        def batch(vault, queries, **kwargs):
            seen["candidates"] = [query["candidates"] for query in queries]
            revisions = {path: hashlib.sha256((self.vault / path).read_bytes()).hexdigest()
                         for path in ("One.md", "nested/Two.md")}
            return {"header": {"freshness": {}, "source_sha256": revisions}, "refresh": None, "queries": [{
                "results": [], "graph": {"provider": "none", "status": "disabled", "notes": []},
                "candidate_ranking": [
                    {"note": "nested/Two.md", "score": 0.8, "rank": 1},
                    {"note": "One.md", "score": 0.2, "rank": 2}]}]}

        with patch.object(obsidian_cli.ObsidianCLI, "name_candidates",
                          side_effect=self.ambiguous_name), \
                patch.object(nb, "match_batch", side_effect=batch):
            result = self.nominate(names=["One"], texts=["a different answer"])
        self.assertEqual(seen["candidates"], [["One.md", "nested/Two.md"]])
        ranking = result["channels"]["ranked"][0]["candidate_ranking"]
        self.assertEqual([item["note"] for item in ranking], ["nested/Two.md", "One.md"])

    def test_an_unavailable_app_keeps_exact_paths_and_reports_the_name(self):
        import obsidian_cli
        down = {"provider": "obsidian", "status": "unavailable",
                "error": "app closed", "candidates": []}
        with patch.object(obsidian_cli.ObsidianCLI, "name_candidates", return_value=down):
            result = self.nominate(names=["One"], paths=["nested/Two.md"])
        self.assertEqual([entry["status"] for entry in result["channels"]["named"]],
                         ["matched", "unavailable"])
        self.assertEqual(result["status"], "partial")

    def test_an_obsidian_match_with_no_readable_source_stays_partial(self):
        import obsidian_cli
        stale = {"status": "matched", "candidates": [{"note": "Gone.md", "matched_by": ["name"]}]}
        with patch.object(obsidian_cli.ObsidianCLI, "name_candidates", return_value=stale):
            result = self.nominate(names=["Gone"])
        entry = result["channels"]["named"][0]
        self.assertEqual((entry["status"], entry["provider_status"], entry["candidates"]),
                         ("partial", "matched", []))

    def test_explicit_paths_can_name_ambient_exempt_artifacts(self):
        self.write(".perspirator/Explicit.md", "Preserved exact artifact.\n")
        result = self.nominate(paths=[".perspirator/Explicit.md"])
        source = result["records"][0]
        self.assertEqual(source["note"], ".perspirator/Explicit.md")
        self.assertEqual(source["reasons"][0]["channel"], "path")

    def test_raw_source_hash_and_normalized_problem_preview_are_distinct(self):
        path = self.write("Raw.md", "\ufeff---\r\ntitle: Raw source\r\n---\r\nWhy £?\r\n***\r\nOriginal conjecture.\r\n")
        result = self.nominate(paths=["Raw.md"])
        source = result["records"][0]
        self.assertEqual(source["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(source["bytes"], len(path.read_bytes()))
        self.assertEqual(source["preview"]["text"], "Why £?")
        self.assertTrue(source["preview"]["conjecture_omitted"])
        self.assertEqual(source["declared"]["title"], "Raw source")
        self.assertIn("file=Raw.md", source["locator"])
        self.write("Long.md", "x" * 221)
        source = self.nominate(paths=["Long.md"])["records"][0]
        self.assertEqual(source["preview"]["characters"], 220)
        self.assertTrue(source["preview"]["truncated"])
        self.assertFalse(source["preview"]["conjecture_omitted"])

    def test_unreadable_utf8_is_partial_and_cannot_become_absence(self):
        (self.vault / "Invalid.md").write_bytes(b"bad \xff bytes")
        result = self.nominate(paths=["Invalid.md", "One.md"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["channels"]["named"][0]["status"], "unavailable")
        self.assertIn("not valid UTF-8", result["errors"][0]["error"])
        self.assertEqual([item["note"] for item in result["records"]], ["One.md"])

    def test_parent_traversal_absolute_paths_and_linked_inputs_are_refused(self):
        for value in ("../outside.md", "nested/../../outside.md", str(self.root / "outside.md"), "C:/outside.md"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.nominate(paths=[value])
        outside = self.root / "outside.md"
        outside.write_text("Outside original", encoding="utf-8")
        linked = self.vault / "Linked.md"
        try:
            linked.symlink_to(outside)
        except OSError:
            return  # Windows may not expose link creation to this test process.
        result = self.nominate(paths=["Linked.md"])
        self.assertEqual(result["status"], "partial")
        self.assertIn("reparse boundary", result["errors"][0]["error"])
        self.assertEqual(result["records"], [])

    def test_changed_original_invalidates_candidate_observation(self):
        original = cq.freshness

        def changed(artifacts):
            self.write("One.md", "A replacement after nomination.\n")
            return original(artifacts)

        with patch.object(cq, "freshness", side_effect=changed), \
                patch.object(ObsidianCLI, "search", return_value=(["One.md"], False)):
            result = self.nominate(paths=["One.md"], searches=["one"])
        self.assertEqual(cq.reading_list(result)["obsidian"][0]["paths"], [])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["records"][0]["observation_status"], "changed")

    def test_case_variant_later_snapshot_cannot_certify_retained_earlier_record(self):
        old_hash = hashlib.sha256((self.vault / "One.md").read_bytes()).hexdigest()
        original = cq.note_observation

        def case_variants(vault, value, **options):
            if value == "One.md":
                self.write("One.md", "A newer revision between spellings.\n")
            return original(vault, "One.md", **options)

        with patch.object(cq, "note_observation", side_effect=case_variants):
            result = self.nominate(paths=["one.md", "One.md"])
        self.assertEqual(len(result["records"]), 1)
        self.assertEqual(result["records"][0]["sha256"], old_hash)
        self.assertEqual(result["records"][0]["observation_status"], "changed")
        self.assertEqual(result["status"], "partial")

    def test_declared_provenance_and_history_metadata_are_preserved_without_interpretation(self):
        self.write("Historical.md", "---\ntitle: Historical\nfrom: agent\nprovenance: chat-record\nadoption: unadopted\ndate: 2026-08-01\naliases: [Former title]\n---\nAn old interpretation.\n")
        result = self.nominate(paths=["Historical.md"])
        source = result["records"][0]
        self.assertEqual(source["declared"], {
            "title": "Historical", "from": "agent", "provenance": "chat-record",
            "adoption": "unadopted", "date": "2026-08-01", "aliases": "[Former title]"})
        self.assertTrue(any("authorship and adoption are not interpreted" in item
                            for item in result["scope"]["unobserved"]))

    @patch.object(ObsidianCLI, "search", return_value=(["One.md"], False))
    def test_expected_ranked_failure_preserves_other_sources_and_each_failed_facet(self, search):
        for failure in (SystemExit("STOP: no retrieval index"), ImportError("no optional model"),
                        OSError("index unreadable"), ValueError("invalid retrieval configuration")):
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(nb, "match_batch", side_effect=failure):
                result = self.nominate(paths=["One.md"], searches=["one"], texts=["first", "second"])
            self.assertEqual(result["channels"]["obsidian"][0]["paths"], ["One.md"])
            self.assertEqual(result["status"], "partial")
            self.assertEqual([item["note"] for item in result["records"]], ["One.md"])
            self.assertEqual(result["channels"]["named"][0]["status"], "matched")
            facets = result["channels"]["ranked"]
            self.assertEqual([item["text"] for item in facets], ["first", "second"])
            self.assertTrue(all(item["status"] == "unavailable" for item in facets))
            self.assertTrue(all(item["error"] == str(failure) for item in facets))
            self.assertTrue(all("results" not in item for item in facets))
            brief = cq.reading_list(result)
            self.assertEqual(brief["status"], "partial")
            self.assertEqual([q["status"] for q in brief["records"]], ["unavailable"] * 2)
            self.assertEqual(brief["errors"], result["errors"])
        with patch.object(nb, "match_batch", side_effect=RuntimeError("implementation defect")):
            with self.assertRaisesRegex(RuntimeError, "implementation defect"):
                self.nominate(paths=["One.md"], texts=["first"])

    def test_rejected_original_cannot_survive_in_ranked_preview_or_graph(self):
        hit = {"note": "Linked.md", "snippet": "out-of-scope-body", "rank": 1}
        result = {"results": [hit], "graph": {
            "provider": "filesystem", "status": "ok",
            "notes": [{"path": "Linked.md", "properties": {"data": "out-of-scope-body"}}]}}
        batch = {"header": {"freshness": {}}, "queries": [result], "refresh": None}
        original = cq.note_observation

        def reject_link(vault, value, **options):
            if value == "Linked.md":
                raise ValueError("reparse boundary: Linked.md")
            return original(vault, value, **options)

        with patch.object(nb, "match_batch", return_value=batch), \
                patch.object(cq, "note_observation", side_effect=reject_link):
            manifest = self.nominate(texts=["question"], paths=["One.md"])
        self.assertEqual(manifest["status"], "partial")
        self.assertEqual(manifest["channels"]["ranked"][0]["results"], [])
        self.assertEqual(manifest["channels"]["ranked"][0]["graph"]["notes"], [])
        self.assertNotIn(b"out-of-scope-body", cq.canonical(manifest))

    def test_each_text_facet_keeps_evidence_graph_and_extension_fields(self):
        hit = {"note": "One.md", "rank": 1, "matched_by": ["lexical"],
               "score": 0.4, "extension": {"keep": "rank evidence"}}
        result = {"query_note": None, "results": [hit],
                  "graph": {"provider": "filesystem", "status": "fallback",
                            "notes": [], "unobserved": ["native graph"]},
                  "distribution": {"eligible": 3}, "extension": {"keep": "query"}}
        digest = hashlib.sha256((self.vault / "One.md").read_bytes()).hexdigest()
        batch = {"header": {"freshness": {"refreshed": False}, "source_sha256": {"One.md": digest}},
                 "queries": [result, result], "refresh": None}
        with patch.object(nb, "match_batch", return_value=batch) as shared:
            manifest = self.nominate(texts=["first criterion", "second cause"], paths=["One.md"],
                                     refresh_index=False, graph="none")
        shared.assert_called_once()
        self.assertEqual([query["text"] for query in shared.call_args.args[1]],
                         ["first criterion", "second cause"])
        self.assertEqual([query["text"] for query in manifest["channels"]["ranked"]],
                         ["first criterion", "second cause"])
        self.assertEqual(manifest["channels"]["ranked"][0]["distribution"], {"eligible": 3})
        self.assertEqual(manifest["channels"]["ranked"][0]["extension"], {"keep": "query"})
        self.assertEqual(len(manifest["records"]), 1)
        self.assertEqual(len(manifest["records"][0]["reasons"]), 3)
        self.assertEqual(cq.reading_list(manifest)["records"], [
            {"question": "first criterion", "paths": ["One.md"]},
            {"question": "second cause", "paths": ["One.md"]}])
        self.assertEqual(manifest["records"][0]["reasons"][1], {"channel": "ranked", "query_index": 1})
        self.assertEqual(manifest["channels"]["ranked"][0]["results"][0]["extension"], hit["extension"])
        self.assertFalse(shared.call_args.kwargs["refresh_index"])

    def test_stale_or_unbound_ranking_cannot_certify_a_current_note(self):
        hit = {"note": "One.md", "score": 0.9, "snippet": "superseded premise"}
        result = {"results": [hit], "candidate_ranking": [hit],
                  "graph": {"provider": "none", "status": "disabled", "notes": []}}
        for digest, status in ((None, "unverified-index"), ("old-revision", "stale-index")):
            with patch.object(nb, "match_batch", return_value={
                "header": {"freshness": {}, "source_sha256": {"One.md": digest}},
                "queries": [result], "refresh": None,
            }):
                manifest = self.nominate(texts=["premise"])
            self.assertEqual((manifest["status"], manifest["records"][0]["observation_status"]),
                             ("partial", "current"))
            self.assertEqual(manifest["channels"]["ranked"][0]["candidate_ranking"],
                             [{"note": "One.md", "status": status}])
            self.assertNotIn(b"superseded premise", cq.canonical(manifest))
            facet, = cq.reading_list(manifest)["records"]
            self.assertEqual(facet["paths"], [])
            self.assertEqual(facet["named_order"], [{"note": "One.md", "status": status}])
            passages = cq.reading_list(manifest, passages=True)
            self.assertEqual(passages["openings"], {})
            self.assertNotIn(b"superseded premise", cq.canonical(passages))

    @patch.object(nb, "match_batch")
    def test_passages_follow_the_premise_and_keep_problem_answers_hidden(self, batch):
        essay = self.write("Essay.md", "An opening.\n\nA later argument.")
        revisions = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in [essay, self.vault / "One.md"]}
        hits = [{"note": "Essay.md", "unit": "block", "snippet": "A later argument."},
                {"note": "One.md", "unit": "conjecture", "snippet": "An answer."}]
        batch.return_value = dict(header=dict(freshness={}, source_sha256=revisions),
                                  queries=[dict(results=[h], graph={"status": "disabled"})
                                           for h in hits], refresh=None)
        result = self.nominate(texts=["a premise", "its consequence"], passages=True,
                               paths=["Essay.md"])
        self.assertEqual(result["records"][0]["matches"], {"Essay.md": "A later argument."})
        self.assertEqual(result["records"][1]["matches"], {})
        self.assertTrue(result["openings"]["Essay.md"].startswith("An opening."))
        self.assertEqual(result["openings"]["One.md"].strip(), "Why one?")
        self.assertNotIn(b"An answer.", cq.canonical(result))

    def test_byte_limit_refuses_complete_output_and_cli_is_create_only(self):
        with self.assertRaisesRegex(ValueError, "no content was truncated"):
            cq.nominate(self.vault, paths=["One.md"], max_bytes=10)
        output = self.root / "manifest.json"
        arguments = ["nominate", "--vault", str(self.vault), "--path", "One.md",
                     "--max-bytes", "1000000", "--out", str(output)]
        self.assertEqual(cq.main(arguments), 0)
        raw = output.read_bytes()
        self.assertLessEqual(len(raw), 1000000)
        self.assertEqual(json.loads(raw)["records"][0]["note"], "One.md")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cq.main(arguments), 1)
        self.assertEqual(output.read_bytes(), raw)
        missing = self.root / "too-small.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cq.main(arguments[:-3] + ["10", "--out", str(missing)]), 1)
        self.assertFalse(missing.exists())

    def test_shared_batch_defers_link_scan_and_reuses_resources(self):
        # The batch API is tested with opaque vectors; no optional numerical or
        # transformer dependency is needed to verify orchestration identity.
        config = {"model": "stub", "formation": {"max-tokens": 256},
                  "graph": {"provider": "obsidian", "timeout": 1, "limit": 3},
                  "exempt": ["omitted"]}
        index_path = self.vault / ".perspirator/neighbours.npz"
        refresh_report = {"chunks": 0, "units": 0, "embedded": 0, "reused": 0,
                          "notes_changed": 0, "notes_removed": 0, "seconds": 0.0,
                          "path": index_path}
        loaded = {"vault": self.vault, "config": config, "stale": refresh_report,
                  "header": {"model": "stub", "dim": 2, "units": 0,
                             "built": "2026-11-05 00:00", "shape": "{}"},
                  "meta": [], "vectors": object()}
        embedding = unittest.mock.Mock(return_value=["vector1", "vector2"])
        with patch.object(nb, "load_index", return_value=loaded) as load, \
                patch.object(nb, "Embedder", return_value=embedding) as embedder, \
                patch.object(nb, "vault_links", return_value=({}, set(), [])) as links, \
                patch.object(nb, "ObsidianCLI") as cli, \
                patch.object(nb, "match_query", return_value={"results": []}) as match:
            result = nb.match_batch(str(self.vault), [{"text": "first"}, {"text": "second"}])
            links.assert_not_called()
            first_refs, second_refs = [call.args[-1] for call in match.call_args_list]
            self.assertIs(first_refs(), second_refs())
            links.assert_called_once_with(self.vault, excludes=["omitted"])
            cli.assert_called_once()
        load.assert_called_once()
        embedder.assert_called_once_with("stub", 256)
        embedding.assert_called_once_with(["first", "second"])
        self.assertIs(match.call_args_list[0].kwargs["cli"], match.call_args_list[1].kwargs["cli"])
        self.assertEqual(len(result["queries"]), 2)
        self.assertEqual(json.loads(cq.canonical(result))["refresh"]["path"], str(index_path))
        self.assertIs(loaded["stale"]["path"], index_path)


if __name__ == "__main__":
    unittest.main()
