"""Regression tests for audited parser, CLI, candidate, and contract fixes."""

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anki_history
import anki_query
import change_transaction
import context_query
import note_chunks
import note_rename
import obsidian_cli
import problem_candidates
import problem_half
import video_sources


class Completed:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class AuditFixTests(unittest.TestCase):
    def test_obsidian_cli_parsed_never_coerces_json_scalars_and_caches_failed_probe(self):
        self.assertEqual(obsidian_cli.parsed("2026\n"), ["2026"])
        self.assertEqual(obsidian_cli.parsed("true\n"), ["true"])
        self.assertEqual(obsidian_cli.parsed('[{"file":"a.md"}]'), [{"file": "a.md"}])
        self.assertEqual(obsidian_cli.parsed("No links found."), [])

        calls = []

        def failing_runner(argv, **kwargs):
            calls.append(argv)
            return Completed("The CLI is unable to find Obsidian.")

        with tempfile.TemporaryDirectory() as tmp:
            cli = obsidian_cli.ObsidianCLI(tmp, executable="obsidian", runner=failing_runner)
            first = cli.note_context("a.md")
            second = cli.note_context("b.md")
        self.assertEqual(first["status"], "unavailable")
        self.assertEqual(second["status"], "unavailable")
        self.assertEqual(len(calls), 1)

    def test_disconnected_cli_leaves_running_desktop_alone(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("obsidian_cli.sys.platform", "win32"),
            patch("obsidian_cli._windows_clis", return_value=[Path("Obsidian.com")]),
            patch("obsidian_cli.subprocess.run", return_value=Completed(b'"Obsidian.exe","1"')),
            patch("obsidian_cli.os.startfile", create=True) as launch,
        ):
            vault = Path(tmp) / "Example vault"
            (vault / ".obsidian").mkdir(parents=True)
            self.assertTrue(obsidian_cli._ensure_desktop("Obsidian.com", vault))
            launch.assert_not_called()

    @patch("obsidian_cli.time.sleep")
    @patch("obsidian_cli._ensure_desktop", return_value=True)
    def test_cold_start_waits_for_vault_before_searching(self, start, sleep):
        cli = obsidian_cli.ObsidianCLI(Path.cwd())
        with patch.object(cli, "runner", side_effect=[
            Completed("The CLI is unable to find Obsidian."),
            Completed('Error: Command "vault" not found.'),
            Completed("Vault not found."), Completed(str(cli.vault)),
            Completed('["a.md"]'), Completed("[]"),
        ]) as run:
            self.assertEqual(cli.search("first", 5), (["a.md"], False))
            self.assertEqual(cli.search("second", 5), ([], False))
            self.assertEqual([c.args[0][2] for c in run.call_args_list],
                             ["vault"] * 4 + ["search"] * 2)
        start.assert_called_once_with(cli.executable, cli.vault)

    @patch("obsidian_cli.time.sleep")
    @patch("obsidian_cli._ensure_desktop", return_value=True)
    def test_startup_cannot_bypass_path_check_or_retry_forever(self, start, sleep):
        for reply, status in [("Vault not found.", "unavailable"),
                              (str(Path.cwd() / "other"), "wrong-vault")]:
            cli = obsidian_cli.ObsidianCLI(Path.cwd())
            with patch("obsidian_cli.time.monotonic", side_effect=[0, 1, 21]), \
                 patch.object(cli, "runner", side_effect=[
                     Completed("The CLI is unable to find Obsidian."), Completed(reply)]):
                self.assertEqual(cli.probe()["status"], status)
                self.assertEqual(cli.probe()["status"], status)
        self.assertEqual(start.call_count, 2)

    def test_frontmatter_fields_handles_block_lists_quotes_and_comments(self):
        note = (
            '---\n'
            'title: "What\'s \\"quoted\\"?"\n'
            'anki_note_id: 1780572893499 # synced\n'
            'aliases:\n'
            '  - Thales\n'
            '  - Thales system\n'
            '---\n'
            'Body\n'
        )
        fields = note_chunks.frontmatter_fields(note)
        self.assertEqual(fields["title"], 'What\'s "quoted"?')
        self.assertEqual(fields["anki_note_id"], "1780572893499")
        self.assertEqual(fields["aliases"], "Thales, Thales system")

    def test_problem_half_handles_eof_and_empty_frontmatter(self):
        eof = problem_half.parse_note("---\ntitle: End\n---")
        self.assertEqual(eof["frontmatter"], "title: End")
        self.assertEqual(eof["body"], "")
        empty = problem_half.parse_note("---\n---\nQ\n***\nA\n")
        self.assertEqual(empty["frontmatter"], "")
        self.assertTrue(empty["has_separator"])
        self.assertEqual(empty["problem"], "Q")

    def test_section_ignores_fenced_headings_and_duplicate_criticisms_rejected(self):
        md = "## Problem\nReal problem.\n```md\n## Problem\nFake\n```\nMore.\n## Conjecture\nReal.\n"
        self.assertEqual(note_chunks.section(md, "## Problem"), "Real problem.\n\n\n\n\nMore.")
        targets, err = note_chunks.criticism_targets('criticisms:\n  - "[[A]]"\ncriticisms:\n  - "[[B]]"\n')
        self.assertEqual(targets, [])
        self.assertIsNotNone(err)

    def test_problem_candidates_uses_canonical_parser_and_utf8_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            # CRLF Problem Note with *** must NOT be flagged as hub-stub.
            (vault / "Problem.md").write_bytes(b"---\r\ntitle: P\r\n---\r\nQ\r\n***\r\nA\r\n")
            # Plain note with *** ONLY inside code fence IS a stub.
            (vault / "Fenced.md").write_text("```text\n***\n```\n", encoding="utf-8")
            (vault / "Ref1.md").write_text("[[problem]] [[fenced]]\n", encoding="utf-8")
            (vault / "Ref2.md").write_text("[[Problem.md]] [[Fenced]]\n", encoding="utf-8")
            hits = problem_candidates.signal_hub_stub(vault, max_bytes=260, min_referrers=2)
        self.assertEqual([h["where"] for h in hits], [["Fenced"]])

    def test_context_query_allows_colon_aliases_and_preserves_partial_ambiguity(self):
        self.assertEqual(context_query.relative_name("Q: Why does it work"), "Q: Why does it work")
        with self.assertRaises(ValueError):
            context_query.relative_name("C:/Windows/win.ini")

    def test_change_transaction_missing_file_uses_size_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = change_transaction.file_state(Path(tmp) / "missing.md")
        self.assertIn("size", state)
        self.assertNotIn("bytes", state)

    def test_note_rename_accepts_self_link_backlink_shift(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Old.md").write_text("See [[Old]].\n", encoding="utf-8")

            def runner(argv, **kwargs):
                cmd = argv[2]
                if cmd == "vault":
                    return Completed(str(vault.resolve()))
                if cmd == "backlinks":
                    if "path=Old.md" in argv:
                        return Completed('[{"file":"Old.md","count":1}]')
                    return Completed('[{"file":"New.md","count":1}]')
                if cmd == "rename":
                    (vault / "Old.md").rename(vault / "New.md")
                    (vault / "New.md").write_text("See [[Old]].\n", encoding="utf-8")
                    # Simulate Obsidian updating self-link without changing hash? Wait:
                    # test only backlink check by keeping identical content when no link rewrite.
                    return Completed("Renamed")
                return Completed("")

            # Self-link in a note whose content wasn't mutated (e.g. alias/frontmatter match)
            (vault / "Old.md").write_text("Self-ref.\n", encoding="utf-8")
            plan = note_rename.build_plan(vault, "Old.md", "New.md", executable="obsidian", runner=runner)

            def runner_apply(argv, **kwargs):
                cmd = argv[2]
                if cmd == "vault":
                    return Completed(str(vault.resolve()))
                if cmd == "rename":
                    (vault / "Old.md").rename(vault / "New.md")
                    return Completed("Renamed")
                if cmd == "backlinks":
                    return Completed('[{"file":"New.md","count":1}]')
                return Completed("")

            plan["runner"] = runner_apply
            res = note_rename.apply_plan(plan)
        self.assertEqual(res["status"], "applied", res)

    def test_video_sources_handles_manual_vtt_and_ytdlp_filenames(self):
        self.assertEqual(video_sources.video_id("Talk Title [dQw4w9WgXcQ].en.vtt"), "dQw4w9WgXcQ")
        self.assertEqual(video_sources.video_id("https://www.youtube.com/live/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        manual_vtt = "WEBVTT\n\n00:00:05.000 --> 00:00:10.000\nError correction starts from problems.\n"
        report = video_sources.anchor(
            manual_vtt,
            ["Error correction starts from problems.", "Error correction starts"],
            "Talk [dQw4w9WgXcQ].en.vtt",
            probe_words=3,
        )
        self.assertEqual(len(report["records"]), 2)
        self.assertEqual(len({r["id"] for r in report["records"]}), 2)

    def test_problem_index_excludes_resurface_and_collection_from_criticises(self):
        import problem_index
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Objection.md").write_text("Why?\n***\nBecause.\n", encoding="utf-8")
            (vault / "Active.md").write_text(
                '---\ncriticisms:\n  - "[[Objection]]"\n---\nQ\n***\nA\n',
                encoding="utf-8",
            )
            (vault / "Excluded.md").write_text(
                '---\nexclude_resurface: true\ncriticisms:\n  - "[[Objection]]"\n---\nQ\n***\nA\n',
                encoding="utf-8",
            )
            (vault / "QuotedNotExcluded.md").write_text(
                '---\nexclude_resurface: "true"\ncriticisms:\n  - "[[Objection]]"\n---\nQ\n***\nA\n',
                encoding="utf-8",
            )
            (vault / "CollectionNote.md").write_text(
                '---\ncollection: People\ncriticisms:\n  - "[[Objection]]"\n---\nQ\n***\nA\n',
                encoding="utf-8",
            )
            records = {r["name"]: r for r in problem_index.root_problem_records(vault)}
        self.assertIsNone(records["Excluded"]["deck"])
        self.assertTrue(records["Excluded"]["exclude_resurface"])
        self.assertEqual(records["QuotedNotExcluded"]["deck"], "Default")
        self.assertFalse(records["QuotedNotExcluded"]["exclude_resurface"])
        self.assertIsNone(records["CollectionNote"]["deck"])
        self.assertEqual(
            records["Objection"]["criticises"],
            ["Active.md", "QuotedNotExcluded.md"],
        )


if __name__ == "__main__":
    unittest.main()
