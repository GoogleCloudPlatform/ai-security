# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0003

"""Unit and contract tests for InMemoryRepoHost test double."""

from collections.abc import Sequence
import datetime
import unittest

from repohost.base import RepoHost
from repohost.models import (
    ChangeContext,
    Comment,
    SecurityGate,
    SecurityGateState,
    SuggestedEdit,
)
from repohost.testing import InMemoryRepoHost


def _utc(second: int) -> datetime.datetime:
  """Returns a fixed UTC timestamp at `second` seconds into 2026-01-01."""
  return datetime.datetime(
      2026, 1, 1, 0, 0, second, tzinfo=datetime.timezone.utc
  )


class _SteppingClock:
  """Deterministic clock returning preset timestamps and counting calls."""

  def __init__(self, timestamps: Sequence[datetime.datetime]) -> None:
    self._timestamps = list(timestamps)
    self.calls = 0

  def __call__(self) -> datetime.datetime:
    if self.calls >= len(self._timestamps):
      raise AssertionError(f"Unexpected clock call #{self.calls + 1}")
    timestamp = self._timestamps[self.calls]
    self.calls += 1
    return timestamp


class TestInMemoryRepoHost(unittest.TestCase):
  """Tests for InMemoryRepoHost state tracking and simulation."""

  def setUp(self):
    self.context = ChangeContext(
        repo_id="google/codemender-runner",
        change_id="42",
        base_sha="1111aaa",
        head_sha="2222bbb",
        base_ref="main",
        head_ref="fix/feature",
    )
    self.host = InMemoryRepoHost(change_context=self.context)

  def test_is_instance_of_repohost_abc(self):
    self.assertIsInstance(self.host, RepoHost)

  def test_get_change_context(self):
    self.assertEqual(self.host.get_change_context(), self.context)

  def test_default_context_when_not_provided(self):
    default_host = InMemoryRepoHost()
    ctx = default_host.get_change_context()
    self.assertEqual(ctx.repo_id, "default/repo")
    self.assertEqual(ctx.change_id, "1")

  def test_list_existing_comments_seeded(self):
    seed_comment = Comment(
        comment_id="seed-1",
        url="https://example.com/seed-1",
        finding_id="f0",
    )
    host = InMemoryRepoHost(
        change_context=self.context, existing_comments=[seed_comment]
    )
    comments = host.list_existing_comments()
    self.assertEqual(len(comments), 1)
    self.assertEqual(comments[0].comment_id, "seed-1")

  def test_post_suggestion_inline(self):
    suggestion = SuggestedEdit(
        finding_id="finding-101",
        patch="diff --git a/b b/b",
        file_path="src/app.py",
        line=15,
        summary="Use safe helper",
        replacement="safe_helper()",
    )
    created = self.host.post_suggestion(suggestion)
    self.assertEqual(created.finding_id, "finding-101")
    self.assertEqual(created.kind, "suggestion")
    self.assertEqual(len(self.host.posted_suggestions), 1)
    self.assertEqual(self.host.posted_suggestions[0], suggestion)
    self.assertIn(created, self.host.list_existing_comments())

  def test_post_suggestion_fallback_patch_with_line_returns_patch_kind(self):
    suggestion = SuggestedEdit(
        finding_id="finding-102",
        patch="diff --git a/b b/b",
        file_path="src/app.py",
        line=15,
        summary="Fallback patch with line",
    )
    created = self.host.post_suggestion(suggestion)
    self.assertEqual(created.finding_id, "finding-102")
    self.assertEqual(created.kind, "patch")
    self.assertEqual(len(self.host.posted_suggestions), 1)

  def test_post_suggestion_fallback_patch(self):
    suggestion = SuggestedEdit(
        finding_id="finding-202",
        patch="diff --git a/b b/b",
        summary="Fallback diff outside hunk",
    )
    created = self.host.post_suggestion(suggestion)
    self.assertEqual(created.finding_id, "finding-202")
    self.assertEqual(created.kind, "patch")
    self.assertEqual(len(self.host.posted_suggestions), 1)
    self.assertEqual(self.host.posted_suggestions[0], suggestion)
    self.assertIn(created, self.host.list_existing_comments())

  def test_reply_to_comment(self):
    reply = self.host.reply_to_comment("seed-1", "Verification passed!")
    self.assertEqual(reply.body, "Verification passed!")
    self.assertEqual(len(self.host.replies), 1)
    self.assertEqual(self.host.replies[0], ("seed-1", "Verification passed!"))

  def test_upsert_summary(self):
    first = self.host.upsert_summary("Initial summary")
    self.assertEqual(first.kind, "summary")
    self.assertEqual(first.body, "Initial summary")
    self.assertEqual(self.host.current_summary, "Initial summary")

    second = self.host.upsert_summary("Updated summary")
    self.assertEqual(second.comment_id, first.comment_id)
    self.assertEqual(second.body, "Updated summary")
    self.assertEqual(self.host.current_summary, "Updated summary")
    self.assertEqual(len(self.host.summaries), 2)

  def test_upsert_summary_with_seeded_summary_comment(self):
    seeded_summary = Comment(
        comment_id="seeded-summary-99",
        url="https://example.com/summary",
        kind="summary",
        body="Seeded summary",
    )
    host = InMemoryRepoHost(
        change_context=self.context, existing_comments=[seeded_summary]
    )
    self.assertEqual(host.current_summary, "Seeded summary")

    updated = host.upsert_summary("New summary text")
    self.assertEqual(updated.comment_id, "seeded-summary-99")
    self.assertEqual(updated.body, "New summary text")
    self.assertEqual(len(host.list_existing_comments()), 1)
    self.assertEqual(host.list_existing_comments()[0].body, "New summary text")

  def test_set_security_gate(self):
    self.assertIsNone(self.host.latest_security_gate)
    gate_pending = SecurityGate(state=SecurityGateState.PENDING)
    self.host.set_security_gate(gate_pending)
    self.assertEqual(self.host.latest_security_gate, gate_pending)

    gate_success = SecurityGate(
        state=SecurityGateState.SUCCESS, description="All checks passed"
    )
    self.host.set_security_gate(gate_success)
    self.assertEqual(self.host.latest_security_gate, gate_success)
    self.assertEqual(len(self.host.security_gates), 2)

  def test_emit_ci_outputs(self):
    self.host.emit_ci_outputs({"has_findings": "true", "count": "3"})
    self.assertEqual(
        self.host.emitted_outputs, {"has_findings": "true", "count": "3"}
    )
    self.host.emit_ci_outputs({"batches_json": '["1", "2"]'})
    self.assertEqual(
        self.host.emitted_outputs,
        {"has_findings": "true", "count": "3", "batches_json": '["1", "2"]'},
    )

  def test_add_reaction(self):
    self.host.add_reaction("comment-123", "eyes")
    self.assertEqual(len(self.host.reactions), 1)
    self.assertEqual(self.host.reactions[0], ("comment-123", "eyes"))

  def _assert_metadata(
      self,
      comment: Comment,
      *,
      kind: str,
      finding_id: str | None,
      author: str | None,
      created_at: datetime.datetime,
      updated_at: datetime.datetime,
  ) -> None:
    self.assertEqual(comment.kind, kind)
    self.assertEqual(comment.finding_id, finding_id)
    self.assertEqual(comment.author, author)
    self.assertTrue(comment.is_bot_comment)
    self.assertEqual(comment.created_at, created_at)
    self.assertEqual(comment.updated_at, updated_at)

  def test_write_operations_populate_metadata_and_advance_clock(self):
    t1, t2, t3, t4, t5 = (_utc(i) for i in range(1, 6))
    inline_suggestion = SuggestedEdit(
        finding_id="f-inline",
        patch="diff --git a/a b/a",
        file_path="src/app.py",
        line=15,
        summary="Inline fix",
        replacement="safe_helper()",
    )
    patch_suggestion = SuggestedEdit(
        finding_id="f-patch",
        patch="diff --git a/a b/a",
        summary="Fallback patch",
    )
    author_cases = (
        ("default_author", {}, None),
        ("custom_author", {"author": "codemender[bot]"}, "codemender[bot]"),
    )
    for label, author_kwargs, expected_author in author_cases:
      with self.subTest(label):
        clock = _SteppingClock([t1, t2, t3, t4, t5])
        host = InMemoryRepoHost(
            change_context=self.context, clock=clock, **author_kwargs
        )
        self.assertEqual(clock.calls, 0)

        inline = host.post_suggestion(inline_suggestion)
        self.assertEqual(clock.calls, 1)
        self._assert_metadata(
            inline,
            kind="suggestion",
            finding_id="f-inline",
            author=expected_author,
            created_at=t1,
            updated_at=t1,
        )

        patch = host.post_suggestion(patch_suggestion)
        self.assertEqual(clock.calls, 2)
        self._assert_metadata(
            patch,
            kind="patch",
            finding_id="f-patch",
            author=expected_author,
            created_at=t2,
            updated_at=t2,
        )

        reply = host.reply_to_comment(inline.comment_id, "Looks good")
        self.assertEqual(clock.calls, 3)
        self._assert_metadata(
            reply,
            kind="reply",
            finding_id=None,
            author=expected_author,
            created_at=t3,
            updated_at=t3,
        )
        self.assertIs(host.list_existing_comments()[-1], reply)

        summary = host.upsert_summary("Initial summary")
        self.assertEqual(clock.calls, 4)
        self._assert_metadata(
            summary,
            kind="summary",
            finding_id=None,
            author=expected_author,
            created_at=t4,
            updated_at=t4,
        )

        updated = host.upsert_summary("Updated summary")
        self.assertEqual(clock.calls, 5)
        self.assertEqual(updated.comment_id, summary.comment_id)
        self.assertEqual(updated.url, summary.url)
        self._assert_metadata(
            updated,
            kind="summary",
            finding_id=None,
            author=expected_author,
            created_at=t4,
            updated_at=t5,
        )
        comments = host.list_existing_comments()
        self.assertEqual(list(comments), [inline, patch, reply, updated])
        self.assertIs(comments[-1], updated)

  def test_upsert_summary_seeded_preserves_created_at(self):
    t0 = _utc(0)
    t1 = _utc(10)
    seeded = Comment(
        comment_id="seeded-summary",
        url="https://example.com/summary",
        kind="summary",
        body="Seeded summary",
        author="codemender[bot]",
        is_bot_comment=True,
        created_at=t0,
        updated_at=t0,
    )
    clock = _SteppingClock([t1])
    host = InMemoryRepoHost(
        change_context=self.context,
        existing_comments=[seeded],
        clock=clock,
        author="codemender[bot]",
    )
    self.assertEqual(clock.calls, 0)

    updated = host.upsert_summary("Updated summary")
    self.assertEqual(clock.calls, 1)
    self.assertEqual(updated.comment_id, "seeded-summary")
    self.assertEqual(updated.url, "https://example.com/summary")
    self.assertEqual(updated.body, "Updated summary")
    self._assert_metadata(
        updated,
        kind="summary",
        finding_id=None,
        author="codemender[bot]",
        created_at=t0,
        updated_at=t1,
    )
    comments = host.list_existing_comments()
    self.assertEqual(len(comments), 1)
    self.assertIs(comments[0], updated)

  def test_upsert_summary_seeded_without_created_at_populates_timestamps(self):
    t1 = _utc(10)
    seeded = Comment(
        comment_id="seeded-summary",
        url="https://example.com/summary",
        kind="summary",
        body="Seeded summary",
    )
    clock = _SteppingClock([t1])
    host = InMemoryRepoHost(
        change_context=self.context,
        existing_comments=[seeded],
        clock=clock,
        author="codemender[bot]",
    )

    updated = host.upsert_summary("Updated summary")
    self.assertEqual(clock.calls, 1)
    self.assertEqual(updated.comment_id, "seeded-summary")
    self.assertEqual(updated.url, "https://example.com/summary")
    self._assert_metadata(
        updated,
        kind="summary",
        finding_id=None,
        author="codemender[bot]",
        created_at=t1,
        updated_at=t1,
    )
    comments = host.list_existing_comments()
    self.assertEqual(len(comments), 1)
    self.assertIs(comments[0], updated)

  def test_default_clock_uses_utc_now(self):
    host = InMemoryRepoHost(change_context=self.context)
    suggestion = SuggestedEdit(
        finding_id="f-utc",
        patch="diff --git a/a b/a",
        summary="Fix",
    )
    operations = (
        ("post_suggestion", lambda: host.post_suggestion(suggestion)),
        ("reply_to_comment", lambda: host.reply_to_comment("c-1", "Hi")),
        ("upsert_summary_create", lambda: host.upsert_summary("v1")),
        ("upsert_summary_update", lambda: host.upsert_summary("v2")),
    )
    summary_created_at = None
    for name, operation in operations:
      with self.subTest(name):
        before = datetime.datetime.now(datetime.timezone.utc)
        comment = operation()
        after = datetime.datetime.now(datetime.timezone.utc)
        self.assertIsInstance(comment.created_at, datetime.datetime)
        self.assertIsInstance(comment.updated_at, datetime.datetime)
        self.assertEqual(comment.created_at.tzinfo, datetime.timezone.utc)
        self.assertEqual(comment.updated_at.tzinfo, datetime.timezone.utc)
        self.assertGreaterEqual(comment.updated_at, before)
        self.assertLessEqual(comment.updated_at, after)
        if name == "upsert_summary_create":
          summary_created_at = comment.created_at
        if name == "upsert_summary_update":
          self.assertEqual(comment.created_at, summary_created_at)
        else:
          self.assertEqual(comment.created_at, comment.updated_at)

  def test_reply_to_comment_parses_verify_tag(self):
    t1 = _utc(5)
    cases = (
        ("plain", "Plain reply text", None),
        (
            "in_progress",
            "<!-- codemender-verify:in-progress finding:f-1 -->\nRunning",
            "f-1",
        ),
        (
            "done",
            "<!-- codemender-verify:done finding:f-2 -->\nVerified",
            "f-2",
        ),
        (
            "failed",
            "<!-- codemender-verify:failed finding:f-3 -->\nFailed",
            "f-3",
        ),
        (
            "with_status",
            "<!-- codemender-verify:done finding:f-4 status:DISMISSED -->",
            "f-4",
        ),
        (
            "leading_whitespace",
            "\n  <!-- codemender-verify:done finding:f-5 status:DISMISSED -->"
            "\nDone",
            "f-5",
        ),
        (
            "unanchored",
            "Quoted:\n<!-- codemender-verify:done finding:f-1 -->",
            None,
        ),
    )
    for label, body, expected_finding_id in cases:
      with self.subTest(label):
        host = InMemoryRepoHost(
            change_context=self.context,
            clock=_SteppingClock([t1]),
            author="codemender[bot]",
        )
        reply = host.reply_to_comment("seed-1", body)
        self.assertEqual(reply.body, body)
        self._assert_metadata(
            reply,
            kind="reply",
            finding_id=expected_finding_id,
            author="codemender[bot]",
            created_at=t1,
            updated_at=t1,
        )
        comments = host.list_existing_comments()
        self.assertIn(reply, comments)
        self.assertEqual(len(comments), 1)
        self.assertIs(comments[0], reply)
        self.assertEqual(comments[0].finding_id, expected_finding_id)


if __name__ == "__main__":
  unittest.main()
