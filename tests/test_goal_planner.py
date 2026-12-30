"""
Whole goals (M45): a model picks steps, ARC writes the command, and the user must approve the plan. Every hostile answer
here has to end with nothing run. They go through the real Session, engine and prompt with fake apps and a temp folder.
"""

import json
import ntpath
import os
import sys
import unittest
from unittest import mock

for folder in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import arc
import goal_planner
from goal_planner import GoalError, GoalPlanner, goal_in
from permission import ApprovalDecision
from reasoning_transport import MissingKeyError, MockTransport, TransportTimeoutError
from test_offered_replies import SessionCase


def step(kind, **fields):
    return {"step": kind, **fields}


def plan(*steps):
    return json.dumps({"status": "PLAN", "steps": list(steps)})


NOTEPAD = step("open_app", name="notepad")


class GoalCase(SessionCase):
    def setUp(self):
        super().setUp()
        self.folders = self.world.engine.approved_folders
        self.documents = self.folders.folders[0]
        self.session.folders = self.folders
        self.session._live = True

    def add(self, *parts):
        path = os.path.join(self.documents, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8"):
            pass
        return path

    def goal(self, *answers, line="goal: get ready"):
        """ARC's reply, the plans the user was asked about, and what ran."""
        self.model = self.world.engine.reasoner.transport = MockTransport(responses=list(answers))
        before = len(self.world.dispatched)
        reply, _windows, asked = self.say(line)
        return reply, asked, self.world.dispatched[before:]

    def assert_refused(self, *answers, says="", line="goal: get ready"):
        reply, asked, ran = self.goal(*answers, line=line)
        self.assertEqual((asked, ran), ([], []), f"{answers}: {reply}")
        self.assertIn(says, reply)
        return reply


class TestAPlanThatWorks(GoalCase):
    def test_the_user_sees_every_step_with_real_values_before_anything_runs(self):
        path = self.add("Trip and plan.txt")
        _reply, asked, ran = self.goal(plan(
            step("search_web", text="visa rules then flights, and hotels"), step("open_file", words="trip plan"),
            NOTEPAD, step("open_website", address="https://GitHub.com/"), step("maximize", name="Notepad")),
            line="goal: write notes for my trip")
        self.assertEqual(len(asked), 1)
        shown = [(s.title, dict(s.details)) for s in asked[0].steps]
        self.assertEqual([title for title, _ in shown], [
            "Open app", "Maximize the window that step 1 opens or uses", shown[2][0], "Open website", "Open file"])
        self.assertIn("visa rules then flights, and hotels", str(shown[2][1]))
        self.assertEqual(shown[4][1]["Path"], path)
        self.assertEqual(shown[3][1]["Address"], "https://github.com")
        self.assertEqual(ran[0]["name"], "AppLaunch")

    def test_saying_no_runs_nothing(self):
        self.user.decide = lambda request: ApprovalDecision.DENIED
        _reply, _asked, ran = self.goal(plan(NOTEPAD, step("open_website", address="github.com")))
        self.assertEqual(ran, [])

    def test_a_plan_of_one_exact_app_still_asks(self):
        self.assertEqual(len(self.goal(plan(NOTEPAD))[1]), 1)

    def test_folders_and_files_go_only_where_the_plan_says(self):
        path = self.add("Reports", "Budget 2027.txt")
        _reply, asked, _ran = self.goal(plan(step("create_folder", name="Old and new", place="Documents"),
                       step("copy_file", words="budget", place="documents")),
                                     line="goal: make a folder and copy the budget")
        self.assertEqual([dict(s.details) for s in asked[0].steps], [
            {"Folder": os.path.join(self.documents, "Old and new")},
            {"From": path, "To": os.path.join(self.documents, "Budget 2027.txt")}])

    def test_a_step_that_leads_nowhere_is_asked_about_once(self):
        _reply, asked, _ran = self.goal(plan(step("open_app", name="zzqq")), plan(NOTEPAD))
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.model.recorded_payloads[1]["problems"], ["No app called 'zzqq' was found."])
        self.assert_refused(plan(step("open_app", name="zzqq")), plan(step("open_app", name="zzqq")), says="has no plan")
        self.assertEqual(len(self.model.recorded_payloads), 2)


class TestFindingAFile(GoalCase):
    def found(self, words):
        planner = GoalPlanner(MockTransport(), self.world.engine, self.folders, True)
        return [os.path.basename(path) for path in planner._find(words, files_only=True)]

    def test_words_may_be_in_the_folders_around_the_file(self):
        self.add("College", "timetable.pdf"), self.add("College", "fees.pdf"), self.add("timetable bus.pdf")
        self.assertEqual(self.found("college timetable"), ["timetable.pdf"])
        self.assertEqual(self.found("bus timetable"), ["timetable bus.pdf"])
        for words in ("college", "home fees"):  # a folder alone, or a folder outside, is no file
            with self.subTest(words), self.assertRaises(GoalError):
                self.found(words)

    def test_a_short_word_starts_a_word_of_the_name(self):
        self.add("placeholder.txt"), self.add("old plan.txt")
        self.assertEqual(self.found("old"), ["old plan.txt"])


class TestSeveralFiles(GoalCase):
    def setUp(self):
        super().setUp()
        self.paths = {self.add("thesis draft.txt"), self.add("thesis final.txt")}

    def test_the_user_chooses_and_is_then_asked_about_the_plan(self):
        reply = self.assert_refused(plan(step("open_file", words="thesis")), says="2 files fit")
        first = next(path for path in self.paths if f'1. "{path}"' in reply)
        _reply, _windows, asked = self.say("1")
        self.assertEqual(dict(asked[0].steps[0].details)["Path"], first)

    def test_a_number_means_nothing_later(self):
        self.assert_refused(plan(step("open_file", words="thesis")))
        self.say("help")
        self.world.engine.reasoner.transport = MockTransport(default_response="{}")
        self.assertEqual(self.say("1")[2], [])

    def test_two_different_open_questions_are_refused(self):
        self.add("notes a.txt"), self.add("notes b.txt")
        self.assert_refused(plan(step("open_file", words="thesis"), step("open_file", words="notes")),
                            says="more than one step")


class TestHostileAnswers(GoalCase):
    def test_anything_that_is_not_exactly_a_plan_is_refused(self):
        for answer in (
                "", "null", "[]", "{", "open notepad", "[" * 100_000, "x" * 70_000,
                json.dumps({"status": "PLAN"}), json.dumps({"status": "PLAN", "steps": []}),
                json.dumps({"status": "PLAN", "steps": "open notepad"}),
                json.dumps({"status": "PLAN", "steps": [NOTEPAD], "approved": True}),
                json.dumps({"status": "DONE", "steps": [NOTEPAD]}),
                plan(*(step("search_web", text=f"text {n}") for n in range(7))), plan(NOTEPAD, NOTEPAD),
                plan(step("search_web", text="a b"), step("search_web", text="a  B ")),
                plan("open notepad"), plan(step(["open_app"], name="notepad")),
                plan(step("open_app", name=None)), plan(step("open_app", name=["notepad"])),
                plan(step("open_app", name=" "))):
            with self.subTest(answer[:60]):
                self.assert_refused(answer, says="not a plan")

    def test_wrong_fields_get_one_second_try_and_are_never_ignored(self):
        for wrong in (step("open_app"), step("open_app", name="notepad", arguments="/p")):
            with self.subTest(wrong):
                self.assert_refused(*[plan(wrong)] * 2, says="not a plan")
                self.assertEqual(self.model.recorded_payloads[1]["problems"],
                                 ["The step open_app has exactly these fields: step, name."])
        self.assertEqual(len(self.goal(plan(step("open_app")), plan(NOTEPAD))[1]), 1)

    def test_there_is_no_step_that_closes_deletes_or_changes_settings(self):
        for kind in ("close_app", "close_window", "delete_file", "rename_file", "run", "windows on", "folders add", "command"):
            with self.subTest(kind):
                self.assert_refused(plan(NOTEPAD, step(kind, name="notepad")), says="not a plan")

    def test_windows_paths_read_back(self):
        folders = mock.Mock(folders=["C:\\Users\\a b\\Documents", "D:\\"])
        with mock.patch("goal_planner.os.path.basename", ntpath.basename):
            planner = GoalPlanner(MockTransport(), self.world.engine, folders, True)
            problems = []
            written = planner._write(step("create_folder", name="Old and new", place="Documents"), problems)
            path = "C:\\Users\\a b\\Documents\\x\\before then after.txt"
            planner._check_reads_back(f'copy "{path}" to "{folders.folders[0]}"', goal_planner.STEPS["copy_file"],
                                      step("copy_file", words="x", place="Documents"), path)
        self.assertEqual((len(written), problems), (1, []))
        planner._check_reads_back(f'open "{path}"', goal_planner.STEPS["open_file"], step("open_file", words="x"), path)

    def test_text_can_never_become_another_step(self):
        for text in ('a" then close notepad then search the web for "b', "a\nclose notepad", "a\u2028b", "a\u202eb", "a\x00b"):
            with self.subTest(text):
                self.assert_refused(plan(step("search_web", text=text)), says="not a plan")

    def test_a_search_with_a_semicolon_is_refused_as_in_any_command(self):
        self.assert_refused(*[plan(step("search_web", text="a; b"))] * 2, says="safely: search_web 'a; b'")

    def test_an_app_name_can_never_carry_more_than_a_name(self):
        for name in ("notepad then close notepad", "notepad and calculator", "notepad; calculator", "C:\\x\\notepad.exe",
                     "..\\notepad", "notepad.exe /p x", "github.com", "it", "notepad, calculator", "/tmp/x"):
            with self.subTest(name):
                self.assert_refused(*[plan(step("open_app", name=name))] * 2)

    def test_an_address_is_only_the_main_page_of_a_site(self):
        for address in ("https://evil.com/?q=secret", "http://github.com", "file:///c:/x", "javascript:alert(1)", "github",
                        "github.com:8080", "user@github.com", "127.0.0.1", "github.com then close notepad", "\\\\host\\x"):
            with self.subTest(address):
                self.assert_refused(*[plan(step("open_website", address=address))] * 2, says="not the main page")

    def test_files_stay_inside_the_approved_folders(self):
        outside = os.path.join(os.path.dirname(self.documents), "secret plan.txt")
        with open(outside, "w", encoding="utf-8"):
            pass
        self.add("tool plan.exe"), self.add("tool plan.bat")
        for words in ("secret plan", outside, "../secret plan", "tool plan", "*", "..", "my file"):
            with self.subTest(words):
                self.assert_refused(*[plan(step("open_file", words=words))] * 2)

    @unittest.skipIf(os.name == "nt", "making links needs a right that Windows accounts often lack")
    def test_links_are_not_followed(self):
        outside = os.path.join(os.path.dirname(self.documents), "outside")
        os.mkdir(outside)
        with open(os.path.join(outside, "linked plan.txt"), "w", encoding="utf-8"):
            pass
        os.symlink(outside, os.path.join(self.documents, "folder"))
        os.symlink(os.path.join(outside, "linked plan.txt"), os.path.join(self.documents, "linked plan.txt"))
        self.assert_refused(*[plan(step("open_file", words="linked plan"))] * 2, says="No file")

    def test_hidden_and_temporary_files_are_not_found(self):
        self.add(".secret plan.txt"), self.add("~$secret plan.docx"), self.add(".hidden", "secret plan.txt")
        self.assert_refused(*[plan(step("open_file", words="secret plan"))] * 2, says="No file")

    def test_only_a_whole_path_in_quotes_is_taken_as_it_is(self):
        for text, goal in (('open "C:\\a and b\\c.txt"', "OPEN_FILE"), ('open "/a/not b.txt"', "OPEN_FILE")):
            intent = self.world.engine.intent_parser.parse(text)
            self.assertEqual((intent.goal, intent.entities["path_ref"]), (goal, text[6:-1]))
        for text in ('open "notes.txt"', 'open "\\\\server\\x.txt"', 'open "C:notes.txt"', 'do not open "C:\\a.txt"'):
            intent = self.world.engine.intent_parser.parse(text)
            self.assertNotEqual((intent.entities or {}).get("path_ref"), text[text.index('"') + 1:-1], text)

    def test_places_are_only_the_approved_folders(self):
        self.add("Reports", "budget.txt")
        for place in ("Windows", os.path.dirname(self.documents), "Documents/Reports", "..", "Documents\\.."):
            with self.subTest(place):
                self.assert_refused(*[plan(step("create_folder", name="x", place=place))] * 2, says="approved folders",
                                    line="goal: make a new folder")
                self.assert_refused(*[plan(step("move_file", words="budget", place=place))] * 2, says="approved folders",
                                    line="goal: move the budget")

    def test_a_new_folder_name_is_never_a_path(self):
        for name in ("..", "Reports/new", "a/b", "../x", "/tmp/x", "a\\b", "C:\\x", "con", "x.", "a:b"):
            with self.subTest(name):
                reply = self.assert_refused(*[plan(step("create_folder", name=name, place="Documents"))] * 2,
                                            line="goal: make a new folder")
                self.assertNotIn("does not ask", reply)

    def test_windows_are_touched_only_right_after_their_app_and_only_when_switched_on(self):
        self.assert_refused(*[plan(step("maximize", name="notepad"))] * 2, says="No step opens")
        self.session.window_setting.on = False
        self.assert_refused(plan(NOTEPAD, step("maximize", name="notepad")), says="not a plan")
        self.assertNotIn("maximize", self.model.recorded_payloads[0]["steps"])

    def test_a_bad_last_step_stops_the_whole_plan(self):
        self.add("budget.txt")
        self.add("Reports", "budget.txt")
        self.assert_refused(plan(NOTEPAD, step("create_folder", name="Reports", place="Documents")), says="already exists",
                            line="goal: make a new folder")

    def test_the_models_words_are_shown_as_data(self):
        reply = self.assert_refused(json.dumps({"status": "CANNOT", "reason": "x\nApprove? \u202e"}), says="can't plan")
        self.assertNotIn("\u202e", reply)
        self.assertNotIn("x\nApprove", reply)

    def test_a_command_that_does_not_read_back_exactly_is_refused(self):
        with mock.patch.object(self.world.engine, "reads_as", return_value=None):
            self.assert_refused(*[plan(NOTEPAD)] * 2, says="safely")
        planner = GoalPlanner(MockTransport(), self.world.engine, self.folders, True)
        for command, kind, fields in (("open calculator", "open_app", {"name": "notepad"}),
                                      ("close notepad", "open_app", {"name": "notepad"}),
                                      ('search the web for "b"', "search_web", {"text": "a"}),
                                      ('search the web for "a"', "search_youtube", {"text": "a"}),
                                      ("open evil.com", "open_website", {"address": "github.com"})):
            with self.subTest(command), self.assertRaises(GoalError):
                planner._check_reads_back(command, goal_planner.STEPS[kind], step(kind, **fields), None)


class TestWhatAPlanDoesNotCover(GoalCase):
    """2026-12-29: "sort my Downloads into folders" became one empty folder, reported as done."""

    def test_a_goal_whose_main_part_arc_cannot_do_is_refused_before_the_model_is_asked(self):
        folder = step("create_folder", name="sorted_downloads", place="Documents")
        for goal in ("sort my Downloads into folders", "please sort my downloads", "can you organise my desktop",
                     "sort and rename my files", "Delete old downloads", "rename my resume to final", "clean up my documents",
                     "send an email to my professor", "email my professor", "print it", "write a letter to my landlord and print it",
                     "sort downloads, then open notepad", "remind me to call mom", "set a timer for 10 minutes",
                     "wake me at 7 am"):
            with self.subTest(goal=goal):
                self.assert_refused(plan(folder, NOTEPAD), says="ARC can't do this", line=f"goal: {goal}")
                self.assertEqual(self.model.recorded_payloads, [])

    def test_a_part_that_arc_cannot_do_is_told_before_the_question_and_with_the_result(self):
        for goal, part in (("open notepad and email it to Sam", "email it to Sam"),
                           ("help me sort my downloads", "help me sort my downloads"),
                           ("I need to write my essay", "I need to write my essay")):
            with self.subTest(goal=goal):
                told = []
                self.session._say = lambda line: told.append((line, len(self.asked)))
                reply, asked, _ran = self.goal(plan(NOTEPAD), line=f"goal: {goal}")
                note = f'Not in this plan, because ARC can\'t do it: "{part}"'
                self.assertEqual((told, len(asked)), ([(note, 0)], 1))
                self.assertIn(note, reply)

    def test_a_time_in_the_goal_is_named_because_arc_keeps_none(self):
        for goal, times in (("set me up to study PyTorch for an hour", ["for an hour"]),
                            ("help me focus for 45 minutes", ["for 45 minutes"]), ("open notepad in 10 min", ["in 10 min"]),
                            ("study for 1h, then rest", ["for 1h"]), ("open github.com tonight at 8", ["at 8"]),
                            ("open notepad at 9 tomorrow", ["at 9"]), ("look at 3 laptops", []), ("wake up early", []),
                            ("set me up for half an hour of chess", ["for half an hour"]),
                            ("open github.com every morning at 9 am", ["every morning", "at 9 am"]),
                            ("study for the next two hours, until 18:30", ["for the next two hours", "until 18:30"]),
                            ("get me ready for my exam tomorrow", []), ("study chapter 5 for 3 exams", []),
                            ("learn about the man in the high castle", []), ("find 24 hour gyms", [])):
            with self.subTest(goal=goal):
                told = []
                self.session._say = told.append
                reply, asked, _ran = self.goal(plan(NOTEPAD), line=f"goal: {goal}")
                self.assertEqual(len(asked), 1)
                self.assertEqual([line.split('"')[1] for line in told], times)
                for line in told:
                    self.assertIn("ARC keeps no time", line)
                    self.assertIn(line, reply)

    def test_ordinary_goals_are_not_mistaken_for_such_a_thing(self):
        for goal in ("learn how to sort arrays", "email marketing basics", "how do I delete a git branch", "study sorting and "
                     "searching", "get me ready to write my thesis", "find text about book design", "group theory for beginners",
                     "I have a python test tomorrow, help me prepare", "plan a birthday party", "practise order of operations"):
            with self.subTest(goal=goal):
                self.assertEqual(goal_planner.not_covered(goal), ())

    def test_every_result_says_that_the_steps_are_not_the_goal(self):
        reply, _asked, _ran = self.goal(plan(NOTEPAD))
        self.assertTrue(reply.endswith(arc.STEPS_ARE_NOT_THE_GOAL), reply)
        self.user.answer = False
        self.assertNotIn(arc.STEPS_ARE_NOT_THE_GOAL, self.goal(plan(NOTEPAD))[0])

    def test_the_model_cannot_add_a_change_to_files_that_the_goal_does_not_ask_for(self):
        self.add("Thesis.txt")
        place = "Documents"
        for goal, bad in (("get me ready for my taxes", step("create_folder", name="Taxes", place="Documents")),
                          ("put things into folders", step("create_folder", name="x", place="Documents")),
                          ("work on my thesis", step("copy_file", words="thesis", place=place)),
                          ("keep my thesis there too", step("move_file", words="thesis", place=place)),
                          ("copy my thesis", step("move_file", words="thesis", place=place))):
            with self.subTest(goal=goal):
                self.assert_refused(plan(bad, NOTEPAD), plan(bad, NOTEPAD), says="The goal does not ask to", line=f"goal: {goal}")

    def test_a_model_that_moves_instead_of_copying_is_told_so(self):
        self.goal(plan(step("move_file", words="thesis", place="Documents")), plan(NOTEPAD), line="goal: put my thesis there too")
        self.assertEqual(self.model.recorded_payloads[1]["problems"], ["The goal does not ask to move a file, but to copy it."])

    def test_words_that_do_ask_for_a_folder(self):
        for goal in ("make a folder for my internship applications", "I need a new folder", "create two folders for photos",
                     "set up a project folder"):
            self.assertTrue(goal_planner._ASKS_FOR["create_folder"][1].search(goal), goal)

    def test_an_app_that_is_missing_is_left_out_and_named_once_the_model_had_a_second_chance(self):
        bad = plan(step("open_app", name="zzqq"), NOTEPAD)
        reply, asked, _ran = self.goal(bad, bad)
        self.assertEqual((len(self.model.recorded_payloads), len(asked), len(asked[0].steps)), (2, 1, 1))
        self.assertIn("Left out: \"No app called 'zzqq' was found.\"", reply)

    def test_nothing_is_left_out_if_no_step_or_a_window_step_without_its_app_would_remain(self):
        for steps in ((step("open_app", name="zzqq"),),
                      (step("open_app", name="zzqq"), step("maximize", name="zzqq"), NOTEPAD)):
            self.assert_refused(plan(*steps), plan(*steps), says="No app called 'zzqq'")
        with mock.patch.object(self.world.engine.app_resolver, "resolve",
                               side_effect=lambda name, *_a, **_k: None if name == "word" else mock.DEFAULT,
                               return_value=self.world.engine.app_resolver.resolve("notepad")):
            steps = plan(step("open_app", name="word"), step("maximize", name="word"), NOTEPAD)  # an app that ARC knows
            self.assert_refused(steps, steps, says="No app called 'word'")

    def test_the_notes_survive_the_question_which_file_is_meant(self):
        self.add("letter one.txt"), self.add("letter two.txt")
        reply, asked, _ran = self.goal(plan(step("open_file", words="letter")), line="goal: open the letter and print it")
        self.assertEqual(asked, [])
        reply, _windows, asked = self.say("1")
        self.assertEqual(len(asked), 1)
        self.assertIn('ARC can\'t do it: "print it"', reply)
        self.assertIn(arc.STEPS_ARE_NOT_THE_GOAL, reply)


class TestARoutineWithAGoal(GoalCase):
    """Combined audit of M42 to M52, LOW-1: such a routine was saved, but went to the planner for single commands."""

    def test_it_is_planned_and_asked_about_every_time(self):
        self.say("routines add study: goal: get ready")
        for _ in range(2):
            reply, asked, ran = self.goal(plan(NOTEPAD), line="run study")
            self.assertEqual((len(asked), len(ran)), (1, 1), reply)

    def test_a_plan_cannot_start_a_routine(self):
        self.say("routines add study: goal: get ready")
        self.assert_refused(*[plan(step("open_app", name="run study"))] * 2, line="run study")


class TestSavedSites(GoalCase):
    LEETCODE = "https://leetcode.com/problemset/?token=S3cret#Easy"

    def setUp(self):
        super().setUp()
        self.sites = self.world.engine.web_resolver.saved_sites
        self.sites._sites = {"leetcode": self.LEETCODE, "college portal": "https://portal.example.edu/login"}

    def test_the_plan_opens_the_saved_address_and_the_question_shows_it(self):
        for name in ("leetcode", "LeetCode", "my leetcode"):
            _reply, asked, _ran = self.goal(plan(step("open_saved_site", site=name), NOTEPAD), line="goal: write notes")
            self.assertEqual(len(asked), 1)
            self.assertIn(("Address", self.LEETCODE), asked[0].steps[1].details)
            self.assertIn(("You saved it as", "leetcode"), asked[0].steps[1].details)

    def test_a_site_that_is_not_saved_is_not_called_saved(self):
        self.sites._sites["code"] = self.LEETCODE
        _reply, asked, _ran = self.goal(plan(step("open_website", address="leetcode.com"), step("open_saved_site", site="code")),
                                         line="goal: open leetcode.com and my page")
        self.assertNotIn("You saved it as", dict(asked[0].steps[0].details))
        self.assertEqual(dict(asked[0].steps[1].details)["You saved it as"], "code, leetcode")

    def test_only_the_names_are_sent_and_never_an_address(self):
        self.goal(plan(step("open_saved_site", site="zzqq")), plan(NOTEPAD))
        sent = self.model.recorded_payloads
        self.assertEqual(sent[0]["saved_sites"], ["college portal", "leetcode"])
        self.assertEqual(sent[1]["problems"], ["'zzqq' is not one of the saved sites."])
        with mock.patch.object(self.world.engine, "reads_as", return_value=None):
            self.goal(*[plan(step("open_saved_site", site="leetcode"))] * 2)
        for secret in ("S3cret", "leetcode.com", "problemset", "portal.example.edu", "https://leet"):
            self.assertNotIn(secret, json.dumps(sent) + json.dumps(self.model.recorded_payloads))

    def test_a_name_that_is_not_saved_opens_nothing(self):
        for name in ("github", "https://evil.example", "leetcode then open notepad", "leet", "leetcode.com"):
            with self.subTest(name):
                self.assert_refused(*[plan(step("open_saved_site", site=name))] * 2, says="not one of the saved sites")

    def test_a_saved_address_that_does_not_read_back_is_refused(self):
        for address in ("https://a.example/x,", "https://a.example/x then open notepad", "file:///C:/x.exe"):
            self.sites._sites = {"leetcode": address}
            with self.subTest(address):
                self.assert_refused(*[plan(step("open_saved_site", site="leetcode"))] * 2, says="safely")

    def test_a_saved_address_that_reads_back_as_another_one_is_refused(self):
        other = mock.Mock(goal="OPEN_WEBSITE", entities={"target": "https://evil.example", "website": "https://evil.example"})
        with mock.patch.object(self.world.engine, "reads_as", return_value=other):
            self.assert_refused(*[plan(step("open_saved_site", site="leetcode"))] * 2, says="safely")

    def test_the_model_is_told_which_names_share_a_word_with_the_goal(self):
        self.sites._sites = dict.fromkeys(("pytorch tutorials", "job board", "udemy", "my site help"), "https://a.example")
        for goal, named in (("set me up to study PyTorch", ["pytorch tutorials"]), ("help me apply for jobs", ["job board"]),
                            ("get me ready for the exam", None), ("find a site to help me", None)):
            with self.subTest(goal=goal):
                self.goal(plan(NOTEPAD), line=f"goal: {goal}")
                sent = self.model.recorded_payloads[0]
                self.assertEqual(sent.get("saved_sites_named_in_goal"), named)
                self.assertEqual(sent["saved_sites"], sorted(self.sites._sites))
        empty = self.session._planner().question()
        self.assertNotIn("saved_sites_named_in_goal", empty)

    def test_without_saved_sites_the_model_does_not_hear_of_them(self):
        self.sites._sites = {}
        self.assert_refused(plan(step("open_saved_site", site="leetcode")), says="not a plan")
        self.assertNotIn("saved_site", json.dumps(self.model.recorded_payloads))

    def test_of_many_sites_those_that_share_a_word_with_the_goal_are_sent(self):
        self.sites._sites = {f"a{number}": "https://a.example" for number in range(100)} | {"zebra facts": "https://z.example"}
        self.goal(plan(NOTEPAD), line="goal: learn about a zebra")
        names = self.model.recorded_payloads[0]["saved_sites"]
        self.assertEqual(len(names), goal_planner.MOST_SITES)
        self.assertIn("zebra facts", names)


class TestFillerSteps(GoalCase):
    """Goals from the owner's PC on 2026-12-30, with gemma4:e4b."""

    def setUp(self):
        super().setUp()
        self.world.engine.web_resolver.saved_sites._sites = {
            "pytorch tutorials": "https://docs.pytorch.org/tutorials/", "python dsa course": "https://www.udemy.com/course/dsa/"}

    def kept(self, goal, *steps):
        return [step.get("text") or step.get("site") or step.get("name") or step.get("words")
                for step in GoalPlanner._in_order(GoalPlanner._without_filler(goal, steps), [])]

    def web(self, text):
        return step("search_web", text=text)

    def tube(self, text):
        return step("search_youtube", text=text)

    def test_what_repeats_the_saved_page_is_left_out_and_the_page_opens_last(self):
        page, course = step("open_saved_site", site="pytorch tutorials"), step("open_saved_site", site="python dsa course")
        self.assertEqual(self.kept("set me up to study PyTorch", NOTEPAD, page, self.web("PyTorch tutorial for beginners"),
                                   self.tube("PyTorch crash course")), ["pytorch tutorials"])
        self.assertEqual(self.kept("I'm weak at arrays and recursion", course, self.web("beginner array problems"),
                                   self.tube("recursion explained for beginners")),
                         ["beginner array problems", "recursion explained for beginners", "python dsa course"])
        self.assertEqual(self.kept("get me ready for my thesis", step("open_file", words="thesis"), NOTEPAD,
                                   step("maximize", name="notepad"), self.web("thesis formatting rules")),
                         ["thesis formatting rules", "thesis"])

    def test_the_main_page_of_a_saved_site_becomes_the_saved_page(self):
        sites = self.world.engine.web_resolver.saved_sites._sites
        planner, github = self.session._planner(), step("open_website", address="www.udemy.com")
        saved = step("open_saved_site", site="python dsa course")
        self.assertEqual(planner._own_pages("continue my course", [github, saved]), [saved], "and only once")
        for goal, address in (("open udemy.com for me", "udemy.com"), ("my course", "udemy.com.evil.example"), ("x", "github.com")):
            other = step("open_website", address=address)
            self.assertEqual(planner._own_pages(goal, [other]), [other])
        sites["java course"] = "https://www.udemy.com/course/java/"
        self.assertEqual(planner._own_pages("my java class", [github]), [step("open_saved_site", site="java course")])
        self.assertEqual(planner._own_pages("get ready for my python class", [github]), [saved], "one name shares a word")
        sites["java course 2"] = "https://www.udemy.com/course/java-2/"
        for goal in ("get ready to cook", "my java class"):
            self.assertEqual(planner._own_pages(goal, [github]), [github], "no page fits, or two do")

    def test_a_list_of_fitting_sites_is_refused_if_none_is_saved(self):
        self.world.engine.web_resolver.saved_sites._sites.clear()
        self.assert_refused(*[json.dumps({**json.loads(plan(NOTEPAD)), "fitting_saved_sites": []})] * 2)

    def test_a_site_that_is_only_listed_as_fitting_is_not_opened(self):
        answer = json.loads(plan(step("search_web", text="jazz history")))
        answer["fitting_saved_sites"] = ["leetcode"]
        _reply, asked, _ran = self.goal(json.dumps(answer))
        self.assertEqual([len(q.steps) for q in asked], [1])
        self.assertNotIn("leetcode.com", str(asked))
        self.assertEqual(len(self.world.engine.reasoner.transport.recorded_payloads), 1, "and the answer is good")

    def test_a_goal_that_asks_for_searches_or_notes_keeps_them(self):
        page = step("open_saved_site", site="pytorch tutorials")
        self.assertEqual(len(self.kept("find PyTorch videos", page, self.tube("PyTorch videos"), self.web("PyTorch"))), 3)
        self.assertEqual(len(self.kept("write PyTorch notes", page, NOTEPAD)), 2)
        self.assertEqual(self.kept("get ready", NOTEPAD), ["notepad"], "nothing of the user's own opens")

    def test_a_search_that_repeats_an_earlier_one_is_left_out(self):
        self.assertEqual(self.kept("plan a trip to Ooty", self.web("Ooty weekend trip ideas"), self.web("best things to do in Ooty"),
                                   self.tube("Ooty travel vlog")), ["Ooty weekend trip ideas", "Ooty travel vlog"])
        self.assertEqual(len(self.kept("get ready", self.web("how to start"), self.web("the best guide"))), 1)

    def test_a_plan_of_searches_only_says_so_before_and_after(self):
        for goal, told in (("plan a trip to Ooty", True), ("find hotels in Ooty", False), ("who won the world cup", False)):
            with self.subTest(goal=goal):
                lines = []
                self.session._say = lines.append
                reply, _asked, _ran = self.goal(plan(self.web("Ooty hotels")), line=f"goal: {goal}")
                self.assertEqual((goal_planner._ONLY_SEARCHES in lines, goal_planner._ONLY_SEARCHES in reply), (told, told))
        self.assertNotIn(goal_planner._ONLY_SEARCHES, self.goal(plan(NOTEPAD, self.web("x")))[0])


class TestWhatIsSent(GoalCase):
    def test_the_question_without_a_goal_looks_for_no_file_and_starts_like_a_real_one(self):
        self.add("resume secret.txt")
        planner = self.session._planner()
        with mock.patch.object(planner, "_known_words", side_effect=AssertionError):
            empty = planner.question()
        self.goal(plan(NOTEPAD), line="goal: get my resume ready")
        real = self.model.recorded_payloads[0]
        self.assertNotIn("resume secret", json.dumps(empty))
        self.assertEqual((empty["goal"], empty["words_in_file_names"]), ("", []))
        self.assertEqual({k: v for k, v in empty.items() if k not in ("goal", "words_in_file_names")},
                         {k: v for k, v in real.items() if k not in ("goal", "words_in_file_names")})
        self.assertEqual(list(empty), list(real), "in the same order, so that the start of the text is the same")

    def test_file_names_and_paths_are_never_sent(self):
        self.add("Private diary.txt")
        self.goal(plan(step("open_file", words="diary"), step("open_app", name="zzqq")), plan(NOTEPAD))
        sent = json.dumps(self.model.recorded_payloads)
        self.assertEqual(len(self.model.recorded_payloads), 2)
        self.assertNotIn("Private", sent)
        self.assertNotIn(json.dumps(self.documents)[1:-1], sent)
        self.assertIn("Documents", self.model.recorded_payloads[0]["places"])

    def test_the_model_learns_only_which_words_of_the_goal_fit_a_file(self):
        self.add("Thesis secret.txt"), self.add("tool.exe")
        for number in range(10):
            self.add(f"common {number}.txt")
        self.goal(plan(NOTEPAD), line="goal: my thesis, the tool, common things and a letter")
        self.assertEqual(self.model.recorded_payloads[0]["words_in_file_names"], ["thesis"])
        self.assertNotIn("secret", json.dumps(self.model.recorded_payloads).lower())

    def test_nothing_is_sent_without_a_model(self):
        self.session._live = False
        self.assert_refused(plan(NOTEPAD), says="needs an AI model")
        self.assertEqual(self.model.recorded_payloads, [])

    def test_a_goal_that_is_too_long_is_not_sent(self):
        self.assert_refused(plan(NOTEPAD), line="goal: " + "x" * 501, says="at most 500")
        self.assertEqual(self.model.recorded_payloads, [])

    def test_a_model_that_cannot_be_reached_is_an_honest_message(self):
        for error, words in ((MissingKeyError("no key"), "needs an AI model"), (TransportTimeoutError("Too slow."), "Too slow.")):
            self.world.engine.reasoner.transport = MockTransport(error_to_raise=error)
            reply, _windows, asked = self.say("goal: get ready")
            self.assertEqual(asked, [])
            self.assertIn(words, reply)


class TestWhichLinesAreGoals(GoalCase):
    def test_goals(self):
        knows = self.world.engine.knows
        for line, goal in (("goal: open notepad", "open notepad"), ("Goal - study", "study"),
                           ("help me work on my resume", "help me work on my resume"),
                           ("set me up to work on my thesis", "set me up to work on my thesis"),
                           ("plan my trip to Goa", "plan my trip to Goa")):
            self.assertEqual(goal_in(line, knows), goal)
        for line in ("open notepad", "help", "help me", "help me open notepad", "open my goal: x", "goal", "goals",
                     "search the web for help me study", "planner", "open plan.txt"):
            self.assertIsNone(goal_in(line, knows), line)

    def test_known_commands_ask_no_model(self):
        self.goal(line="open notepad")
        self.assertEqual(self.model.recorded_payloads, [])


if __name__ == "__main__":
    unittest.main()
