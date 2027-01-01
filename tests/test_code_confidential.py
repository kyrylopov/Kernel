"""Synthetic inputs for the project's shared credential policy."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.services.code import protocol
from backend.services.code.approvals import Run
from backend.services.code.confidential import ConfidentialStream, REDACTED, clean_code
from backend.services.code.project_fs import ProjectFS, decode_text
from backend.services.code.terminal import Entry, MAX_LINE_BYTES, TerminalManager


class CodeConfidentiality(unittest.TestCase):
    def test_native_call_history_is_masked_without_mutating_dispatch_arguments(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        root.mkdir()
        run = Run("project", "task", str(root), {"model": "demo", "model_context": 32768}, read_only=False)
        task = {"messages": [{"role": "action", "id": "previous", "action": {
            "tool": "search_code", "args": {"query": "Cookie: old-synthetic-secret"}, "status": "ok"}}]}
        model = protocol.Protocol(run, ProjectFS(root), task, {"id": "current", "role": "user", "text": "test"})
        content = 'DB_PASSWORD="synthetic-key-123"'
        key = "ghp_" + "Z9" * 16
        calls = [("write_file", {"path": "example.py", "content": content}),
                 ("verify_project", {"paths": ["demo.py", key]})]
        with patch.object(protocol, "_request_model", return_value=("", calls, {})):
            _, dispatched, _ = model.ask()
        self.assertEqual(dispatched[0][1]["content"], content)
        self.assertEqual(dispatched[1][1]["paths"], ["demo.py", key])
        with self.assertRaises(PermissionError):
            decode_text(dispatched[0][1]["content"].encode())
        model.result("write_file", "denied")
        model.result("verify_project", "denied")
        messages = model._body()["messages"]
        for secret in ("synthetic-key-123", key, "old-synthetic-secret"):
            self.assertNotIn(secret, protocol.dumps(messages))
        history = next(m["tool_calls"] for m in messages if "tool_calls" in m)
        self.assertEqual(history[0]["function"]["arguments"], {"path": "example.py", "content": clean_code(content)})
        self.assertEqual(history[1]["function"]["arguments"]["paths"], ["demo.py", REDACTED])

    def test_rejected_native_calls_leave_no_argument_values_in_retries(self):
        run = Run("project", "task", "fixture")
        for reason, args in [("stop", {"content": "synthetic-failure"}),
                             ("length", {"path": "example.py", "content": "synthetic-failure"})]:
            with self.subTest(reason=reason):
                fn = {"name": "write_file", "arguments": args}
                frame = {"done": True, "done_reason": reason, "message": {"tool_calls": [{"function": fn}]}}
                with self.assertRaises(protocol.ModelMistake) as failure:
                    protocol.read_response(io.BytesIO(json.dumps(frame).encode()), run)
                self.assertIn("write_file", failure.exception.answer)
                self.assertNotIn("synthetic-failure", failure.exception.answer)

    def test_mask_whole_value_and_keep_surrounding_code(self):
        for value in ("ghp_" + "Z9" * 16, "glpat-" + "Z9" * 12, "sk-proj-" + "aZ9-" * 8,
                      "ASIA" + "Z9" * 8, "sk_live_" + "Z9" * 12, "hf_" + "Q4" * 11,
                      "eyJ" + "Z9" * 10 + ".demo.fixture"):
            with self.subTest(prefix=value[:4]):
                expected = "prefix " + REDACTED + " suffix"
                self.assertEqual(clean_code("prefix " + value + " suffix"), expected)
                self.assertEqual(clean_code(expected), expected)

    def test_compound_assignments_headers_and_uri(self):
        cases = [
            ('DB_PASSWORD="Example9!xyz"', 'DB_PASSWORD="[СКРЫТО]"'),
            ('DB_PASSWORD="two sample words"', 'DB_PASSWORD="[СКРЫТО]"'),
            ('SESSION_SECRET=synthetic', 'SESSION_SECRET=[СКРЫТО]'),
            ('{"refreshToken":"a3bc5e6x7y8z"}', '{"refreshToken":"[СКРЫТО]"}'),
            ("Authorization: Bearer synthetic", "Authorization: [СКРЫТО]"),
            ("Cookie: test=demo; id=example", "Cookie: [СКРЫТО]"),
            ("X-Api-Key: synthetic", "X-Api-Key: [СКРЫТО]"),
            ("postgres://sample:fixture@localhost/db", "postgres://[СКРЫТО]@localhost/db"),
            ("https://example.invalid/?access_token=sample&n=1",
             "https://example.invalid/?access_token=[СКРЫТО]&n=1"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(clean_code(value), expected)
                self.assertEqual(clean_code(expected), expected)
                with self.assertRaises(PermissionError):
                    decode_text(value.encode("utf-8"))

    def test_private_blocks_and_stream_fragments(self):
        begin = "-----BEGIN OPENSSH PRIVATE KEY-----"
        end = "-----END OPENSSH PRIVATE KEY-----"
        self.assertEqual(clean_code(f"start\n{begin}\nsample\n{end}\ndone"), f"start\n{REDACTED}\ndone")
        self.assertEqual(clean_code(f"{begin}\nunfinished"), REDACTED)
        stdout, stderr = ConfidentialStream(), ConfidentialStream()
        for line in (begin, "sample", end):
            self.assertEqual(stdout.consume(line), REDACTED)
            self.assertEqual(stderr.consume("independent"), "independent")
        self.assertEqual(stdout.consume("done"), "done")
        self.assertEqual(stdout.consume("long", truncated=True), REDACTED)
        self.assertEqual(stdout.consume("continuation"), REDACTED)
        self.assertEqual(stdout.consume("safe"), "safe")

    def test_terminal_sanitizes_before_buffering_and_emitting(self):
        events = []
        manager = TerminalManager(lambda _, data: events.append(data["text"]))
        payload = (b"sample\n-----BEGIN PRIVATE KEY-----\nprivate-content\n-----END PRIVATE KEY-----\n"
                   b"Cookie: session=private-cookie\n" + b"x" * MAX_LINE_BYTES + b"private-tail\ndone\n")
        entry = Entry({}, SimpleNamespace(stdout=io.BytesIO(payload)), None, "sample")
        manager._read(entry, "stdout")
        self.assertFalse(entry.read_error)
        self.assertEqual(events[0], "sample")
        self.assertEqual(events[-1], "done")
        self.assertEqual(entry.text(), "\n".join(events))
        for value in ("private-content", "private-cookie", "private-tail"):
            self.assertNotIn(value, entry.text())

    def test_all_text_entry_points_consider_complete_content(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        root.mkdir()
        (root / "README.md").write_text("ordinary line\n" + "text\n" * 300 + "Cookie: cookie=sample\n",
                                       encoding="utf-8")
        fs = ProjectFS(root)
        for read in (fs.read_text, fs.read_for_viewer, lambda name: fs.read_text(name, 1, 1)):
            with self.assertRaises(PermissionError):
                read("README.md")
        self.assertIsNone(fs.summary()["readme"])
        self.assertFalse(fs.search("ordinary")["results"])

    def test_private_filenames_filtered_and_examples_remain_readable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "project"
        root.mkdir()
        fs = ProjectFS(root)
        for name in ("application_default_credentials.json", "serviceAccountKey.json",
                     "state.tfstate.backup", "firebase-adminsdk-test.json", "example.p8",
                     ".pgpass", "tokens.json", "stores/session.db", "glpat-" + "Z9" * 12 + ".txt"):
            with self.subTest(name=name):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"synthetic")
                with self.assertRaises(PermissionError):
                    fs.read_for_viewer(name)
                self.assertNotIn(name, [row["path"] for row in fs.tree()])
        self.assertFalse(fs.search("synthetic")["results"])
        sample = "HOST=localhost\nDB_PASSWORD=${DB_PASSWORD}\nAPI_KEY=YOUR_API_KEY\n"
        for name in (".env.example", ".env.template", ".env.sample"):
            (root / name).write_bytes(sample.encode())
            self.assertEqual(fs.read_text(name)["text"], sample)
