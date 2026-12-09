import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from thales_index import audit_summary, thales_surface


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

            records = thales_surface(vault, max_chars=200)
            self.assertEqual([r["stem"] for r in records], ["Alpha", "Beta"])
            self.assertTrue(records[0]["has_problem"])
            self.assertEqual(records[0]["summary"], "Why does [[Beta]] conflict with Alpha?")
            self.assertEqual(records[0]["thales_links"], ["Beta"])
            self.assertEqual(records[0]["inlinks"], 0)

            self.assertFalse(records[1]["has_problem"])
            self.assertEqual(
                records[1]["summary"],
                "First body paragraph without a problem heading.",
            )
            self.assertEqual(records[1]["inlinks"], 1)

            diag = audit_summary(records, bloat_bytes=50)
            self.assertEqual(diag["count"], 2)
            self.assertEqual(diag["missing_problem_heading"], ["memory/Thales/Beta.md"])
            self.assertEqual(diag["zero_thales_inlinks"], ["memory/Thales/Alpha.md"])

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
            self.assertEqual(data["summary"]["count"], 1)
            self.assertEqual(data["notes"][0]["title"], "Café")

            text_res = subprocess.run(
                [sys.executable, str(root / "thales_index.py"), "--vault", str(vault), "--audit"],
                capture_output=True,
            )
            self.assertEqual(text_res.returncode, 0, text_res.stderr)
            out = text_res.stdout.decode("utf-8")
            self.assertIn("Thales working memory: 1 notes", out)
            self.assertIn("## CRUD Audit", out)


if __name__ == "__main__":
    unittest.main()
