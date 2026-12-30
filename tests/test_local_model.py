"""
M17: a model on this computer, through Ollama. The tests talk to a real HTTP server on 127.0.0.1 that answers the
way Ollama does, so sockets, limits and deadlines are real. No model runs, so nothing here says how good one is.

Threats covered: a command that leaves the computer (cloud models, proxies, redirects, another host), a reply that
is wrong, too big or never ends, and an answer that tries to get around ARC's checks.
"""

import contextlib
import inspect
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import arc
from arc_engine import ArcEngine
from gemini_reasoner import GeminiReasoner
from models import ExecutionStatus, ProposalStatus
from permission import ApprovalDecision, PlanApprover
from reasoner import ReasoningRequest
from reasoning_transport import (
    LOCAL_MODEL_VARIABLE, MAX_PAYLOAD_BYTES, GeminiHttpTransport, OllamaTransport, TransportConnectionError,
    TransportError, TransportPayloadLimitError, TransportTimeoutError, local_model_name,
)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval"))
import run_planner_eval  # noqa: E402

OPEN_NOTEPAD = {"status": "PROPOSED", "intents": [{"goal": "OPEN_APP", "entities": {"target_app": "notepad"}}]}


def answer(content, **changes):
    """Ollama's reply to a non-streaming /api/chat request."""
    text = content if isinstance(content, str) else json.dumps(content)
    reply = {"model": "tiny:latest", "message": {"role": "assistant", "content": text}, "done": True,
             "done_reason": "stop", "prompt_eval_count": 40, "eval_count": 9}
    reply.update(changes)
    return reply


class FakeOllama:
    """An HTTP server on 127.0.0.1. ``reply`` is a JSON value, raw bytes, or a function that writes to the handler."""

    def __init__(self, reply, status=200, headers=()):
        self.requests = seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.path, json.loads(body), dict(self.headers)))
                if callable(reply):
                    with contextlib.suppress(OSError):  # ARC hung up, as it should
                        reply(self)
                    return
                data = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port

    def __enter__(self):
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


def ask(server, payload=None, model="tiny", **options):
    transport = OllamaTransport(model, port=server.port, **options)
    return transport.send(payload or {"instructions": "Be brief.", "user_goal": "open notepad"}), transport


class TestRequest(unittest.TestCase):

    def test_the_request_asks_for_the_local_model_and_a_whole_prompt(self):
        schema = {"type": "object"}
        with FakeOllama(answer(OPEN_NOTEPAD)) as server:
            text, transport = ask(server, {"instructions": "Rules", "user_goal": "g", "response_schema": schema})
        self.assertEqual(json.loads(text), OPEN_NOTEPAD)
        (path, body, headers), = server.requests
        self.assertEqual(path, "/api/chat")
        self.assertEqual(body["model"], "tiny:latest:local")
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Rules"})
        self.assertEqual(json.loads(body["messages"][1]["content"]), {"user_goal": "g"})
        self.assertEqual(body["format"], schema)
        self.assertEqual((body["stream"], body["truncate"], body["shift"]), (False, False, False))
        self.assertGreaterEqual(body["options"]["num_ctx"], 8192)
        self.assertEqual(transport.get_last_telemetry()["token_usage"],
                         {"prompt_tokens": 40, "candidate_tokens": 9, "total_tokens": 49})

    def test_no_key_leaves_with_the_request(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "secret-key"}), FakeOllama(answer("{}")) as server:
            ask(server)
        self.assertNotIn("secret-key", json.dumps(server.requests))

    def test_the_host_cannot_be_chosen(self):
        self.assertNotIn("host", inspect.signature(OllamaTransport).parameters)
        with mock.patch.dict(os.environ, {"OLLAMA_HOST": "203.0.113.5:80"}):
            self.assertEqual(OllamaTransport("tiny").host, "127.0.0.1")

    def test_a_proxy_in_the_environment_is_not_used(self):
        with FakeOllama(answer("proxied")) as proxy, FakeOllama(answer("direct")) as server:
            address = f"http://127.0.0.1:{proxy.port}"
            names = {n: address for n in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")}
            with mock.patch.dict(os.environ, dict(names, NO_PROXY="", no_proxy="")):
                self.assertEqual(ask(server)[0], "direct")
        self.assertEqual(proxy.requests, [])

    def test_a_redirect_is_not_followed(self):
        with FakeOllama(answer("elsewhere")) as other:
            for status in (301, 302, 307, 308):
                to = [("Location", f"http://127.0.0.1:{other.port}/api/chat")]
                with self.subTest(status), FakeOllama(answer("here"), status, to) as server:
                    with self.assertRaises(TransportError):
                        ask(server)
        self.assertEqual(other.requests, [])


class TestSlowStart(unittest.TestCase):
    """Loading a model and reading its first prompt can take minutes. Ollama throws that work away if ARC hangs up."""

    def test_the_warm_up_is_the_start_of_the_question_and_holds_nothing_the_user_typed(self):
        with FakeOllama(answer("{}", done_reason="length")) as server:
            OllamaTransport("tiny", port=server.port).warm_up({"instructions": "Rules", "goal": ""})
        with FakeOllama(answer("{}")) as asked:
            ask(asked, {"instructions": "Rules", "goal": "private words"})
        (path, warm, _headers), = server.requests
        (_path, body, _headers), = asked.requests
        self.assertEqual((path, warm["options"].pop("num_predict")), ("/api/chat", 1))
        body["options"].pop("num_predict")
        for key in ("model", "options", "keep_alive", "think", "truncate"):
            self.assertEqual(warm[key], body[key], key)
        self.assertEqual(warm["messages"][0], body["messages"][0])
        self.assertEqual(json.loads(warm["messages"][1]["content"]), {"goal": ""})
        self.assertIs(body["think"], False)

    def test_a_warm_up_that_goes_elsewhere_or_fails_is_an_error(self):
        for reply, status in ((answer("x", remote_host="https://ollama.com:443"), 200), ([], 200), ({}, 404), ({}, 500)):
            with self.subTest(status=status, reply=str(reply)[:20]), FakeOllama(reply, status) as server:
                with self.assertRaises(TransportError):
                    OllamaTransport("tiny", port=server.port).warm_up({"instructions": "Rules", "goal": ""})

    def test_the_limit_leaves_room_for_the_slowest_start_seen(self):
        self.assertGreaterEqual(OllamaTransport("tiny").attempt_timeout, 2 * (43 + 121))

    def test_the_user_is_told_while_arc_waits_and_not_after(self):
        def slow(handler):
            time.sleep(0.35)
            data = json.dumps(answer("{}")).encode()
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)

        for reply, least in ((slow, 2), (answer("{}"), 0)):
            told = []
            with FakeOllama(reply) as server, mock.patch.multiple(OllamaTransport, FIRST_NOTE_SECONDS=0.1, NOTE_SECONDS=0.1):
                transport = OllamaTransport("tiny", port=server.port)
                transport.on_wait = told.append
                self.assertEqual(transport.send({"user_goal": "x"}), "{}")
                self.assertTrue(all("first answer" in line for line in told[:1]))
                if least:
                    first = len(told)
                    transport.send({"user_goal": "x"})
                    self.assertEqual(told[first], "Waiting for tiny:latest.")
                count = len(told)
                time.sleep(0.25)
            self.assertEqual(len(told), count)
            self.assertGreaterEqual(count, least)
            self.assertEqual(bool(count), bool(least))
        self.assertEqual(told, [])

    def test_a_slow_answer_says_what_to_do(self):
        with FakeOllama(lambda handler: time.sleep(1)) as server:
            with self.assertRaisesRegex(TransportTimeoutError, "tiny:latest did not answer within .*smaller model"):
                ask(server, timeout=0.3)

    def test_a_session_warms_the_model_up_and_survives_a_failure(self):
        for failure in (None, TransportError("no")):
            warmed, texts, told = threading.Event(), [], []

            def warm_up(transport, question):
                texts.append((transport.model, question))
                warmed.set()
                if failure:
                    raise failure

            for model, expected in ((None, False), ("tiny", True)):
                warmed.clear()
                with mock.patch.object(OllamaTransport, "warm_up", warm_up), mock.patch("arc.offer_default_folders"):
                    session = arc.Session(mock.Mock(), local_model=model)
                    session.start(told.append)
                    self.assertEqual(warmed.wait(2 if expected else 0.2), expected)
            self.assertEqual(texts, [("tiny", session._planner().question())])
            session.engine.reasoner.transport.on_wait("still waiting")
            self.assertEqual(told, ["still waiting"])


class TestModelName(unittest.TestCase):

    def test_names_that_are_used(self):
        for typed, used in (("qwen3", "qwen3:latest"), (" qwen3:4b ", "qwen3:4b"), ("me/my-model:v1.2", "me/my-model:v1.2"),
                            ("qwen3:local", "qwen3:latest"), ("cloudy:4b", "cloudy:4b")):
            with self.subTest(typed):
                self.assertEqual(local_model_name(typed), used)

    def test_cloud_and_malformed_names_send_nothing(self):
        bad = ("gpt-oss:cloud", "gpt-oss:120b-cloud", "gpt-oss:120B-CLOUD", "a:b:local", "a:cloud:local", "", "  ",
               "a b", "a\nb", "../x", "a/../b", "/a", "a:", "http://x/y", "host:5000/a", "a?b", "é", "-a")
        with FakeOllama(answer(OPEN_NOTEPAD)) as server:
            for name in bad:
                with self.subTest(name), self.assertRaises(TransportError):
                    ask(server, model=name)
        self.assertEqual(server.requests, [])

    def test_there_is_no_default_model(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(LOCAL_MODEL_VARIABLE, None)
            with self.assertRaisesRegex(TransportError, LOCAL_MODEL_VARIABLE):
                local_model_name()
            os.environ[LOCAL_MODEL_VARIABLE] = "qwen3:4b"
            self.assertEqual(local_model_name(), "qwen3:4b")


class TestReplies(unittest.TestCase):

    def test_an_answer_from_another_computer_is_not_used(self):
        for extra in ({"remote_host": "https://ollama.com:443"}, {"remote_model": "gpt-oss:120b"}):
            with self.subTest(extra), FakeOllama(answer(OPEN_NOTEPAD, **extra)) as server:
                with self.assertRaisesRegex(TransportError, "another computer"):
                    ask(server)

    def test_replies_without_a_finished_answer(self):
        bad = (b"", b"not json", b"\xff\xfe", b"[" * 60000, [], None, "text", {}, {"error": "x"},
               answer("{}", done=False), answer("{}", done="true"), answer("{", done_reason="length"),
               answer("{}", done_reason=None), answer(""), answer("  "), answer("x", message=None),
               answer("x", message=[]), answer("x", message={"content": {"a": 1}}))
        for reply in bad:
            with self.subTest(repr(reply)[:60]), FakeOllama(reply) as server:
                with self.assertRaises(TransportError):
                    ask(server)

    def test_odd_token_counts_do_not_matter(self):
        with FakeOllama(answer("{}", eval_count="many", prompt_eval_count=True)) as server:
            text, transport = ask(server)
        self.assertEqual(text, "{}")
        self.assertIsNone(transport.get_last_telemetry()["token_usage"]["total_tokens"])

    def test_errors_say_what_to_do(self):
        for status, words in ((404, "ollama list"), (400, "0.18"), (500, "500")):
            with self.subTest(status), FakeOllama({"error": "SERVER TEXT"}, status) as server:
                with self.assertRaisesRegex(TransportError, words) as caught:
                    ask(server)
                self.assertNotIn("SERVER TEXT", str(caught.exception))
                self.assertEqual(len(server.requests), 1)

    def test_ollama_is_not_running(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        with self.assertRaises(TransportConnectionError):
            OllamaTransport("tiny", port=port).send({"user_goal": "x"})

    def test_too_much_data(self):
        with FakeOllama(answer("x" * MAX_PAYLOAD_BYTES)) as server:
            with self.assertRaises(TransportPayloadLimitError):
                ask(server)
        with FakeOllama(answer("{}")) as server:
            with self.assertRaises(TransportPayloadLimitError):
                ask(server, {"user_goal": "x" * MAX_PAYLOAD_BYTES})
        self.assertEqual(server.requests, [])

    def test_a_reply_that_never_ends_stops_at_the_deadline(self):
        def trickle(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
            for _ in range(100):
                handler.wfile.write(b"X-Wait: 1\r\n")
                handler.wfile.flush()
                time.sleep(0.05)

        for reply in (trickle, lambda handler: time.sleep(1.5)):
            with self.subTest(reply), FakeOllama(reply) as server:
                start = time.monotonic()
                with self.assertRaises(TransportTimeoutError):
                    ask(server, timeout=0.4)
                self.assertLess(time.monotonic() - start, 1.4)


class TestSameChecksAsGemini(unittest.TestCase):

    def propose(self, content):
        with FakeOllama(answer(content)) as server:
            reasoner = GeminiReasoner(transport=OllamaTransport("tiny", port=server.port))
            return reasoner.propose(ReasoningRequest(raw_command="get me ready to write", context=None))

    def test_the_parser_judges_the_answer(self):
        self.assertEqual(self.propose(OPEN_NOTEPAD).status, ProposalStatus.PROPOSED)
        hostile = ({"status": "PROPOSED", "intents": [{"goal": "RUN_SHELL", "entities": {"command": "del *"}}]},
                   dict(OPEN_NOTEPAD, approved=True),
                   {"status": "PROPOSED", "intents": OPEN_NOTEPAD["intents"] * 50}, "Sure! Opening it now.")
        for content in hostile:
            with self.subTest(str(content)[:50]):
                proposal = self.propose(content)
                self.assertEqual((proposal.status, list(proposal.proposed_intents or [])), (ProposalStatus.INVALID, []))

    def test_a_suggested_step_needs_the_users_yes(self):
        requests = []

        class SaysNo(PlanApprover):
            def decide(self, request):
                requests.append(request)
                return ApprovalDecision.DENIED

        executor = mock.MagicMock()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(os.path.realpath(folder), "notes.txt")
            open(path, "w").close()
            reply = {"status": "PROPOSED", "intents": [{"goal": "OPEN_FILE", "entities": {"path_ref": path}}]}
            with FakeOllama(answer(reply)) as server:
                engine = ArcEngine(reasoner=GeminiReasoner(transport=OllamaTransport("tiny", port=server.port)),
                                   executor=executor, plan_approver=SaysNo())
                engine.state = ArcEngine.STATE_ACTIVE
                self.assertTrue(engine.is_live_mode)
                engine.process_command("prepare my writing desk")
        self.assertEqual(len(server.requests), 1)
        self.assertEqual([r.exact_open for r in requests], [False])  # so ConsoleApprover asks too
        self.assertEqual(executor.method_calls, [])

    def test_a_failed_request_is_a_failed_command(self):
        with FakeOllama({}, 500) as server:
            engine = ArcEngine(reasoner=GeminiReasoner(transport=OllamaTransport("tiny", port=server.port)))
            engine.state = ArcEngine.STATE_ACTIVE
            result = engine.process_command_to_result("prepare my writing desk")
        self.assertEqual((result.success, result.status), (False, ExecutionStatus.FAILED))
        self.assertEqual(len(server.requests), 1)


class TestCommandLine(unittest.TestCase):

    def start(self, *flags, model="qwen3:4b"):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {LOCAL_MODEL_VARIABLE: model}), mock.patch("sys.argv", ["arc.py", *flags]), \
             mock.patch("builtins.input", side_effect=EOFError), mock.patch("arc.offer_default_folders"), \
             mock.patch("arc.build_engine", wraps=arc.build_engine) as build, contextlib.redirect_stdout(out):
            arc.main()
        return out.getvalue(), build

    def test_local_uses_the_local_model(self):
        text, build = self.start("--local")
        self.assertIn("qwen3:4b, which Ollama runs on this computer", text)
        self.assertNotIn("No external network requests", text)
        engine = arc.build_engine(*build.call_args.args)
        self.assertIs(type(engine.reasoner.transport), OllamaTransport)

    def test_without_the_flag_nothing_changes(self):
        text, build = self.start()
        self.assertIn(arc.OFFLINE_DISCLOSURE, text)
        self.assertFalse(arc.build_engine(*build.call_args.args).is_live_mode)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "not-a-real-key"}):
            text, build = self.start("--live")
        self.assertIn(arc.LIVE_DISCLOSURE, text)
        self.assertIs(type(arc.build_engine(*build.call_args.args).reasoner.transport), GeminiHttpTransport)

    def test_a_bad_choice_starts_nothing(self):
        for flags, model in ((("--local", "--live"), "qwen3:4b"), (("--local",), ""), (("--local",), "x:cloud")):
            with self.subTest(flags=flags, model=model):
                text, build = self.start(*flags, model=model)
                build.assert_not_called()
                self.assertNotIn("ARC is ready", text)


class TestEval(unittest.TestCase):

    def test_the_eval_uses_the_same_transport(self):
        args = mock.Mock(provider="ollama", model="qwen3:4b", env_file=None)
        transport, model, host = run_planner_eval._live_transport(args)
        self.assertIs(type(transport._inner), OllamaTransport)
        self.assertEqual((model, host), ("qwen3:4b", "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()
