"""Stop behaviour of streaming reads, malformed stream lines, empty-history hint."""
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from backend import core
from backend.api.bridge import KernelAPI
from backend.services.code.approvals import Run
from backend.services.code.project_fs import ProjectFS
from backend.services.code.protocol import Protocol


def chunked(payload: bytes) -> bytes:
    return b"%x\r\n%s\r\n" % (len(payload), payload)


class SilentServer:
    """One-shot HTTP server on an ephemeral port with scripted behaviour."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                conn.settimeout(10)
                data = b""
                while b"\r\n\r\n" not in data:
                    part = conn.recv(65536)
                    if not part:
                        return
                    data += part
                head, _, rest = data.partition(b"\r\n\r\n")
                length = 0
                for line in head.decode("latin1").splitlines()[1:]:
                    if line.lower().startswith("content-length:"):
                        length = int(line.split(":", 1)[1])
                while len(rest) < length:
                    rest += conn.recv(65536)
                self.behaviour(conn)
        except (OSError, ValueError):
            pass
        finally:
            self.sock.close()


def run_client(fn, stop):
    outcome = {}

    def target():
        try:
            outcome["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - test asserts on the kind
            outcome["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, outcome


class TransportStopTests(unittest.TestCase):
    def test_stop_during_silent_prefill_without_external_close(self):
        server = SilentServer(lambda conn: time_sleep(30))
        stop = threading.Event()
        thread, outcome = run_client(
            lambda: core.open_ollama_stream("/api/chat", b"{}", should_stop=stop.is_set,
                                            host="127.0.0.1", port=server.port),
            stop)
        time_sleep(0.5)
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "client still blocked after stop")
        self.assertIsInstance(outcome.get("error"), InterruptedError)

    def test_stop_during_silent_body(self):
        def behaviour(conn):
            conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            conn.sendall(chunked(b'{"message":{"content":"hi"}}\n'))
            time_sleep(30)

        server = SilentServer(behaviour)
        stop = threading.Event()
        registered = []

        def client():
            stream = core.open_ollama_stream("/api/chat", b"{}", should_stop=stop.is_set,
                                             register=registered.append,
                                             host="127.0.0.1", port=server.port)
            with stream:
                first = stream.readline(65536)
                assert first == b'{"message":{"content":"hi"}}\n', first
                return stream.readline(65536)

        thread, outcome = run_client(client, stop)
        time_sleep(0.5)
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "client still blocked after stop")

    def test_stop_via_registered_socket_shutdown(self):
        server = SilentServer(lambda conn: time_sleep(30))
        stop = threading.Event()
        registered = []

        def client():
            return core.open_ollama_stream("/api/chat", b"{}", should_stop=stop.is_set,
                                           register=registered.append,
                                           host="127.0.0.1", port=server.port)

        thread, outcome = run_client(client, stop)
        time_sleep(0.5)
        self.assertTrue(registered, "socket was not registered before headers arrived")
        stop.set()
        try:
            registered[0].shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        thread.join(5)
        self.assertFalse(thread.is_alive(), "client still blocked after socket shutdown")


def time_sleep(seconds):
    import time as _time
    _time.sleep(seconds)


def http_answer(status, body, framing="length"):
    """A whole HTTP response. Real Ollama ends its error bodies without a newline."""
    head = b"HTTP/1.1 " + status.encode("ascii") + b"\r\n"
    if framing == "chunked":
        return head + b"Transfer-Encoding: chunked\r\n\r\n" + chunked(body) + b"0\r\n\r\n"
    if framing == "length":
        head += b"Content-Length: %d\r\n" % len(body)
    return head + b"\r\n" + body


class UnfinishedLineTests(unittest.TestCase):
    """A buffered piece of a line must not be mistaken for new data."""

    HEAD = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"

    def open(self, server, stop=None):
        return core.open_ollama_stream("/api/chat", b"{}",
                                       should_stop=stop.is_set if stop else None,
                                       host="127.0.0.1", port=server.port)

    def test_error_body_without_newline(self):
        body = b'{"error":"model requires more system memory (48.7 GiB) than is available"}'
        for framing in ("length", "chunked", "eof"):
            with self.subTest(framing=framing):
                response = http_answer("500 Internal Server Error", body, framing)
                server = SilentServer(lambda conn: conn.sendall(response))
                thread, outcome = run_client(lambda: self.open(server), None)
                thread.join(5)
                self.assertFalse(thread.is_alive(), "client spins on a line without a newline")
                self.assertIsInstance(outcome.get("error"), urllib.error.HTTPError)
                self.assertEqual(outcome["error"].code, 500)
                self.assertEqual(outcome["error"].read(), body)

    def test_long_line_in_two_pieces(self):
        line = json.dumps({"message": {"content": "x" * 9000}}).encode() + b"\n"

        def behaviour(conn):
            conn.sendall(self.HEAD + chunked(line[:4096]))
            time_sleep(0.2)
            conn.sendall(chunked(line[4096:]) + b"0\r\n\r\n")

        server = SilentServer(behaviour)

        def client():
            with self.open(server) as stream:
                return [stream.readline(2**21), stream.readline(2**21)]

        thread, outcome = run_client(client, None)
        thread.join(5)
        self.assertFalse(thread.is_alive(), "client spins on a half-received line")
        self.assertEqual(outcome.get("value"), [line, b""])

    def test_stop_in_the_middle_of_a_line(self):
        def behaviour(conn):
            conn.sendall(self.HEAD + chunked(b'{"message":{"content":"' + b"x" * 5000))
            time_sleep(30)

        server = SilentServer(behaviour)
        stop = threading.Event()
        thread, outcome = run_client(lambda: self.open(server, stop).readline(2**21), stop)
        time_sleep(0.5)
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "client still blocked after stop")
        self.assertIsInstance(outcome.get("error"), InterruptedError)


class KernelCodeTransportTests(unittest.TestCase):
    """Kernel Code reads the same stream: refusals and big file writes."""

    def ask(self, *responses):
        self.enterContext(patch("backend.services.code.local_model.require_local_model", return_value="demo"))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        run = Run("p", "t", str(folder), {"model": "demo"})
        self.addCleanup(run.stop.set)
        protocol = Protocol(run, ProjectFS(folder), {"messages": []},
                            {"id": "now", "role": "user", "text": "Задача"})
        servers = iter([SilentServer(behaviour) for behaviour in responses])
        connect, bodies = core.open_ollama_stream, []

        def request(path, payload, **kwargs):
            bodies.append(json.loads(payload))
            return connect(path, payload, host="127.0.0.1", port=next(servers).port, **kwargs)

        with patch.object(core, "open_ollama_stream", side_effect=request):
            thread, outcome = run_client(protocol.ask, run.stop)
            thread.join(10)
            self.assertFalse(thread.is_alive(), "Kernel Code is stuck reading the answer")
        self.assertNotIn("error", outcome)
        return outcome["value"], bodies

    def test_model_without_tools_uses_the_fallback_protocol(self):
        refusal = http_answer("400 Bad Request", b'{"error":"demo:latest does not support tools"}')
        done = json.dumps({"message": {"content": "Готово"}, "done": True}).encode() + b"\n"
        (text, calls, _), bodies = self.ask(
            lambda conn: conn.sendall(refusal),
            lambda conn: conn.sendall(http_answer("200 OK", done, "chunked")))
        self.assertEqual((text, calls), ("Готово", []))
        self.assertEqual(["tools" in body for body in bodies], [True, False])

    def test_big_file_write_arrives_in_two_pieces(self):
        line = json.dumps({"done": True, "message": {"content": "", "tool_calls": [{"function": {
            "name": "write_file", "arguments": {"path": "a.txt", "content": "x" * 8000}}}]}}).encode()

        def behaviour(conn):
            conn.sendall(UnfinishedLineTests.HEAD + chunked(line[:4096]))
            time_sleep(0.2)
            conn.sendall(chunked(line[4096:] + b"\n") + b"0\r\n\r\n")

        (_, calls, _), _ = self.ask(behaviour)
        self.assertEqual(calls, [("write_file", {"path": "a.txt", "content": "x" * 8000})])


class ChatStreamRobustnessTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, APPDATA=folder))
        self.api = KernelAPI()
        self.addCleanup(self.api.close)
        self.api._emit = lambda *a: None

    def test_invalid_line_does_not_lose_answer(self):
        payload = (
            b'{"message":{"content":"Hello "}}\n'
            b"this is not json\n"
            b'{"message":{"content":"world"},"done":true,"eval_count":2,"prompt_eval_count":3}\n'
        )
        with patch.object(core, "open_ollama_stream", return_value=io.BytesIO(payload)):
            result = self.api._stream_chat_once({}, "t", threading.Event(), False)
        self.assertEqual(result["answer"], "Hello world")

    def test_generate_chat_empty_history_with_hint(self):
        seen = {}

        def fake_body(model, messages, extra=None, think=None, meta=None, generation_options=None):
            seen["messages"] = messages
            if meta is not None:
                meta.update({"num_predict": 800, "history_trimmed": False})
            return {"model": model, "messages": messages, "stream": True}

        fake_result = {
            "answer": "OK", "visible_answer": "OK", "thinking": "", "thinking_elapsed": None,
            "thinking_seen": False, "done_reason": "stop", "eval_count": 1,
            "prompt_eval_count": 1, "speed": None, "reported": 2,
            "char_limit_hit": False, "think_sent": None,
        }
        with patch.object(core, "model_capabilities", return_value=set()), \
                patch.object(core, "model_thinking_options", return_value=None), \
                patch.object(self.api, "_chat_body", side_effect=fake_body), \
                patch.object(self.api, "_stream_chat_once", return_value=fake_result):
            answer, _, _ = self.api._generate_chat(
                "t", threading.Event(), "m", [], {}, ("custom", "подсказка"), {})
        self.assertEqual(answer, "OK")
        contents = [m.get("content", "") for m in seen["messages"]]
        self.assertFalse(any("подсказка" in c for c in contents))


if __name__ == "__main__":
    unittest.main()
