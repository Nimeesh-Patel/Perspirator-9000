import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from thales_index import audit_summary, path_catalog, thales_paths, thales_surface


class ThalesIndexTests(unittest.TestCase):
    def test_scans_problem_heading_and_fallback_paragraph(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            thales = vault / "memory" / "Thales"
            thales.mkdir(parents=True)
            (thales / "Alpha.md").write_text(
                "---\ntitle: Alpha Problem\n---\n# Alpha Problem\n\n"
                "## Problem\n\nWhy does [[Beta]] conflict with Alpha?\n\n"
                "## Notes\n\nDetails.\n",
                encoding="utf-8",
            )
            (thales / "Beta.md").write_text(
                "---\ntitle: Beta\n---\n# Beta\n\n"
                "First body paragraph without a problem heading.\n\n"
                "Second paragraph ignored in summary.\n",
                encoding="utf-8",
            )

            records, errors = thales_surface(vault, max_chars=200)
            self.assertEqual(errors, [])
            self.assertEqual([r["stem"] for r in records], ["Alpha", "Beta"])
            self.assertTrue(records[0]["has_problem"])
            self.assertEqual(records[0]["summary"], "Why does [[Beta]] conflict with Alpha?")

            self.assertFalse(records[1]["has_problem"])
            self.assertEqual(
                records[1]["summary"],
                "First body paragraph without a problem heading.",
            )

            diag = audit_summary(records, bloat_bytes=50)
            self.assertEqual(diag["count"], 2)
            self.assertEqual(diag["missing_problem_heading"], ["memory/Thales/Beta.md"])

    def test_path_catalog_keeps_exact_names_and_marks_omissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            thales = Path(tmp) / "memory" / "Thales"
            thales.mkdir(parents=True)
            (thales / "Alphä.md").write_text("A different display title", encoding="utf-8")
            (thales / "Beta.md").write_text("Another note", encoding="utf-8")
            (thales / "Folder.md").mkdir()
            vault, paths = thales_paths(tmp)

            name = "memory/Thales/Alphä.md\n"
            catalog = path_catalog(vault, paths, max_bytes=len(name.encode("utf-8")))
            self.assertIn("1 of 2 shown", catalog)
            self.assertIn(name, catalog)
            self.assertNotIn("Beta.md", catalog)
            self.assertNotIn("A different display title", catalog)
            self.assertIn("List shortened", catalog)

    def test_cli_outputs_utf8_json_and_compact_text(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            thales = vault / "memory" / "Thales"
            thales.mkdir(parents=True)
            (thales / "Note.md").write_text(
                "---\ntitle: Café\n---\n## Problem\n\nWhy ɪ?\n",
                encoding="utf-8",
            )
            res = subprocess.run(
                [sys.executable, str(root / "thales_index.py"), "--vault", str(vault), "--json"],
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout.decode("utf-8"))
            self.assertEqual(data["status"], "complete")
            self.assertEqual(data["summary"]["count"], 1)
            self.assertEqual(data["notes"][0]["title"], "Café")

            text_res = subprocess.run(
                [sys.executable, str(root / "thales_index.py"), "--vault", str(vault), "--audit"],
                capture_output=True,
            )
            self.assertEqual(text_res.returncode, 0, text_res.stderr)
            out = text_res.stdout.decode("utf-8")
            self.assertIn("1 of 1 notes readable", out)
            self.assertIn("## Structural audit", out)

    def test_cli_retains_paths_and_reports_partial_audit_when_a_note_is_unreadable(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            thales = Path(tmp) / "memory" / "Thales"
            thales.mkdir(parents=True)
            (thales / "Broken.md").write_bytes(b"\xff")
            (thales / "Readable.md").write_text("A usable note", encoding="utf-8")
            command = [sys.executable, str(root / "thales_index.py"), "--vault", tmp]

            catalog = subprocess.run(command, capture_output=True, check=True).stdout.decode("utf-8")
            self.assertIn("memory/Thales/Broken.md", catalog)
            self.assertIn("memory/Thales/Readable.md", catalog)

            result = subprocess.run([*command, "--json"], capture_output=True, check=True)
            audit = json.loads(result.stdout.decode("utf-8"))
            self.assertEqual(audit["status"], "partial")
            self.assertEqual([rec["stem"] for rec in audit["notes"]], ["Readable"])
            self.assertEqual([error["path"] for error in audit["errors"]],
                             ["memory/Thales/Broken.md"])
            self.assertNotIn("zero_thales_inlinks", audit["summary"])


if __name__ == "__main__":
    unittest.main()
