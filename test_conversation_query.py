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
        self.assertFalse(result["scope"]["tool_results_included"])
        self.assertFalse(context["scope"]["tool_results_included"])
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
        first = lookup(home=self.home, at=item["at"])["records"][0]
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_offset"], len(first["text"]))
        last = lookup(home=self.home, at=item["at"], offset=2500)["records"][0]
        self.assertEqual(last["text"], " tail")
        self.assertTrue(last["truncated"])
        self.assertFalse(last["has_more"])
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

    def test_gemini_full_search_and_old_compact_locators(self):
        folder = ".gemini/antigravity/brain/session/.system_generated/logs/"
        question = dict(type="USER_INPUT", content="<USER_REQUEST>Question</USER_REQUEST>")
        short = dict(type="PLANNER_RESPONSE", content="answer", truncated_fields=["content"])
        self.log(folder+"transcript.jsonl", question, short)
        def search(term):
            return lookup(home=self.home, terms=[term], host="gemini", include_replies=True)
        self.assertEqual(search("last line")["status"], "partial")
        old = search("question")["records"][0]["at"]
        clipped = search("answer")["records"][0]["at"]
        self.log(folder+"transcript_full.jsonl", question,
                 dict(type="PLANNER_RESPONSE", content="answer last line"),
                 dict(type="USER_INPUT", content="<USER_REQUEST>" + "x"*5000 + " Stage 3</USER_REQUEST>"))
        self.assertEqual(search("answer")["scope"]["matches"], 1)
        self.assertEqual(search("Stage 3")["status"], "complete")
        self.assertIn("Stage 3", search("Stage 3")["records"][0]["text"])
        self.assertEqual(lookup(home=self.home, at=old)["records"][1]["text"], "answer last line")
        result = lookup(home=self.home, at=clipped)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["records"][1]["text"], "answer")

    def test_thread_without_phrase_and_continuation_without_repeated_neighbours(self):
        for session in ("p", "q"):
            self.log(f".claude/projects/test/{session}.jsonl",
                     dict(type="user", message=dict(content=session)),
                     dict(type="assistant", message=dict(content="x"*2401)),
                     dict(type="user", message=dict(content="next")))
        rows = lookup(home=self.home, thread="p", include_replies=True)["records"]
        self.assertEqual([r["thread"] for r in rows], ["p"] * 3)
        at = next(r["at"] for r in rows if r["role"] == "assistant")
        before, answer, after = lookup(home=self.home, at=at)["records"]
        self.assertEqual((before["text"], after["text"]), ("p", "next"))
        tail, = lookup(home=self.home, at=at, offset=answer["next_offset"])["records"]
        self.assertEqual(answer["text"] + tail["text"], "x"*2401)
        self.assertNotIn("next_offset", tail)
        for args in ({}, {"terms": [" "]}, {"terms": ["a"], "limit": 25}, {"terms": ["a"], "thread": ""}):
            with self.assertRaises(ValueError):
                lookup(home=self.home, **args)

    def test_filter_by_message_date_and_session_identity(self):
        for session in ("one", "two"):
            self.log(f".codex/sessions/2026/01/01/rollout-{session}.jsonl",
                     dict(type="session_meta", payload=dict(id=session)),
                     *(dict(type="event_msg", timestamp=stamp,
                            payload=dict(type="user_message", message="topic " + str(stamp)))
                       for stamp in ("2026-01-03T00:00:00Z", "2026-01-01T00:00:00Z",
                                     "2026-01-04T00:00:00Z", None, "invalid")))
        result = lookup(home=self.home, terms=["topic"], thread="one", since="2026-01-02", limit=1)
        self.assertEqual(result["scope"]["matches"], 2)
        self.assertEqual(result["records"][0]["thread"], "one")
        self.assertEqual(result["records"][0]["date"], "2026-01-04T00:00:00Z")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(lookup(home=self.home, terms=["topic"], thread="one")["scope"]["matches"], 5)
        self.assertEqual(lookup(home=self.home, terms=["topic"], thread="missing")["status"], "unavailable")
