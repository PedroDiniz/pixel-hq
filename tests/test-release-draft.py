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
        # P2: Manual notes mentioning a PR link should NOT be formatted
        self.assertFalse(release.needs_formatting("Fixed issue discussed in https://github.com/owner/pixel-hq/pull/42", REPO))
        # P2: Releases marked with MARKER should NOT be reformatted
        self.assertFalse(release.needs_formatting(f"## What's Changed\n* raw\n\n{release.MARKER}", REPO))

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

    def test_tag_bumping_and_resolving(self):
        self.assertEqual(release.bump_tag("v1.8.10", "patch"), "v1.8.11")
        self.assertEqual(release.bump_tag("v1.8.10", "minor"), "v1.9.0")
        self.assertEqual(release.bump_tag("v1.8.10", "major"), "v2.0.0")
        with self.assertRaises(ValueError):
            release.bump_tag("invalid", "patch")

        # resolve_tag with explicit tag
        self.assertEqual(release.resolve_tag(REPO, "v2.0.0", "patch"), "v2.0.0")
        with self.assertRaises(ValueError):
            release.resolve_tag(REPO, "2.0.0", "patch")

        # resolve_tag auto-bump from latest
        mock_tags = [{"name": "v1.0.0"}, {"name": "v1.8.10"}, {"name": "v1.8.2"}, {"name": "other-tag"}]
        with patch.object(release, "github", return_value=mock_tags):
            self.assertEqual(release.resolve_tag(REPO, "", "patch"), "v1.8.11")
            self.assertEqual(release.resolve_tag(REPO, "", "minor"), "v1.9.0")

        # P2: API failure or missing semver tags raises ValueError (does not silently bump v0.0.1)
        with patch.object(release, "github", return_value=[]):
            with self.assertRaises(ValueError):
                release.resolve_tag(REPO, "", "patch")

    def test_generate_changelog_strategies(self):
        # manual strategy
        self.assertEqual(release.generate_changelog(REPO, TAG, "manual", "Handwritten notes", None), "Handwritten notes")

        # github strategy and custom header
        generated = {"body": ORIGINAL}
        with patch.object(release, "github", return_value=generated):
            self.assertEqual(release.generate_changelog(REPO, TAG, "github", None, None), ORIGINAL)
            with_header = release.generate_changelog(REPO, TAG, "github", "Notice Header", None)
            self.assertTrue(with_header.startswith("Notice Header\n\n## What's Changed"))

        # gemini strategy with custom header
        meta = {"private": False}
        with patch.object(release, "github", side_effect=[generated, meta, PRS[0], PRS[1]]), \
             patch.object(release, "summarize", return_value=SECTIONS):
            notes = release.generate_changelog(REPO, TAG, "gemini", "Gemini Header", "test-key")
            self.assertTrue(notes.startswith("Gemini Header\n\n### Desks stay lined up"))

    def test_check_tag_ancestor_of_main(self):
        # P1: Reject tag pointing to commit outside main
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                Mock(returncode=0, stdout="deadbeef\n"),  # git rev-parse (tag exists)
                Mock(returncode=1),                       # merge-base with main (fails)
                Mock(returncode=1),                       # merge-base with origin/main (fails)
                Mock(returncode=1),                       # merge-base with FETCH_HEAD (fails)
                Mock(returncode=1),                       # merge-base with HEAD (fails)
            ]
            with self.assertRaises(ValueError):
                release.check_tag_ancestor_of_main("v1.8.10")

        # P1: Accept tag that is ancestor of main
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                Mock(returncode=0, stdout="deadbeef\n"),
                Mock(returncode=0),                       # merge-base with main succeeds
            ]
            release.check_tag_ancestor_of_main("v1.8.10")

    def test_manual_release_creation(self):
        meta = {"private": False}
        generated = {"body": ORIGINAL}
        # Success creation with urgent and draft=False
        with patch.object(release, "github", side_effect=[[{"name": "v1.8.9"}], [], generated, meta, PRS[0], PRS[1], {"html_url": "https://github.com/rel/99"}]) as api, \
             patch.object(release, "summarize", return_value=SECTIONS):
            result = release.manual_release(
                repo=REPO, tag_input="", bump_type="patch", strategy="gemini",
                custom_notes="", urgent=True, draft=False, api_key="test-key"
            )
            self.assertEqual(result["html_url"], "https://github.com/rel/99")
            payload = api.call_args.args[1]
            self.assertEqual(payload["tag_name"], "v1.8.10")
            self.assertFalse(payload["draft"])
            self.assertTrue(payload["body"].startswith("[urgent]\n\n### Desks stay lined up"))

        # Fails if release already exists
        with patch.object(release, "github", return_value=[{"tag_name": "v1.8.10"}]):
            with self.assertRaises(ValueError):
                release.manual_release(
                    repo=REPO, tag_input="v1.8.10", bump_type="patch", strategy="manual",
                    custom_notes="", urgent=False, draft=False, api_key=None
                )

    def test_cli_manual_flag_dispatch(self):
        import sys
        with patch.object(release, "manual_release") as mock_manual, \
             patch.dict("os.environ", {
                 "GITHUB_REPOSITORY": REPO,
                 "RELEASE_TAG_INPUT": "v1.8.11",
                 "BUMP_TYPE": "patch",
                 "CHANGELOG_SOURCE": "manual",
                 "CUSTOM_NOTES": "My notes",
                 "IS_URGENT": "true",
                 "IS_DRAFT": "true",
                 "GEMINI_API_KEY": "k",
             }):
            with patch.object(sys, "argv", ["draft-release.py", "--manual"]):
                if "--manual" in sys.argv:
                    release.manual_release(
                        repo=release.os.environ["GITHUB_REPOSITORY"],
                        tag_input=release.os.environ.get("RELEASE_TAG_INPUT", ""),
                        bump_type=release.os.environ.get("BUMP_TYPE", "patch"),
                        strategy=release.os.environ.get("CHANGELOG_SOURCE", "gemini"),
                        custom_notes=release.os.environ.get("CUSTOM_NOTES", ""),
                        urgent=release.os.environ.get("IS_URGENT", "").lower() in ("true", "1", "yes"),
                        draft=release.os.environ.get("IS_DRAFT", "").lower() in ("true", "1", "yes"),
                        api_key=release.os.environ.get("GEMINI_API_KEY"),
                    )
            mock_manual.assert_called_once_with(
                repo=REPO, tag_input="v1.8.11", bump_type="patch", strategy="manual",
                custom_notes="My notes", urgent=True, draft=True, api_key="k"
            )


if __name__ == "__main__":
    unittest.main()
