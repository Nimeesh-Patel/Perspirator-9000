import json
from pathlib import Path
import tempfile
import unittest

from conversation_query import lookup


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()

    def log(self, path, *rows):
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        return file

    def test_command_and_surrounding_exchange(self):
        def msg(role, content, **extra):
            return dict(type=role, message=dict(content=content), **extra)
        file = self.log(".claude/projects/p/task.jsonl",
                        msg("assistant", "Which condition?"),
                        msg("user", "<command-name>/skill</command-name><command-args>Keep the\nlink</command-args>"),
                        msg("user", "Keep the link", isMeta=True),
                        msg("user", [dict(type="tool_result", content="private")]),
                        msg("assistant", [dict(type="thinking", thinking="private"),
                                          dict(type="text", text="Done")]))
        result = lookup(home=self.home, terms=["KEEP the link"])
        self.assertEqual(result["status"], "partial")  # two providers absent
        self.assertEqual(len(result["records"]), 1)
        at = result["records"][0]["at"]
        context = lookup(home=self.home, at=at)
        self.assertEqual([m["text"] for m in context["records"]],
                         ["Which condition?", "Keep the\nlink", "Done"])
        file.write_text(file.read_text().replace("Keep", "Drop"))
        self.assertEqual(lookup(home=self.home, at=at)["status"], "unavailable")

    def test_codex_mirrors_and_truncated_exchange(self):
        text = "a" * 2500 + " tail"
        file = self.log(".codex/sessions/2026/12/03/rollout-id.jsonl",
                        dict(type="session_meta", payload=dict(id="thread")),
                        dict(type="event_msg", payload=dict(type="user_message", message=text)),
                        dict(type="response_item", payload=dict(type="message", role="user",
                             content=[dict(type="input_text", text=text)])))
        result = lookup(home=self.home, terms=["tail"], host="codex")
        self.assertEqual(result["scope"]["matches"], 1)
        item = result["records"][0]
        self.assertEqual(item["thread"], "thread")
        self.assertIn("tail", item["text"])
        self.assertEqual(lookup(home=self.home, at=item["at"], offset=2500)["records"][0]["text"], " tail")
        try:
            import zstandard
        except ImportError:
            return
        file.with_suffix(".jsonl.zst").write_bytes(zstandard.compress(file.read_bytes()))
        file.unlink()
        self.assertEqual(lookup(home=self.home, at=item["at"])["status"], "complete")

    def test_gemini_roles_and_partial_coverage(self):
        path = self.log(".gemini/antigravity/brain/session/.system_generated/logs/transcript.jsonl",
                        dict(type="USER_INPUT", content="<USER_REQUEST>question</USER_REQUEST>injected"),
                        dict(type="PLANNER_RESPONSE", content="reply", thinking="private"))
        with path.open("ab") as stream:
            stream.write(b"broken")
        def search(term, replies=False):
            return lookup(home=self.home, terms=[term], host="gemini", include_replies=replies)
        for term in ("injected", "private", "reply"):
            self.assertFalse(search(term)["records"])
        self.assertEqual(search("reply", True)["records"][0]["role"], "assistant")
        self.assertEqual(search("question")["status"], "partial")
        with self.assertRaises(ValueError):
            lookup(home=self.home, at="../arbitrary")
