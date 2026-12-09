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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008

"""Unit tests for Workflow.run_preflight() hardening and lock acquisition."""

from collections.abc import Sequence
from typing import Optional
import unittest
from unittest.mock import MagicMock, patch

from repohost.formatting import (
    VERIFY_TAG_RE,
    VerifyReplyStatus,
    verify_tag,
)
from repohost.models import (
    Comment,
    RepoHostAuthError,
    RepoHostError,
    RepoHostRateLimitError,
)
from repohost.test_workflow_helpers import (
    WorkflowCaseBase,
    make_comment,
    utc_minutes_ago,
)
from repohost.testing import InMemoryRepoHost
from repohost.workflow import (
    PreflightOutcome,
    TriggerEvent,
    Workflow,
    WorkflowConfig,
)


class TestVerifyCommandParsing(WorkflowCaseBase):
  """Tests Markdown-aware verify command parsing via Workflow.run_preflight."""

  change_id = "42"
  patch_git_head = False

  def has_verify_command(self, body: str) -> bool:
    host = InMemoryRepoHost(change_context=self.change_ctx)
    outcome = Workflow(host, self.launcher, self.config).run_preflight(
        TriggerEvent(
            event_type="pull_request_review_comment", change_id="42",
            actor="alice", actor_association="COLLABORATOR", comment_body=body,
        )
    )
    return outcome.should_run

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_matches_codemender_verify_case_insensitively(self) -> None:
    for body in (
        "@codemender verify",
        "@CODEMENDER VERIFY",
        "@CodeMender Verify",
        "@codemender   verify",
        "@codemender\tverify",
        "@codemender \t  verify",
        "Please @codemender verify.",
        "(@codemender verify)",
        "> @codemender verify!",
        "Looks fixed — @codemender verify please",
    ):
      with self.subTest(body=body):
        self.assertTrue(self.has_verify_command(body))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_rejects_non_commands_legacy_aliases_emails_and_partial_words(
      self,
  ) -> None:
    for body in (
        "",
        "   \n\t  ",
        "Looks good to me!",
        "@cm-runner verify",
        "@CM-RUNNER VERIFY",
        "@codemender-runner verify",
        "@CodeMender-Runner VERIFY",
        "foo@codemender verify",
        "user_1@codemender verify",
        "@codemender verifying",
        "@codemender verify_now",
        "@codemender verify2",
        "@codemender\nverify",
        "@codemender\r\nverify",
        "@other-bot verify",
        "codemender verify",
    ):
      with self.subTest(body=body):
        self.assertFalse(self.has_verify_command(body))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_ignores_commands_inside_fenced_code_blocks(self) -> None:
    for body in (
        "```\n@codemender verify\n```",
        "```bash\n@codemender verify\n```",
        "~~~\n@codemender verify\n~~~",
        "   ```\n@codemender verify\n   ```",
        "```\n@codemender verify",
        "````\n```\n@codemender verify\n````",
        "```\r\n@codemender verify\r\n```",
    ):
      with self.subTest(fenced=body):
        self.assertFalse(self.has_verify_command(body))

    for body in (
        "```\nexample\n```\n@codemender verify",
        "@codemender verify\n```\nignored\n```",
        "```\r\nexample\r\n```\r\n@codemender verify",
    ):
      with self.subTest(outside=body):
        self.assertTrue(self.has_verify_command(body))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_handles_balanced_and_unclosed_inline_code_spans(self) -> None:
    for body in (
        "Please do not run `@codemender verify` yet.",
        "Use `` `@codemender verify` `` in docs.",
        "```@codemender verify```",
        "Multi-line span `\n@codemender verify\n` stays code.",
        "Double ``multi ` line\n@codemender verify`` stays code.",
    ):
      with self.subTest(ignored=body):
        self.assertFalse(self.has_verify_command(body))

    for body in (
        "Example `@codemender verify` then actual @codemender verify",
        "Stray ` backtick does not hide @codemender verify",
        "Stray `\n\n@codemender verify\n\nAnother stray `",
        "Stray `\nand `@codemender verify`",
    ):
      with self.subTest(matched=body):
        self.assertTrue(self.has_verify_command(body))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_handles_commonmark_html_blocks_and_comments(self) -> None:
    for body in (
        "\n".join(["<div>", "```", "</div>", "", "@codemender verify", "```"]),
        "\n".join(["<!--", "```", "-->", "@codemender verify"]),
        "See `<!--` then @codemender verify and `-->`",
    ):
      with self.subTest(allowed=body):
        self.assertTrue(self.has_verify_command(body))

    for body in (
        "<!--\n@codemender verify\n-->",
        "<!-- @codemender verify -->",
        "<pre>\n@codemender verify\n</pre>",
        "<pre>@codemender verify</pre>",
        "<code>@codemender verify</code>",
        "<!--\n@codemender verify",
    ):
      with self.subTest(hidden=body):
        self.assertFalse(self.has_verify_command(body))


class TestWorkflowPreflightHardening(WorkflowCaseBase):
  """Tests Workflow.run_preflight() auth, fail-closed, locks, and replies."""

  change_id = "42"
  patch_git_head = False

  def make_trigger(self, **overrides) -> TriggerEvent:
    fields = {
        "event_type": "pull_request_review_comment",
        "change_id": "42",
        "comment_id": "c10",
        "parent_comment_id": "p1",
        "finding_id": "find_001",
        "actor": "alice",
        "actor_association": "COLLABORATOR",
        "comment_body": "@codemender verify",
        "parent_is_trusted_bot": True,
    }
    fields.update(overrides)
    return TriggerEvent(**fields)

  def run_issue_preflight(
      self,
      existing: Sequence[Comment] = (),
      *,
      config: Optional[WorkflowConfig] = None,
      **overrides,
  ) -> tuple[InMemoryRepoHost, PreflightOutcome]:
    fields = {
        "event_type": "issue_comment",
        "change_id": "42",
        "actor": "alice",
        "actor_association": "COLLABORATOR",
    }
    fields.update(overrides)
    host = InMemoryRepoHost(
        change_context=self.change_ctx, existing_comments=list(existing)
    )
    outcome = Workflow(
        host, self.launcher, config or self.config
    ).run_preflight(TriggerEvent(**fields))
    return host, outcome

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_authorized_collaborator_allowed(self) -> None:
    host, outcome = self.run_issue_preflight()
    self.assertTrue(outcome.should_run)
    self.assertEqual(host.emitted_outputs.get("should_run"), "true")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_rejects_unauthorized_roles_forks_and_bots(self) -> None:
    cases = [
        ("external-none", {"actor": "stranger", "actor_association": "NONE"},
         "unauthorized"),
        ("empty-role", {"actor": "untrusted", "actor_association": ""},
         "unauthorized"),
        ("fork-pr", {"actor": "alice", "actor_association": "MEMBER",
                     "is_fork": True}, "fork"),
        ("bot-actor", {"actor": "dependabot[bot]",
                       "actor_association": "COLLABORATOR"}, "bot"),
    ]
    for label, kwargs, reason_fragment in cases:
      with self.subTest(label=label):
        host, outcome = self.run_issue_preflight(**kwargs)
        self.assertFalse(outcome.should_run)
        self.assertIn(reason_fragment, outcome.reason.lower())
        self.assertEqual(host.emitted_outputs.get("should_run"), "false")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_rejects_comment_body_without_verify_command(self) -> None:
    for body in (
        "Thanks for the suggestion!",
        "@cm-runner verify",
        "@codemender-runner verify",
        "```\n@codemender verify\n```",
        "`@codemender verify`",
        "",
    ):
      with self.subTest(body=body):
        host = InMemoryRepoHost(change_context=self.change_ctx)
        outcome = Workflow(host, self.launcher, self.config).run_preflight(
            self.make_trigger(comment_body=body)
        )
        self.assertFalse(outcome.should_run)
        self.assertIn("verify command", outcome.reason.lower())
        self.assertIsNone(outcome.verify_reply_id)
        self.assertEqual(host.emitted_outputs, {"should_run": "false"})
        self.assertEqual(host.reactions, ())
        self.assertEqual(host.replies, ())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_rejects_untrusted_parent_explicit_and_discovered(self) -> None:
    untrusted_parent = make_comment(
        "p_human",
        body="<!-- codemender-finding:find_001 -->\nSpoofed finding",
        is_bot_comment=False,
    )
    cases = [
        ("explicit-false", [], self.make_trigger(
            actor_association="MAINTAINER", parent_is_trusted_bot=False
        )),
        ("discovered-with-fid", [untrusted_parent], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_human",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
        ("discovered-no-fid", [untrusted_parent], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_human",
            finding_id=None, parent_is_trusted_bot=None,
        )),
        ("discovered-absent-from-existing", [], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_human_absent",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
        ("discovered-bot-summary", [make_comment(
            "p_sum", kind="summary", body="<!-- codemender-summary -->",
        )], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_sum",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
        ("discovered-bot-reply", [make_comment(
            "p_rep", kind="reply", finding_id="find_001",
            body="<!-- codemender-verify:done finding:find_001 -->",
        )], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_rep",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
        ("discovered-bot-untagged", [make_comment(
            "p_untagged", kind="patch", finding_id=None,
            body="Unrelated bot comment",
        )], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_untagged",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
        ("discovered-bot-finding-mismatch", [make_comment(
            "p_other", kind="suggestion", finding_id="find_other",
            body="<!-- codemender-finding:find_other -->\nOther finding",
        )], self.make_trigger(
            actor_association="OWNER", parent_comment_id="p_other",
            finding_id="find_001", parent_is_trusted_bot=None,
        )),
    ]
    for label, existing, trigger in cases:
      with self.subTest(label=label):
        host = InMemoryRepoHost(
            change_context=self.change_ctx, existing_comments=existing
        )
        outcome = Workflow(host, self.launcher, self.config).run_preflight(
            trigger
        )
        self.assertFalse(outcome.should_run)
        self.assertIn("trusted CodeMender finding thread", outcome.reason)
        self.assertIsNone(outcome.verify_reply_id)
        self.assertEqual(host.emitted_outputs, {"should_run": "false"})
        self.assertEqual(host.reactions, ())
        self.assertEqual(host.replies, ())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_allows_trusted_bot_parent_discovered_in_existing_comments(
      self,
  ) -> None:
    trusted_parent = make_comment(
        "p_bot", finding_id="find_001",
        body="<!-- codemender-finding:find_001 -->\nReal finding",
    )
    host = InMemoryRepoHost(
        change_context=self.change_ctx, existing_comments=[trusted_parent]
    )
    outcome = Workflow(host, self.launcher, self.config).run_preflight(
        self.make_trigger(
            parent_comment_id="p_bot", comment_body="@codemender verify",
            parent_is_trusted_bot=None,
        )
    )
    self.assertTrue(outcome.should_run)
    self.assertIsNotNone(outcome.verify_reply_id)
    self.assertEqual(host.reactions, (("c10", "eyes"),))
    self.assertEqual(len(host.replies), 1)
    self.assertEqual(host.replies[0][0], "p_bot")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_invalid_finding_id_fails_closed(self) -> None:
    for bad_id in (
        "", "   ", "find--123", "../evil", "a..b", "bad space",
        "bad\nid", "bad\tid", "  find_123  ", "bad!id",
    ):
      with self.subTest(bad_id=bad_id):
        host = InMemoryRepoHost(change_context=self.change_ctx)
        outcome = Workflow(host, self.launcher, self.config).run_preflight(
            self.make_trigger(finding_id=bad_id)
        )
        self.assertFalse(outcome.should_run)
        self.assertIsNone(outcome.verify_reply_id)
        self.assertEqual(host.emitted_outputs, {"should_run": "false"})
        self.assertEqual(host.reactions, ())
        self.assertEqual(host.replies, ())

    # Single-hyphen finding IDs (e.g. finding-001) are valid.
    host_valid = InMemoryRepoHost(change_context=self.change_ctx)
    outcome_valid = Workflow(
        host_valid, self.launcher, self.config
    ).run_preflight(self.make_trigger(finding_id="finding-001"))
    self.assertTrue(outcome_valid.should_run)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_list_existing_comments_repohost_error_fails_closed(self) -> None:
    for err in (
        RepoHostError("API 500"),
        RepoHostAuthError("Token expired"),
        RepoHostRateLimitError("Rate limited"),
    ):
      with self.subTest(err=type(err).__name__):
        host = InMemoryRepoHost(change_context=self.change_ctx)
        with patch.object(host, "list_existing_comments", side_effect=err):
          outcome = Workflow(host, self.launcher, self.config).run_preflight(
              self.make_trigger()
          )
        self.assertFalse(outcome.should_run)
        self.assertIn("Could not verify existing comments", outcome.reason)
        self.assertIn(str(err), outcome.reason)
        self.assertIsNone(outcome.verify_reply_id)
        self.assertEqual(host.emitted_outputs, {"should_run": "false"})
        self.assertEqual(host.reactions, ())
        self.assertEqual(host.replies, ())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_skips_completed_verdicts_and_posts_thread_reply(self) -> None:
    for status, expected_label in (
        ("remediated", "remediated"),
        ("DISMISSED", "DISMISSED"),
        ("VERIFIED", "VERIFIED"),
        ("OPEN", "OPEN"),
        ("", "DONE"),
    ):
      with self.subTest(status=status):
        tag = verify_tag("done", "find_123", status)
        host = InMemoryRepoHost(
            change_context=self.change_ctx,
            existing_comments=[
                make_comment(
                    "c1",
                    finding_id="find_123",
                    body=f"{tag}\nCompleted",
                )
            ],
        )
        outcome = Workflow(host, self.launcher, self.config).run_preflight(
            self.make_trigger(finding_id="find_123")
        )
        self.assertFalse(outcome.should_run)
        self.assertIn("already verified", outcome.reason)
        self.assertEqual(host.emitted_outputs.get("should_run"), "false")
        self.assertEqual(host.reactions, (("c10", "eyes"),))
        self.assertEqual(len(host.replies), 1)
        self.assertEqual(host.replies[0][0], "p1")
        self.assertIn(
            f"already verified (`{expected_label}`) in"
            " [this comment](https://inmemory.repo/c1).",
            host.replies[0][1],
        )

    # Unsafe or missing comment URL falls back to plain text without link.
    for bad_url in ("", "javascript:alert(1)", "https://example.com/a)b"):
      with self.subTest(bad_url=bad_url):
        host = InMemoryRepoHost(
            change_context=self.change_ctx,
            existing_comments=[
                Comment(
                    comment_id="c1",
                    url=bad_url,
                    finding_id="find_123",
                    kind="reply",
                    body=verify_tag("done", "find_123", "VERIFIED"),
                    is_bot_comment=True,
                )
            ],
        )
        outcome = Workflow(host, self.launcher, self.config).run_preflight(
            self.make_trigger(finding_id="find_123")
        )
        self.assertFalse(outcome.should_run)
        self.assertEqual(len(host.replies), 1)
        self.assertIn("in an earlier comment.", host.replies[0][1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_ignores_untrusted_comment_tags(self) -> None:
    host, outcome = self.run_issue_preflight(
        [
            make_comment(
                "c1", finding_id="find_123", is_bot_comment=False,
                body=verify_tag("done", "find_123", "remediated") + "\nFake",
            ),
            make_comment(
                "c2", finding_id="find_123", is_bot_comment=False,
                body=verify_tag("in-progress", "find_123") + "\nFake",
            ),
        ],
        finding_id="find_123",
    )
    self.assertTrue(outcome.should_run)
    self.assertEqual(host.emitted_outputs.get("should_run"), "true")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_ignores_outdated_verify_replies(self) -> None:
    fresh_dt = utc_minutes_ago(2)
    host, outcome = self.run_issue_preflight(
        [
            make_comment(
                "c1", finding_id="find_123", kind="reply", outdated=True,
                body=verify_tag("done", "find_123", "DISMISSED") + "\nOld",
                created_at=fresh_dt,
            ),
            make_comment(
                "c2", finding_id="find_123", kind="reply", outdated=True,
                body=verify_tag("in-progress", "find_123") + "\nOld lock",
                created_at=fresh_dt,
            ),
            make_comment(
                "c3", finding_id="other_1", kind="reply", outdated=True,
                body=verify_tag("in-progress", "other_1") + "\nOld lock 1",
                created_at=fresh_dt,
            ),
        ],
        config=WorkflowConfig(
            workspace_dir=self.workspace, max_concurrent_verifies=1
        ),
        finding_id="find_123",
    )
    self.assertTrue(outcome.should_run)
    self.assertEqual(host.emitted_outputs.get("should_run"), "true")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_allows_reverify_after_failed_state(self) -> None:
    host, outcome = self.run_issue_preflight(
        [
            make_comment("c1", finding_id="find_123",
                         body=verify_tag("in-progress", "find_123")),
            make_comment("c2", finding_id="find_123",
                         body=verify_tag("failed", "find_123") + "\nWorker failed"),
        ],
        finding_id="find_123",
    )
    self.assertTrue(outcome.should_run)
    self.assertEqual(host.emitted_outputs.get("should_run"), "true")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_lock_ttl_untimestamped_fresh_stale_and_refreshed(self) -> None:
    fresh_dt, stale_dt = utc_minutes_ago(5), utc_minutes_ago(60)
    naive_stale_dt = stale_dt.replace(tzinfo=None)
    for label, created_at, updated_at, expect_run in (
        ("untimestamped-blocks", None, None, False),
        ("fresh-dt-blocks", fresh_dt, None, False),
        ("stale-dt-recovers", stale_dt, None, True),
        ("naive-stale-dt-recovers", naive_stale_dt, None, True),
        ("refreshed-updated-at-blocks", stale_dt, fresh_dt, False),
    ):
      with self.subTest(label=label):
        host, outcome = self.run_issue_preflight(
            [make_comment(
                "c1", finding_id="find_ttl",
                body=verify_tag("in-progress", "find_ttl"),
                created_at=created_at, updated_at=updated_at,
            )],
            finding_id="find_ttl",
        )
        self.assertEqual(outcome.should_run, expect_run)
        if not expect_run:
          self.assertIn("already in-progress", outcome.reason)
          self.assertEqual(host.emitted_outputs.get("should_run"), "false")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_comment_timestamp_ordering_and_mixed_timestamps(self) -> None:
    t1, t2, t3 = utc_minutes_ago(10), utc_minutes_ago(5), utc_minutes_ago(1)
    failed_tag = verify_tag("failed", "find_order")
    lock_tag = verify_tag("in-progress", "find_order")
    cases = [
        ("newest-first-failed-releases", [
            make_comment("c2", body=failed_tag, created_at=t2),
            make_comment("c1", body=lock_tag, created_at=t1),
        ], True),
        ("newest-first-relocked-blocks", [
            make_comment("c3", body=lock_tag, created_at=t3),
            make_comment("c2", body=failed_tag, created_at=t2),
        ], False),
        ("mixed-none-timestamp-preserves-order", [
            make_comment("c1", body=lock_tag, created_at=None),
            make_comment("c2", body=failed_tag, created_at=t3),
        ], True),
    ]
    for label, existing, expect_run in cases:
      with self.subTest(label=label):
        _, outcome = self.run_issue_preflight(
            existing, finding_id="find_order"
        )
        self.assertEqual(outcome.should_run, expect_run)
        if not expect_run:
          self.assertIn("already in-progress", outcome.reason)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_enforces_concurrency_cap_and_ignores_stale(self) -> None:
    fresh_dt, stale_dt = utc_minutes_ago(5), utc_minutes_ago(90)
    cfg = WorkflowConfig(workspace_dir=self.workspace,
                         max_concurrent_verifies=2)

    host_full = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            make_comment("c1", body=verify_tag("in-progress", "other_1"),
                         created_at=fresh_dt),
            make_comment("c2", body=verify_tag("in-progress", "other_2"),
                         created_at=fresh_dt),
        ],
    )
    out_full = Workflow(host_full, self.launcher, cfg).run_preflight(
        self.make_trigger(finding_id="find_new")
    )
    self.assertFalse(out_full.should_run)
    self.assertIn("Maximum concurrent verifications", out_full.reason)
    self.assertEqual(host_full.reactions, (("c10", "eyes"),))
    self.assertEqual(len(host_full.replies), 1)
    self.assertEqual(host_full.replies[0][0], "p1")
    self.assertIn(
        "Maximum concurrent verifications (2) reached",
        host_full.replies[0][1],
    )

    _, out_ok = self.run_issue_preflight(
        [
            make_comment("c1", body=verify_tag("in-progress", "other_1"),
                         created_at=fresh_dt),
            make_comment("c2", body=verify_tag("in-progress", "other_2"),
                         created_at=stale_dt),
        ],
        config=cfg, finding_id="find_new",
    )
    self.assertTrue(out_ok.should_run)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_acquires_lock_reacts_and_emits_verify_reply_id(self) -> None:
    wf = Workflow(self.host, self.launcher, self.config)
    trigger = self.make_trigger(
        comment_id="c_user_99", parent_comment_id="p_finding_1",
        finding_id="finding_1:abc.def", actor_association="DEVELOPER",
        comment_body="@codemender verify",
    )
    outcome = wf.run_preflight(trigger)

    self.assertIsInstance(outcome, PreflightOutcome)
    self.assertTrue(outcome.should_run)
    self.assertEqual(outcome.reason, "Authorized review comment trigger")
    self.assertIsNotNone(outcome.verify_reply_id)
    assert outcome.verify_reply_id is not None

    self.assertEqual(self.host.reactions, (("c_user_99", "eyes"),))
    self.assertEqual(len(self.host.replies), 1)
    reply_target, reply_body = self.host.replies[0]
    self.assertEqual(reply_target, "p_finding_1")
    expected_tag = verify_tag("in-progress", "finding_1:abc.def")
    self.assertTrue(reply_body.startswith(f"{expected_tag}\n"))
    self.assertIn("is verifying finding finding_1:abc.def", reply_body)
    self.assertIsNotNone(VERIFY_TAG_RE.search(reply_body))
    self.assertEqual(
        self.host.emitted_outputs,
        {"should_run": "true", "verify_reply_id": outcome.verify_reply_id},
    )

    dup = wf.run_preflight(trigger)
    self.assertFalse(dup.should_run)
    self.assertIn("already in-progress", dup.reason)
    self.assertIsNone(dup.verify_reply_id)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_reply_falls_back_to_comment_id_when_no_parent_comment_id(
      self,
  ) -> None:
    host, outcome = self.run_issue_preflight(
        comment_id="c_thread", finding_id="find_007",
        comment_body="@codemender verify",
    )
    self.assertTrue(outcome.should_run)
    self.assertIsNotNone(outcome.verify_reply_id)
    self.assertEqual(host.reactions, (("c_thread", "eyes"),))
    self.assertEqual(len(host.replies), 1)
    self.assertEqual(host.replies[0][0], "c_thread")
    self.assertEqual(
        host.emitted_outputs.get("verify_reply_id"), outcome.verify_reply_id
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_reaction_repohost_error_is_best_effort_and_still_locks(
      self,
  ) -> None:
    with patch.object(
        self.host, "add_reaction",
        side_effect=RepoHostError("Reactions disabled"),
    ):
      outcome = Workflow(self.host, self.launcher, self.config).run_preflight(
          self.make_trigger()
      )
    self.assertTrue(outcome.should_run)
    self.assertIsNotNone(outcome.verify_reply_id)
    self.assertEqual(len(self.host.replies), 1)
    self.assertEqual(
        self.host.emitted_outputs,
        {"should_run": "true", "verify_reply_id": outcome.verify_reply_id},
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_lock_reply_repohost_error_fails_closed(self) -> None:
    with patch.object(
        self.host, "reply_to_comment",
        side_effect=RepoHostError("Forbidden posting reply"),
    ):
      outcome = Workflow(self.host, self.launcher, self.config).run_preflight(
          self.make_trigger()
      )
    self.assertFalse(outcome.should_run)
    self.assertIn("Forbidden posting reply", outcome.reason)
    self.assertIsNone(outcome.verify_reply_id)
    self.assertEqual(self.host.emitted_outputs, {"should_run": "false"})

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_empty_reply_comment_id_omits_verify_reply_id_output(self) -> None:
    empty_reply = Comment(comment_id="", url="", kind="reply",
                          is_bot_comment=True)
    with patch.object(self.host, "reply_to_comment", return_value=empty_reply):
      outcome = Workflow(self.host, self.launcher, self.config).run_preflight(
          self.make_trigger()
      )
    self.assertTrue(outcome.should_run)
    self.assertIsNone(outcome.verify_reply_id)
    self.assertEqual(self.host.emitted_outputs, {"should_run": "true"})

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_custom_render_verify_reply_used_for_lock_body(self) -> None:
    custom_renderer = MagicMock(return_value="Custom verifying message")
    wf = Workflow(
        self.host, self.launcher, self.config,
        render_verify_reply=custom_renderer,
    )
    outcome = wf.run_preflight(
        self.make_trigger(finding_id="find_custom")
    )
    self.assertTrue(outcome.should_run)
    custom_renderer.assert_called_once_with(
        "find_custom", VerifyReplyStatus.IN_PROGRESS
    )
    self.assertEqual(
        self.host.replies[0][1],
        f"{verify_tag('in-progress', 'find_custom')}\nCustom verifying message",
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_stale_lock_recovery_posts_new_fresh_lock(self) -> None:
    host = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            make_comment(
                "c_stale", body=verify_tag("in-progress", "find_stale"),
                created_at=utc_minutes_ago(90),
            )
        ],
    )
    wf = Workflow(host, self.launcher, self.config)
    trigger = self.make_trigger(
        comment_id="c_retry", finding_id="find_stale",
    )
    first = wf.run_preflight(trigger)
    self.assertTrue(first.should_run)
    self.assertIsNotNone(first.verify_reply_id)
    self.assertEqual(len(host.replies), 1)

    second = wf.run_preflight(trigger)
    self.assertFalse(second.should_run)
    self.assertIn("already in-progress", second.reason)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_optional_comment_and_finding_ids_handle_reaction_and_reply(
      self,
  ) -> None:
    host_no_fid, out_no_fid = self.run_issue_preflight(
        comment_id="c_only", comment_body="@codemender verify"
    )
    self.assertTrue(out_no_fid.should_run)
    self.assertIsNone(out_no_fid.verify_reply_id)
    self.assertEqual(host_no_fid.reactions, (("c_only", "eyes"),))
    self.assertEqual(host_no_fid.replies, ())
    self.assertEqual(host_no_fid.emitted_outputs, {"should_run": "true"})

    host_parent_only = InMemoryRepoHost(change_context=self.change_ctx)
    out_parent = Workflow(
        host_parent_only, self.launcher, self.config
    ).run_preflight(
        self.make_trigger(
            comment_id=None, parent_comment_id="p_only",
            finding_id="find_parent_only",
        )
    )
    self.assertTrue(out_parent.should_run)
    self.assertIsNotNone(out_parent.verify_reply_id)
    self.assertEqual(host_parent_only.reactions, ())
    self.assertEqual(len(host_parent_only.replies), 1)
    self.assertEqual(host_parent_only.replies[0][0], "p_only")
    self.assertEqual(
        host_parent_only.emitted_outputs.get("verify_reply_id"),
        out_parent.verify_reply_id,
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_discovers_parent_finding_id_and_acquires_lock_in_single_pass(
      self,
  ) -> None:
    trusted_parent = make_comment(
        "p_bot",
        finding_id="find_discovered",
        body="<!-- codemender-finding:find_discovered -->\nFinding",
    )
    host = InMemoryRepoHost(
        change_context=self.change_ctx, existing_comments=[trusted_parent]
    )
    with patch.object(
        host, "list_existing_comments", wraps=host.list_existing_comments
    ) as spy_list:
      outcome = Workflow(host, self.launcher, self.config).run_preflight(
          self.make_trigger(
              parent_comment_id="p_bot",
              finding_id=None,
              parent_is_trusted_bot=None,
          )
      )
    self.assertTrue(outcome.should_run)
    self.assertIsNotNone(outcome.verify_reply_id)
    spy_list.assert_called_once_with()
    self.assertEqual(len(host.replies), 1)
    self.assertIn(
        verify_tag("in-progress", "find_discovered"), host.replies[0][1]
    )

    # Discovered finding_id must also enforce existing dismissed/lock state.
    dismissed_host = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            trusted_parent,
            make_comment(
                "r_done",
                kind="reply",
                finding_id="find_discovered",
                body=verify_tag("done", "find_discovered", "DISMISSED"),
            ),
        ],
    )
    rejected = Workflow(
        dismissed_host, self.launcher, self.config
    ).run_preflight(
        self.make_trigger(
            parent_comment_id="p_bot",
            finding_id=None,
            parent_is_trusted_bot=None,
        )
    )
    self.assertFalse(rejected.should_run)
    self.assertEqual(dismissed_host.reactions, (("c10", "eyes"),))
    self.assertEqual(len(dismissed_host.replies), 1)
    self.assertEqual(dismissed_host.replies[0][0], "p_bot")
    self.assertIn(
        "already verified (`DISMISSED`) in"
        " [this comment](https://inmemory.repo/r_done).",
        dismissed_host.replies[0][1],
    )


if __name__ == "__main__":
  unittest.main()
