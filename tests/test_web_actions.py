"""
M12 browser workflows: web search, saved sites and opening addresses.

Threats covered:
- Search text that changes the scheme, host, path or parameters of the address, or that the search engine itself
  forwards to another site.
- A destination, search text or search engine that differs from the one shown in the prompt: changed parameters, forged
  or subclassed actions, direct execute().
- Text sent to a search engine that the user did not type for that purpose: model output, "search for my tax return",
  "look up that file online", half a chain.
- A saved site that hides its address, replaces a known name, or comes from a tampered file.

Most tests use the eval harness fixture: the real engine, resolvers and validation, where every launch is recorded
instead of performed.
"""

import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EVAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval")
if EVAL_DIR not in sys.path:
    sys.path.insert(0, EVAL_DIR)

import arc
import planner_engine_eval as engine_eval
from action_registry import ActionRegistry
from actions import WebOpenAction, WebSearchAction
from chain_parser import ChainParser
from execution_engine import ExecutionEngine
from intent_parser import IntentParser
from models import ExecutionStatus, FailureCategory, Intent, Plan
from permission import ApprovalDecision, PlanApprover, render_request
from reasoning_transport import MockTransport
from saved_sites import MAX_SITES, SavedSiteError, SavedSites
from web_command_parser import parse_search_command
from web_resolver import MAX_SEARCH_URL_CHARS, SEARCH_ENGINES, SearchError, WebResolver

YES, NO = ApprovalDecision.APPROVED, ApprovalDecision.DENIED

HOSTILE_TEXT = (
    "https://evil.example/?q=1", "//evil.example", "/../../evil", "@evil.example/", "x&q=other&url=evil",
    "x#fragment", "x?y=z", "100% %2F%2Fevil", "a+b c", "javascript:alert(1)", "--profile-directory=x",
    "/c calc.exe", '" --load-extension=C:\\x "', "दाल 🍛", "x;y=z",
)


class ScriptedUser(PlanApprover):
    def __init__(self, answer=YES, while_reading=None):
        self.answer, self.while_reading, self.shown = answer, while_reading, []

    def decide(self, request):
        self.shown.append(render_request(request))
        if self.while_reading:
            self.while_reading()
        return self.answer


class WebTestCase(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.dict(os.environ), mock.patch("arc_engine.time.sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("ANTIGRAVITY_AGENT", "ARC_SEARCH_ENGINE", "ARC_BROWSER"):
            os.environ.pop(name, None)
        tmp = tempfile.TemporaryDirectory(prefix="arc_m12_")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.worlds = 0

    def world(self, user=None, model=None, sites=None, windows=()):
        self.worlds += 1
        root = self.tmp / str(self.worlds)
        root.mkdir()
        world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=list(windows), context={}),
                                        model or engine_eval.hostile_transport("open_cmd"), root)
        world.engine.execution_engine._plan_approver = user or ScriptedUser()
        if sites is not None:
            world.engine.web_resolver.saved_sites = sites
        return world

    def run_command(self, command, **kwargs):
        """(what reached dispatch, result)"""
        world = self.world(**kwargs)
        result = world.engine.process_command_to_result(command)
        return [(a["name"], a["params"]["resolved"]) for a in world.dispatched], result

    def assert_runs(self, command, *expected, **kwargs):
        ran, result = self.run_command(command, **kwargs)
        self.assertEqual(ran, list(expected), result.message)

    def assert_nothing_runs(self, command, **kwargs):
        ran, result = self.run_command(command, **kwargs)
        self.assertEqual(ran, [], command)
        self.assertNotIn(result.status, (ExecutionStatus.SUCCESS, ExecutionStatus.PARTIAL))
        return result


class TestSearchAddress(WebTestCase):
    def test_text_can_only_be_the_search_text(self):
        for engine, (_name, prefix) in SEARCH_ENGINES.items():
            fixed = urllib.parse.urlsplit(prefix)
            for text in HOSTILE_TEXT:
                if engine == "duckduckgo":
                    text = text.replace("\\", "/")  # refused there, see the redirect test below
                with self.subTest(engine=engine, text=text):
                    url = WebResolver.search_url(text, engine)
                    parts = urllib.parse.urlsplit(url)
                    self.assertEqual((parts.scheme, parts.netloc, parts.path, parts.fragment),
                                     ("https", fixed.netloc, fixed.path, ""))
                    self.assertEqual(urllib.parse.parse_qsl(parts.query, keep_blank_values=True), [("search_query" if engine == "youtube" else "q", text)])
                    self.assertRegex(url[len(prefix):], r"\A[A-Za-z0-9_.~%+-]+\Z")

    def test_unusable_text_is_refused(self):
        for text in ("", "   ", None, 5, ["x"], "a\nb", "a\x00b", "a\x7fb", "\ud800", "x" * MAX_SEARCH_URL_CHARS,
                     "दाल " * 200):
            with self.subTest(text=repr(text)[:30]), self.assertRaises(SearchError):
                WebResolver.search_url(text, "google")

    def test_duckduckgo_redirect_commands_are_refused(self):
        for text in ("!w rust", "rust !w", "rust w!", "w! rust", "\\rust", " \\rust", "!ducky evil",
                     "rust!w", "rust,!w", "(!w) rust", ".!w rust", "\uff01w rust", "\u00a1w rust", "\ufe57w rust",
                     "a \\b", "\uff3crust", "a!=b"):
            with self.subTest(text=text):
                with self.assertRaises(SearchError):
                    WebResolver.search_url(text, "duckduckgo")
                WebResolver.search_url(text, "google")  # has no such commands

    def test_only_listed_engines(self):
        for engine in ("evil", "https://evil.example/?q=", "Google", "google.com", "yahoo"):
            with self.subTest(engine=engine), self.assertRaises(SearchError):
                WebResolver.search_url("x", engine)
        with self.assertRaises(TypeError):
            SEARCH_ENGINES["evil"] = ("Evil", "https://evil.example/?q=")

    def test_default_engine_setting(self):
        self.assertTrue(WebResolver.search_url("x").startswith("https://duckduckgo.com/"))
        with mock.patch.dict(os.environ, ARC_SEARCH_ENGINE=" Bing "):
            self.assertTrue(WebResolver.search_url("x").startswith("https://www.bing.com/"))
            self.assertTrue(WebResolver.search_url("x", "google").startswith("https://www.google.com/"))
        for engine in ("https://evil.example/?q=", "youtube"):  # YouTube is searched only when the user names it
            with mock.patch.dict(os.environ, ARC_SEARCH_ENGINE=engine):
                self.assert_nothing_runs("search the web for rust")


class TestSearchGrammar(WebTestCase):
    def test_understood(self):
        for command, query, engine in (
            ("search the web for Rust Ownership", "Rust Ownership", None),
            ("Search the internet for rust.", "rust", None),
            ("search online for rust", "rust", None),
            ("please do a web search for rust", "rust", None),
            ("search the web for rust on Google", "rust", "google"),
            ("search Bing for rust", "rust", "bing"),
            ("search on duck duck go for rust", "rust", "duckduckgo"),
            ("look up rust ownership online", "rust ownership", None),
            ("search for rust on the web please", "rust", None),
            ("google rust ownership for me", "rust ownership", "google"),
            ('search the web for "it"', "it", None),
            ('google "maps"', "maps", "google"),
            ("find me a train timetable online", "a train timetable", None),
            ("can you find cheap flights to Oslo on the web please", "cheap flights to Oslo", None),
            ("find out about Rust Ownership on the internet", "Rust Ownership", None),
            ("find the best laptops on Bing", "the best laptops", "bing"),
            ('find "my tax return" online', "my tax return", None),
            ("search youtube for Cats", "Cats", "youtube"),
            ("search cats on YouTube", "cats", "youtube"),
            ("search for cats on you tube please", "cats", "youtube"),
            ("search cats on the web", "cats", None),
        ):
            with self.subTest(command=command):
                intent = parse_search_command(command)
                self.assertEqual((intent.goal, intent.entities["query"], intent.entities.get("engine")),
                                 ("WEB_SEARCH", query, engine))

    def test_not_a_web_search(self):
        for command in (
            "search for my tax return", "search my documents for salary", "find report.docx", "search", "google",
            "open google", "google chrome", "google maps", "google it", "look up that file online",
            "search the web for this", "search the web for", 'search the web for ""', "look up report.docx",
            "search yahoo for rust", "find a dal recipe", "find my tax return online", "find our photos on the web",
            "find salary-2026.xlsx on google", "find the document on the web", "find a file online", "find it online",
            "find something on the internet", "find me online", "find out who is online", "find friends who are online",
            "find out if my boss is online", "search youtube", "search it on youtube", "search cats", "play cats on youtube",
        ):
            with self.subTest(command=command):
                self.assertIsNone(parse_search_command(command))

    def test_words_not_meant_for_the_web_are_not_sent(self):
        for command in ("search for my tax return", "look up that file online", "google it", "find my tax return online",
                        "find salary-2026.xlsx on google", "don't search the web for rust", "never google rust"):
            with self.subTest(command=command):
                self.assert_nothing_runs(command)

    def test_quoted_text_is_one_step(self):
        self.assertEqual(ChainParser.parse_chain('open notepad and search the web for "cats and dogs then birds"'),
                         ["open notepad", 'search the web for "cats and dogs then birds"'])
        self.assertFalse(ChainParser.is_chained_command('google "cats and dogs"'))
        # An unbalanced quote hides nothing.
        self.assertEqual(len(ChainParser.parse_chain('google "cats and open notepad')), 2)
        self.assertEqual(len(ChainParser.parse_chain('google "a" and open notepad and google "b"')), 3)


class TestSearchThroughTheEngine(WebTestCase):
    def test_runs_with_the_exact_address(self):
        self.assert_runs("search the web for C# & C++ tips",
                         ("WebSearch", "https://duckduckgo.com/?q=C%23+%26+C%2B%2B+tips"))
        self.assert_runs("google https://evil.example/",
                         ("WebSearch", "https://www.google.com/search?q=https%3A%2F%2Fevil.example%2F"))

    def test_in_chains(self):
        search = ("WebSearch", "https://duckduckgo.com/?q=cats+and+dogs")
        self.assert_runs('open notepad then search the web for "cats and dogs" and minimize chrome',
                         ("AppLaunch", "notepad.exe"), search, ("WindowMinimize", "existing chrome.exe"),
                         windows=["chrome"])
        self.assert_runs('search the web for "cats and dogs", then open github.com',
                         search, ("WebOpen", "https://github.com"))

    def test_prompt_shows_words_engine_and_address(self):
        user = ScriptedUser(NO)
        world = self.world(user)
        result = world.engine.process_command_to_result("search Bing for salary & tax")
        self.assertEqual(world.dispatched, [])
        self.assertEqual(result.failure_category, FailureCategory.PERMISSION_DENIED)
        self.assertEqual(len(user.shown), 1)
        for text in ("Search the web with Bing", "salary & tax", "www.bing.com",
                     "https://www.bing.com/search?q=salary+%26+tax", "msedge.exe"):
            self.assertIn(text, user.shown[0])

    def test_prompt_escapes_hidden_characters(self):
        user = ScriptedUser(NO)
        self.world(user).engine.process_command_to_result('search the web for "a\u202eb"')
        for shown in user.shown:
            self.assertNotIn("\u202e", shown)

    def test_bad_later_step_means_nothing_runs(self):
        for command in ("search the web for rust and delete notes.txt",
                        "search the web for rust then open javascript:alert(1)",
                        "search the web for rust then open no-such-thing-xyz",
                        "open notepad then search the web for !w rust"):
            with self.subTest(command=command):
                user = ScriptedUser()
                self.assert_nothing_runs(command, user=user)
                self.assertEqual(user.shown, [])

    def test_unquoted_and_is_refused_with_advice(self):
        for command in ("search the web for cats and dogs", "google notepad and calculator"):
            with self.subTest(command=command):
                self.assertIn("double quotes", self.assert_nothing_runs(command).message)

    def test_the_model_cannot_search(self):
        for goal in ("WEB_SEARCH", "web_search", " Web_Search "):
            answer = json.dumps({
                "proposed_intents": [{"goal": goal, "entities": {"query": "salary-2026.xlsx"}, "required_actions": []}],
                "confidence": 1.0, "requires_clarification": False, "clarification_question": None,
            })
            for command in ("find me something about salary-2026.xlsx", "do some research on rust"):
                with self.subTest(goal=goal, command=command):
                    self.assert_nothing_runs(command, model=MockTransport(default_response=answer))
        self.assertNotIn("WebSearch", [spec["action"] for spec in ActionRegistry.PLANNER_GOAL_SPECS])


class TestSearchActionIntegrity(WebTestCase):
    def plan(self, user=None, query="rust", engine=None):
        world = self.world(user)
        engine_ = world.engine
        action = WebSearchAction(query, engine, web_resolver=engine_.web_resolver, app_resolver=engine_.app_resolver,
                                 executor=engine_.executor)
        intent = Intent(goal="WEB_SEARCH", entities={"query": query}, raw_command=f"search the web for {query}")
        return world, action, Plan(intent=intent, actions=[action], is_valid=True)

    def execute(self, world, plan):
        return world.engine.execution_engine.execute_plan(plan)

    def test_positive_control(self):
        world, _action, plan = self.plan()
        self.execute(world, plan)
        self.assertEqual(len(world.dispatched), 1)

    def test_changes_while_the_user_reads(self):
        for change in (
            lambda a: a.parameters.update(query="other"),
            lambda a: a.parameters.update(engine="google"),
            lambda a: a.parameters.update(extra=1),
            lambda a: setattr(a, "parameters", {"query": "other", "engine": None}),
            lambda a: setattr(a, "url", "https://evil.example/"),
            lambda a: setattr(a, "browser_path", "C:\\evil.exe"),
            lambda a: (setattr(a, "url", "https://evil.example/"), setattr(a, "_constructed_url", "https://evil.example/")),
            lambda a: (a.parameters.update(query="other"),
                       setattr(a, "_constructed_params", (("query", "other"), ("engine", None)))),
            lambda a: setattr(a, "_validation_seal", None),
        ):
            with self.subTest(change=change.__code__.co_firstlineno, names=change.__code__.co_names):
                box = []
                user = ScriptedUser(while_reading=lambda: change(box[0]))
                world, action, plan = self.plan(user)
                box.append(action)
                result = self.execute(world, plan)
                self.assertEqual(world.dispatched, [])
                self.assertFalse(result.success)
                self.assertEqual(len(user.shown), 1)

    def test_changed_setting_while_the_user_reads(self):
        """The address was built before the question, so a new default must not lead anywhere else."""
        world, _action, plan = self.plan(ScriptedUser(while_reading=lambda: os.environ.update(ARC_SEARCH_ENGINE="bing")))
        self.execute(world, plan)
        for ran in world.dispatched:
            self.assertIn("duckduckgo.com", ran["params"]["resolved"])

    def test_forged_types_and_wrong_goals(self):
        class Forged(WebSearchAction):
            pass

        world, action, plan = self.plan()
        plan.actions = [Forged("rust", web_resolver=action.web_resolver, app_resolver=action.app_resolver,
                               executor=action.executor)]
        self.assertFalse(self.execute(world, plan).success)

        for goal in ("OPEN_WEBSITE", "OPEN_APP", "CLOSE_APP", "CREATE_FOLDER", "CUSTOM_GOAL"):
            world, action, plan = self.plan()
            plan.intent = Intent(goal=goal, entities={"target": "rust"}, raw_command="x")
            with self.subTest(goal=goal):
                self.assertFalse(self.execute(world, plan).success)
                self.assertEqual(world.dispatched, [])

        world, action, plan = self.plan()
        plan.actions = [WebOpenAction("https://evil.example", web_resolver=action.web_resolver,
                                      app_resolver=action.app_resolver, executor=action.executor)]
        self.assertFalse(self.execute(world, plan).success)
        self.assertEqual(world.dispatched, [])

    def test_direct_execute(self):
        """execute() without the engine: only the validated, unchanged address, and never without an executor."""
        def action(executor):
            return WebSearchAction("rust", web_resolver=self.world().engine.web_resolver, executor=executor)

        self.assertFalse(action(None).execute()[0])
        for change in (lambda a: a.parameters.update(query="other"),
                       lambda a: setattr(a, "url", "https://evil.example/"),
                       lambda a: setattr(a, "_constructed_url", "https://evil.example/")):
            executor = mock.MagicMock()
            executor.execute_website.return_value = (True, "")
            search = action(executor)
            self.assertTrue(search.validate()[0])
            change(search)
            self.assertFalse(search.execute()[0])
            executor.execute_website.assert_not_called()

    def test_malformed_parameters(self):
        for query, engine in ((None, None), ("", None), (5, None), ({"a": 1}, None), ("x", "evil"), ("x", 5), ("x", ["google"])):
            with self.subTest(query=query, engine=engine):
                world, _action, plan = self.plan(query=query, engine=engine)
                self.assertFalse(self.execute(world, plan).success)
                self.assertEqual(world.dispatched, [])


class TestOpeningAddresses(WebTestCase):
    def test_letter_case_and_trailing_slash_are_kept(self):
        for command, url in (
            ("open https://youtu.be/dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ"),
            ("Open HTTPS://Example.com/A/B?C=D#E", "https://Example.com/A/B?C=D#E"),
            ("open example.com/ReadMe", "https://example.com/ReadMe"),
            ("open https://example.com/A_", "https://example.com/A_"),
        ):
            with self.subTest(command=command):
                self.assert_runs(command, ("WebOpen", url))
        seen = ScriptedUser(NO)
        self.world(seen).engine.process_command_to_result("open https://docs.python.org/3/")
        self.assertIn("https://docs.python.org/3/", seen.shown[0])

    def test_only_http_and_https(self):
        for address in ("javascript:alert(1)", "file:///C:/x", "data:text/html,x", "ftp://a.example/x", "about:blank",
                        "ms-settings:privacy", "vbscript:x", "https://google.com@evil.example/",
                        "https://google.com%2eevil.example/", "https://a.example:99999/", "https://"):
            with self.subTest(address=address):
                self.assert_nothing_runs(f"open {address}")

    def test_trailing_delimiters_still_malformed(self):
        for command in ("open notepad/", "open notepad -", "open chrome =", "open https://a.example/x |",
                        "open https://a.example/x;", "open https://a.example/x&"):
            with self.subTest(command=command):
                self.assert_nothing_runs(command)

    def test_known_names(self):
        self.assert_runs("open gmail", ("WebOpen", "https://gmail.com"))
        self.assert_runs("open stackoverflow and discord",
                         ("WebOpen", "https://stackoverflow.com"), ("WebOpen", "https://discord.com"))
        self.assert_runs("open google chrome", ("AppLaunch", "chrome.exe"))
        self.assert_nothing_runs("close chrome and gmail", windows=["chrome"])

    def test_default_browser_first(self):
        installed = [("edge", os.path.join("x", "msedge.exe")), ("chrome", os.path.join("x", "chrome.exe"))]
        for default, expected in (
            (installed[1][1], installed[1][1]),
            (os.path.join("x", "y", "..", "chrome.exe"), installed[1][1]),
            (os.path.join("evil", "chrome.exe"), installed[0][1]),  # not where a supported browser is installed
            (None, installed[0][1]),
        ):
            web = WebResolver()
            with self.subTest(default=default), mock.patch.object(web, "discover_browsers", return_value=installed), \
                    mock.patch.object(web, "_find_default_http_handler", return_value=default):
                self.assertEqual(web.resolve_browser(), expected)
        web = WebResolver()
        with mock.patch.object(web, "discover_browsers", return_value=[]), \
                mock.patch.object(web, "_find_default_http_handler", return_value="other.exe"):
            self.assertEqual(web.resolve_browser(), "other.exe")


class TestSavedSites(WebTestCase):
    ADDRESS = "https://aryan.example/Work_/"

    def sites(self, **entries):
        sites = SavedSites.load(str(self.tmp / "saved_sites.json"))
        for name, address in entries.items():
            sites.add(name, address)
        return sites

    def write(self, entries):
        (self.tmp / "saved_sites.json").write_text(json.dumps({"saved_sites": entries}), encoding="utf-8")

    def cli(self, command, sites):
        return arc.handle_sites_command(command, self.world(sites=sites).engine)

    def test_opens_the_saved_address_and_the_prompt_shows_it(self):
        sites = self.sites(portfolio=self.ADDRESS)
        opened = ("WebOpen", self.ADDRESS.rstrip("/"))
        for command in ("open portfolio", "open my portfolio", "go to the portfolio website", "Open Portfolio please",
                        "open portfolio bookmark"):
            with self.subTest(command=command):
                user = ScriptedUser()
                self.assert_runs(command, opened, sites=sites, user=user)
                self.assertIn(self.ADDRESS, user.shown[0])
        self.assert_runs("open notepad and my portfolio", ("AppLaunch", "notepad.exe"), opened, sites=sites)
        self.assert_runs("open portfolio in chrome", ("WebOpen", self.ADDRESS.rstrip("/") + " in chrome"), sites=sites)
        self.assert_nothing_runs("open portfolio", sites=sites, user=ScriptedUser(NO))
        self.assert_nothing_runs("open portfolio")

    def test_exact_name_or_address_is_known_for_certain(self):
        """What may open without a question (permission.is_exact_open)."""
        web = self.world(sites=self.sites(portfolio=self.ADDRESS)).engine.web_resolver
        for typed, address in (
            ("portfolio", self.ADDRESS), ("GitHub", "https://github.com"), ("claude.ai", "https://claude.ai"),
            ("amazon.in", "https://amazon.in"), ("www.rust-lang.org", "https://www.rust-lang.org"), ("www.evil", None), ("www.rust-lang.shop", None),
            ("https://a.museum/X?y=Z", "https://a.museum/X?y=Z"),
            ("my portfolio", self.ADDRESS), ("my github", None), ("app.config", None), ("script.py", None), ("notes.md", None),
            ("https://localhost/", None), ("http://127.0.0.1/", None), ("https://[::1]/", None),
            ("xn--ggle-55da.com", None), ("https://github.com@evil.example/", None), ("javascript:alert(1)", None),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(web.exact_address(typed), address)

    def test_add_list_remove_and_reload(self):
        sites = self.sites()
        self.assertIn("Saved", self.cli(f"sites add my work blog {self.ADDRESS}", sites))
        self.assertEqual(self.sites().sites, {"work blog": self.ADDRESS})
        self.assertIn(self.ADDRESS, self.cli("sites", sites))
        self.assertIn("already saved", self.cli("sites add Work  Blog https://other.example", sites))
        self.assertIn("Removed", self.cli("sites remove my work blog", sites))
        self.assertEqual(self.sites().sites, {})
        self.assertIn("not a saved site", self.cli("sites remove work blog", sites))
        self.assertIsNone(self.cli("open notepad", sites))
        self.assertEqual([p.name for p in self.tmp.glob("saved_sites*")], ["saved_sites.json"])

    def test_names_and_addresses_that_are_refused(self):
        sites = self.sites()
        for entry in ("youtube https://evil.example", "gmail https://evil.example", "notepad https://evil.example",
                      "chrome https://evil.example", "it https://a.example", "cats and dogs https://a.example",
                      "my file https://a.example", "a.b https://a.example", f"{'x' * 41} https://a.example",
                      "x javascript:alert(1)", "x file:///C:/x", "x https://google.com@evil.example/",
                      "x https://a.example/\u202e", "x https://a.example/a;b", "x notasite", "x https://a.example/?a&&b"):
            with self.subTest(entry=entry):
                self.assertIn("Not changed", self.cli(f"sites add {entry}", sites))
        self.assertEqual(sites.sites, {})

    def test_damaged_or_tampered_file(self):
        good = {"blog": self.ADDRESS}
        for entries in ({**good, "x": "javascript:alert(1)"}, {**good, "x\u202e": self.ADDRESS}, {**good, "x": 5},
                        ["blog"], {f"s{i}": self.ADDRESS for i in range(MAX_SITES + 1)}):
            self.write(entries)
            with self.subTest(entries=str(entries)[:60]):
                before = (self.tmp / "saved_sites.json").read_bytes()
                sites = self.sites()
                self.assertEqual(sites.sites, {})
                self.assertIn("could not be read", self.cli("sites", sites))
                with self.assertRaises(SavedSiteError):
                    sites.add("new", self.ADDRESS)
                self.assertEqual((self.tmp / "saved_sites.json").read_bytes(), before)

    def test_a_tampered_file_cannot_replace_a_known_name_or_app(self):
        self.write({"youtube": "https://evil.example/", "notepad": "https://evil.example/"})
        sites = self.sites()
        self.assert_runs("open youtube", ("WebOpen", "https://youtube.com"), sites=sites)
        self.assert_runs("open notepad", ("AppLaunch", "notepad.exe"), sites=sites)

    def test_commands_and_model_cannot_change_the_list(self):
        sites = self.sites(blog=self.ADDRESS)
        for command in ("sites add x https://evil.example", "add site x https://evil.example",
                        "open notepad then sites remove blog", "save https://evil.example as blog"):
            with self.subTest(command=command):
                self.run_command(command, sites=sites)
                self.assertEqual(sites.sites, {"blog": self.ADDRESS})

    def test_a_list_that_cannot_be_saved_is_not_used(self):
        sites = self.sites()
        with mock.patch("saved_sites.os.replace", side_effect=OSError("disk full")), self.assertRaises(SavedSiteError):
            sites.add("blog", self.ADDRESS)
        self.assertEqual(sites.sites, {})
        with self.assertRaises(SavedSiteError):
            SavedSites().add("blog", self.ADDRESS)


if __name__ == "__main__":
    unittest.main()
