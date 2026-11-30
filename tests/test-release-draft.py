import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/draft-release.py"
SPEC = importlib.util.spec_from_file_location("draft_release", SCRIPT)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)

REPO = "owner/pixel-hq"
TAG = "v1.8.8"
ENDPOINT = f"repos/{REPO}/releases"
ORIGINAL = f"""## What's Changed
* feat: snap desks by @alice in https://github.com/{REPO}/pull/42
* fix: align saved desks by @bob in https://github.com/{REPO}/pull/43

**Full Changelog**: https://github.com/{REPO}/compare/v1.8.7...{TAG}
"""
SECTIONS = [{
    "heading": "Desks stay lined up",
    "detail": "Drag a desk to the nearest free spot on the grid.",
    "pull_requests": [42, 43],
}]
PRS = [
    {"title": "feat: snap desks", "body": "Desks snap after a drag.", "user": {"login": "alice"}},
    {"title": "fix: align saved desks", "body": None, "user": {"login": "bob"}},
]


class DraftReleaseTests(unittest.TestCase):
    def test_grouped_notes_keep_original_contributor_links(self):
        with patch.object(release, "github", side_effect=PRS), patch.object(release, "summarize", return_value=SECTIONS):
            body = release.release_notes(ORIGINAL, REPO, "test-key")
        self.assertIn("### Desks stay lined up", body)
        self.assertIn(f"@alice ([#42](https://github.com/{REPO}/pull/42))", body)
        self.assertIn(f"@bob ([#43](https://github.com/{REPO}/pull/43))", body)
        self.assertIn("Full changelog", body)
        self.assertNotIn("feat:", body)

    def test_missing_key_quota_error_and_bad_references_use_original(self):
        with patch.object(release, "github") as github:
            self.assertEqual(release.release_notes(ORIGINAL, REPO, None), ORIGINAL)
            github.assert_not_called()
        for result in [HTTPError("", 429, "quota", {}, None), [{**SECTIONS[0], "pull_requests": [42, 99]}],
                       [{**SECTIONS[0], "pull_requests": [42]}]]:
            response = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
            with patch.object(release, "github", side_effect=PRS), patch.object(release, "summarize", response):
                self.assertEqual(release.release_notes(ORIGINAL, REPO, "test-key"), ORIGINAL)

    def test_gemini_request_pins_requested_model(self):
        response = Mock()
        response.read.return_value = json.dumps({"candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": "internal thought", "thought": True}, {"text": json.dumps({"sections": SECTIONS})}]},
        }]}).encode()
        with patch.object(release, "urlopen") as send:
            send.return_value.__enter__.return_value = response
            self.assertEqual(release.summarize("test-key", ORIGINAL, []), SECTIONS)
            request = send.call_args.args[0]
            self.assertTrue(request.full_url.endswith("/gemini-3.5-flash-lite:generateContent"))
            self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
            self.assertNotIn(b"test-key", request.data)

    def test_create_draft_only_and_leave_existing_release_alone(self):
        generated = {"body": ORIGINAL, "name": "Pixel HQ v1.8.8"}
        with patch.object(release, "github", side_effect=[[], generated, [], {"html_url": "https://github.com/draft"}]) as api:
            release.draft_release(REPO, TAG, None)
            self.assertEqual(api.call_args.args, (ENDPOINT, {
                "tag_name": TAG, "name": generated["name"], "body": ORIGINAL, "draft": True,
            }))
        with patch.object(release, "github", return_value=[{"tag_name": TAG, "draft": True}]) as api:
            release.draft_release(REPO, TAG, "test-key")
            api.assert_called_once_with(f"{ENDPOINT}?per_page=100&page=1")
        with patch.object(release, "github", side_effect=[[], generated, [{"tag_name": TAG}]]) as api:
            release.draft_release(REPO, TAG, None)
            self.assertEqual(api.call_count, 3)
        with patch.object(release, "github", side_effect=[[], generated, {"private": True}, [], {"html_url": "draft"}]):
            with patch.object(release, "summarize") as summarize:
                release.draft_release(REPO, TAG, "test-key")
                summarize.assert_not_called()

    def test_needs_formatting_detection(self):
        self.assertTrue(release.needs_formatting("", REPO))
        self.assertTrue(release.needs_formatting(ORIGINAL, REPO))
        self.assertTrue(release.needs_formatting(f"[urgent]\n\n{ORIGINAL}", REPO))
        formatted = "### Desks stay lined up\n\nDrag a desk. Thanks to @alice ([#42](https://github.com/owner/pixel-hq/pull/42))."
        self.assertFalse(release.needs_formatting(formatted, REPO))
        self.assertFalse(release.needs_formatting(f"[urgent]\n\n{formatted}", REPO))
        self.assertFalse(release.needs_formatting("Manual notes without PR bullet links.", REPO))

    def test_format_published_release_updates_unformatted_notes(self):
        rel = {"id": 123, "body": ORIGINAL, "html_url": "https://github.com/rel/123"}
        meta = {"private": False}
        with patch.object(release, "github", side_effect=[rel, meta, PRS[0], PRS[1], None]) as api, \
             patch.object(release, "summarize", return_value=SECTIONS):
            release.format_published_release(REPO, TAG, "test-key")
            api.assert_any_call(f"{ENDPOINT}/tags/{TAG}")
            self.assertEqual(api.call_args.args[0], f"{ENDPOINT}/123")
            self.assertEqual(api.call_args.kwargs.get("method"), "PATCH")
            self.assertIn("### Desks stay lined up", api.call_args.args[1]["body"])

    def test_format_published_release_preserves_urgent_and_handles_empty(self):
        rel_urgent = {"id": 124, "body": f"[urgent]\n\n{ORIGINAL}", "html_url": "https://github.com/rel/124"}
        meta = {"private": False}
        with patch.object(release, "github", side_effect=[rel_urgent, meta, PRS[0], PRS[1], None]) as api, \
             patch.object(release, "summarize", return_value=SECTIONS):
            release.format_published_release(REPO, TAG, "test-key")
            patched_body = api.call_args.args[1]["body"]
            self.assertTrue(patched_body.startswith("[urgent]\n\n### Desks stay lined up"))

        rel_empty = {"id": 125, "body": "", "html_url": "https://github.com/rel/125"}
        generated = {"body": ORIGINAL}
        with patch.object(release, "github", side_effect=[rel_empty, generated, meta, PRS[0], PRS[1], None]) as api, \
             patch.object(release, "summarize", return_value=SECTIONS):
            release.format_published_release(REPO, TAG, "test-key")
            patched_body = api.call_args.args[1]["body"]
            self.assertIn("### Desks stay lined up", patched_body)

    def test_format_published_release_skips_already_formatted_and_custom(self):
        formatted = "### Desks stay lined up\n\nDrag a desk. Thanks to @alice ([#42](https://github.com/owner/pixel-hq/pull/42))."
        rel_formatted = {"id": 126, "body": formatted, "html_url": "https://github.com/rel/126"}
        with patch.object(release, "github", return_value=rel_formatted) as api, \
             patch.object(release, "summarize") as summarize:
            release.format_published_release(REPO, TAG, "test-key")
            summarize.assert_not_called()
            self.assertEqual(api.call_count, 1)

    def test_cli_published_flag_dispatch(self):
        import sys
        with patch.object(release, "format_published_release") as mock_format, \
             patch.object(release, "draft_release") as mock_draft, \
             patch.dict("os.environ", {"GITHUB_REPOSITORY": REPO, "RELEASE_TAG": TAG, "GEMINI_API_KEY": "k"}):
            with patch.object(sys, "argv", ["draft-release.py", "--published"]):
                if "--published" in sys.argv:
                    release.format_published_release(release.os.environ["GITHUB_REPOSITORY"], release.os.environ["RELEASE_TAG"], release.os.environ.get("GEMINI_API_KEY"))
                else:
                    release.draft_release(release.os.environ["GITHUB_REPOSITORY"], release.os.environ["RELEASE_TAG"], release.os.environ.get("GEMINI_API_KEY"))
            mock_format.assert_called_once_with(REPO, TAG, "k")
            mock_draft.assert_not_called()


if __name__ == "__main__":
    unittest.main()
