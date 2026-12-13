"""
Unit tests for ARC ContextResolver component - Milestone 1C
"""

import unittest
from models import Context, Intent, ResolutionStatus, WindowDisplayState, WindowInfo
from context_resolver import ContextResolver
from window_resolver import MockWindowResolver


class TestContextResolver(unittest.TestCase):

    def setUp(self):
        self.resolver = ContextResolver()

    def test_no_pronoun_reference_returns_resolved(self):
        intent = Intent(
            goal="OPEN_APP",
            entities={"target_app": "notepad"},
            raw_command="open notepad"
        )
        ctx = Context()
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(enriched.entities.get("target_app"), "notepad")

    def test_close_it_single_candidate_resolved(self):
        intent = Intent(
            goal="CLOSE",
            entities={"target": "it"},
            raw_command="close it"
        )
        ctx = Context(active_app="notepad")
        # Without window_resolver, contextual close fails closed (never falls back to CLOSE_APP)
        _, res_missing = self.resolver.resolve(intent, ctx)
        self.assertEqual(res_missing.status, ResolutionStatus.UNAVAILABLE)

        # With live matching foreground window, resolves strictly to CLOSE_WINDOW + binding
        wr = MockWindowResolver()
        wr.add_window(WindowInfo(
            hwnd=101, pid=2001, title="Untitled - Notepad", class_name="Notepad",
            is_visible=True, is_responsive=True, display_state=WindowDisplayState.NORMAL,
            is_foreground=True,
        ))
        enriched, res = self.resolver.resolve(intent, ctx, window_resolver=wr)

        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(res.resolved_entity, "Untitled - Notepad")
        self.assertEqual(enriched.goal, "CLOSE_WINDOW")
        self.assertEqual(enriched.entities.get("target"), "Untitled - Notepad")
        self.assertIsNotNone(getattr(enriched, "_foreground_binding", None))

    def test_open_the_file_single_candidate_resolved(self):
        intent = Intent(
            goal="OPEN_FILE",
            entities={"path_ref": "the file"},
            raw_command="open the file"
        )
        ctx = Context(last_referenced_file="report.docx")
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(res.resolved_entity, "report.docx")
        self.assertEqual(enriched.entities.get("path_ref"), "report.docx")

    def test_open_the_website_single_candidate_resolved(self):
        intent = Intent(
            goal="OPEN_WEBSITE",
            entities={"website": "the website"},
            raw_command="open the website"
        )
        ctx = Context(last_referenced_website="github.com")
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.RESOLVED)
        self.assertEqual(res.resolved_entity, "github.com")
        self.assertEqual(enriched.entities.get("website"), "github.com")

    def test_pronoun_reference_unavailable_context(self):
        intent = Intent(
            goal="CLOSE",
            entities={"target": "it"},
            raw_command="close it"
        )
        ctx = Context()  # Empty context
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.UNAVAILABLE)
        self.assertIn("unavailable", res.clarification_message.lower())
        self.assertEqual(res.candidates, [])

    def test_ambiguous_reference_multiple_candidates(self):
        intent = Intent(
            goal="OPEN_TARGET",
            entities={"target": "it"},
            raw_command="open it"
        )
        ctx = Context(
            active_app="notepad",
            last_referenced_file="doc.pdf",
            last_referenced_website="google.com"
        )
        enriched, res = self.resolver.resolve(intent, ctx)

        self.assertEqual(res.status, ResolutionStatus.AMBIGUOUS)
        self.assertIn("Which item do you mean by 'it'?", res.clarification_message)
        self.assertEqual(len(res.candidates), 3)


if __name__ == "__main__":
    unittest.main()
