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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0007
"""Unit tests for `codemender.log_format`."""

from __future__ import annotations

import contextlib
from datetime import datetime
from datetime import timezone
import io
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest

from codemender.log_format import CodeMenderFormatter
from codemender.log_format import DEFAULT_LOG_LEVEL
from codemender.log_format import LOG_LEVELS
from codemender.log_format import PACKAGE_LOGGERS
from codemender.log_format import PackageScopedDebugFilter
from codemender.log_format import align_truncated_tail
from codemender.log_format import apply_log_level
from codemender.log_format import configure_handler
from codemender.log_format import get_task_id
from codemender.log_format import log_level_to_int
from codemender.log_format import parse_log_level
from codemender.log_format import restore_log_levels
from codemender.log_format import scoped_stderr_logging
from codemender.log_format import snapshot_log_levels
from codemender.log_format import task_log_context

_PKG_DIR = Path(__file__).resolve().parents[1]


def _make_record(
    name: str = "codemender.sample",
    level: int = logging.INFO,
    msg: str = "hello",
    args: tuple[object, ...] = (),
    created: float = 0.0,
    exc_info=None,
    sinfo: str | None = None,
    extra: dict[str, object] | None = None,
) -> logging.LogRecord:
  """Builds a deterministic `LogRecord` for formatter tests."""
  record = logging.LogRecord(
      name=name,
      level=level,
      pathname="sample.py",
      lineno=1,
      msg=msg,
      args=args,
      exc_info=exc_info,
      sinfo=sinfo,
  )
  record.created = created
  if extra:
    for key, value in extra.items():
      setattr(record, key, value)
  return record


class _ListHandler(logging.Handler):
  """Collects formatted log records and tracks whether `close` was called."""

  def __init__(self) -> None:
    super().__init__()
    self.messages: list[str] = []
    self.closed = False

  def emit(self, record: logging.LogRecord) -> None:
    self.messages.append(self.format(record))

  def close(self) -> None:
    self.closed = True
    super().close()


class TestLogLevelParsing(unittest.TestCase):
  """Tests for constants, `parse_log_level`, and level-to-int mapping."""

  def test_exported_constants(self) -> None:
    self.assertEqual(DEFAULT_LOG_LEVEL, "info")
    self.assertEqual(LOG_LEVELS, ("debug", "info", "warning", "error"))
    self.assertEqual(
        PACKAGE_LOGGERS,
        ("codemender", "launcher", "repohost", "artifactstore"),
    )

  def test_parse_log_level_valid_and_normalized(self) -> None:
    for raw, expected in (
        ("debug", "debug"),
        ("info", "info"),
        ("warning", "warning"),
        ("error", "error"),
        ("DEBUG", "debug"),
        ("  Warning\t\n", "warning"),
        (" ErRoR ", "error"),
    ):
      with self.subTest(raw=raw):
        self.assertEqual(parse_log_level(raw), expected)

  def test_parse_log_level_defaults_on_none_or_blank(self) -> None:
    for raw in (None, "", "   ", "\t\n"):
      with self.subTest(raw=raw):
        self.assertEqual(parse_log_level(raw), "info")
        self.assertEqual(parse_log_level(raw, default="warning"), "warning")

  def test_parse_log_level_allow_critical(self) -> None:
    with self.assertRaisesRegex(ValueError, "debug, info, warning, error"):
      parse_log_level("critical")
    self.assertEqual(
        parse_log_level("critical", allow_critical=True), "critical"
    )
    self.assertEqual(
        parse_log_level("  CRITICAL ", allow_critical=True), "critical"
    )
    with self.assertRaisesRegex(
        ValueError, "debug, info, warning, error, critical"
    ):
      parse_log_level("fatal", allow_critical=True)

  def test_parse_log_level_rejects_invalid_nul_and_non_string(self) -> None:
    for bad in ("trace", "loud", "warn", "getLogger"):
      with self.subTest(bad=bad):
        with self.assertRaisesRegex(ValueError, "debug, info, warning, error"):
          parse_log_level(bad)

    for bad in ("\x00", "info\x00", " \x00debug ", 123, ["info"], b"info", True):
      with self.subTest(bad=bad):
        with self.assertRaises(ValueError):
          parse_log_level(bad)  # type: ignore[arg-type]

  def test_log_level_to_int_uses_fixed_allowlist(self) -> None:
    for raw, expected in (
        ("debug", logging.DEBUG),
        (" DEBUG ", logging.DEBUG),
        ("info", logging.INFO),
        ("warning", logging.WARNING),
        ("error", logging.ERROR),
        ("critical", logging.ERROR),
        ("CRITICAL", logging.ERROR),
    ):
      with self.subTest(raw=raw):
        self.assertEqual(log_level_to_int(raw), expected)

    for unknown in (
        None,
        "",
        "   ",
        "getLogger",
        "Logger",
        "BASIC_FORMAT",
        "notset",
        "info\x00",
        "fatal",
        42,
        object(),
    ):
      with self.subTest(unknown=unknown):
        self.assertEqual(log_level_to_int(unknown), logging.INFO)  # type: ignore[arg-type]
        self.assertEqual(
            log_level_to_int(unknown, default=logging.WARNING),  # type: ignore[arg-type]
            logging.WARNING,
        )


class TestCodeMenderFormatter(unittest.TestCase):
  """Tests for `CodeMenderFormatter` and `task_log_context`."""

  def test_formats_utc_z_without_and_with_task_id(self) -> None:
    formatter = CodeMenderFormatter()
    created = datetime(2026, 3, 15, 12, 34, 56, 789000, tzinfo=timezone.utc).timestamp()
    record = _make_record(
        name="codemender.cm",
        level=logging.WARNING,
        msg="count=%d",
        args=(3,),
        created=created,
    )
    self.assertIsNone(get_task_id())
    self.assertEqual(
        formatter.format(record),
        "2026-03-15T12:34:56Z [WARNING] codemender.cm count=3",
    )

    with task_log_context("task-outer"):
      self.assertEqual(get_task_id(), "task-outer")
      self.assertEqual(
          formatter.format(_make_record(created=created)),
          "2026-03-15T12:34:56Z [INFO] codemender.sample [task-outer] hello",
      )
      with task_log_context("task-inner"):
        self.assertEqual(
            formatter.format(_make_record(created=created)),
            "2026-03-15T12:34:56Z [INFO] codemender.sample [task-inner] hello",
        )
      self.assertEqual(get_task_id(), "task-outer")

    self.assertIsNone(get_task_id())

  def test_task_log_context_resets_on_exception(self) -> None:
    with self.assertRaises(RuntimeError):
      with task_log_context("task-boom"):
        self.assertEqual(get_task_id(), "task-boom")
        raise RuntimeError("boom")
    self.assertIsNone(get_task_id())

  def test_record_task_id_precedence_and_empty_fallback(self) -> None:
    formatter = CodeMenderFormatter()
    with task_log_context("ctx-task"):
      override = _make_record(extra={"task_id": "rec-task"})
      self.assertEqual(
          formatter.format(override),
          "1970-01-01T00:00:00Z [INFO] codemender.sample [rec-task] hello",
      )
      empty_extra = _make_record(extra={"task_id": ""})
      self.assertEqual(
          formatter.format(empty_extra),
          "1970-01-01T00:00:00Z [INFO] codemender.sample [ctx-task] hello",
      )

    no_task = _make_record(extra={"task_id": ""})
    self.assertEqual(
        formatter.format(no_task),
        "1970-01-01T00:00:00Z [INFO] codemender.sample hello",
    )

  def test_format_time_supports_epoch_and_custom_datefmt(self) -> None:
    formatter = CodeMenderFormatter()
    self.assertTrue(formatter.usesTime())
    record = _make_record(created=0.0)
    self.assertEqual(formatter.formatTime(record), "1970-01-01T00:00:00Z")
    self.assertEqual(formatter.formatTime(record, "%Y-%m-%d"), "1970-01-01")
    custom = CodeMenderFormatter(datefmt="%Y-%m-%d")
    self.assertEqual(
        custom.format(_make_record(created=0.0)),
        "1970-01-01 [INFO] codemender.sample hello",
    )

  def test_preserves_exc_info_and_stack_info(self) -> None:
    formatter = CodeMenderFormatter()
    try:
      raise ValueError("bad input")
    except ValueError:
      exc_info = sys.exc_info()

    record = _make_record(
        level=logging.ERROR,
        msg="failed",
        exc_info=exc_info,
        sinfo="Stack (most recent call last):\n  frame",
    )
    rendered = formatter.format(record)
    lines = rendered.splitlines()
    self.assertEqual(
        lines[0], "1970-01-01T00:00:00Z [ERROR] codemender.sample failed"
    )
    self.assertIn("ValueError: bad input", rendered)
    self.assertIn("Stack (most recent call last):", rendered)

    cached_exc_record = _make_record(level=logging.ERROR, msg="cached")
    cached_exc_record.exc_text = "Traceback (cached):\nRuntimeError: cached"
    rendered_cached = formatter.format(cached_exc_record)
    self.assertEqual(
        rendered_cached,
        "1970-01-01T00:00:00Z [ERROR] codemender.sample cached\n"
        "Traceback (cached):\n"
        "RuntimeError: cached",
    )

  def test_concurrent_threads_isolate_task_context(self) -> None:
    formatter = CodeMenderFormatter()
    task_ids = [f"task-{i}" for i in range(6)] + [None]
    barrier = threading.Barrier(len(task_ids))
    results: dict[int, list[str]] = {}
    errors: list[BaseException] = []

    def _worker(idx: int, task_id: str | None) -> None:
      try:
        with task_log_context(task_id):
          barrier.wait(timeout=5)
          rendered = [
              formatter.format(_make_record(msg=f"w{idx}-{step}"))
              for step in range(25)
          ]
          results[idx] = rendered
      except BaseException as exc:  # pylint: disable=broad-exception-caught
        errors.append(exc)

    threads = [
        threading.Thread(target=_worker, args=(idx, tid))
        for idx, tid in enumerate(task_ids)
    ]
    for thread in threads:
      thread.start()
    for thread in threads:
      thread.join(timeout=10)

    self.assertEqual(errors, [])
    for idx, task_id in enumerate(task_ids):
      prefix = f"[{task_id}] " if task_id else ""
      for step, line in enumerate(results[idx]):
        self.assertEqual(
            line,
            f"1970-01-01T00:00:00Z [INFO] codemender.sample {prefix}w{idx}-{step}",
        )


class TestLogLevelScoping(unittest.TestCase):
  """Tests for package-scoped DEBUG, snapshot/restore, and scoped stderr."""

  def setUp(self) -> None:
    super().setUp()
    self._root = logging.getLogger()
    self._orig_handlers = list(self._root.handlers)
    self._orig_levels = snapshot_log_levels()
    self.addCleanup(self._restore)

  def _restore(self) -> None:
    for handler in list(self._root.handlers):
      if handler not in self._orig_handlers:
        self._root.removeHandler(handler)
        handler.close()
    self._root.handlers[:] = self._orig_handlers
    restore_log_levels(self._orig_levels)

  def test_package_scoped_debug_and_warning_inheritance(self) -> None:
    capture = _ListHandler()
    capture.setFormatter(CodeMenderFormatter())
    self._root.addHandler(capture)

    self.assertEqual(apply_log_level("debug"), logging.DEBUG)
    self.assertEqual(self._root.level, logging.INFO)
    for name in PACKAGE_LOGGERS:
      self.assertEqual(logging.getLogger(name).level, logging.DEBUG)
      logging.getLogger(f"{name}.sub").debug("dbg-%s", name)
    logging.getLogger("thirdparty.http").debug("dbg-thirdparty")
    logging.getLogger("thirdparty.http").info("info-thirdparty")

    joined = "\n".join(capture.messages)
    for name in PACKAGE_LOGGERS:
      self.assertIn(f"[DEBUG] {name}.sub dbg-{name}", joined)
    self.assertNotIn("dbg-thirdparty", joined)
    self.assertIn("[INFO] thirdparty.http info-thirdparty", joined)

    capture.messages.clear()
    self.assertEqual(apply_log_level("warning"), logging.WARNING)
    self.assertEqual(self._root.level, logging.WARNING)
    for name in PACKAGE_LOGGERS:
      self.assertEqual(logging.getLogger(name).level, logging.NOTSET)
    logging.getLogger("codemender.sub").info("suppressed-info")
    logging.getLogger("codemender.sub").warning("visible-warning")
    self.assertEqual(len(capture.messages), 1)
    self.assertIn("[WARNING] codemender.sub visible-warning", capture.messages[0])

    self.assertEqual(apply_log_level("critical"), logging.ERROR)
    self.assertEqual(self._root.level, logging.ERROR)

  def test_snapshot_and_restore_log_levels(self) -> None:
    self._root.setLevel(logging.ERROR)
    logging.getLogger("codemender").setLevel(logging.DEBUG)
    logging.getLogger("launcher").setLevel(logging.WARNING)
    logging.getLogger("repohost").setLevel(logging.NOTSET)
    logging.getLogger("artifactstore").setLevel(logging.INFO)

    snap = snapshot_log_levels()
    apply_log_level("debug")
    restore_log_levels(snap)

    self.assertEqual(self._root.level, logging.ERROR)
    self.assertEqual(logging.getLogger("codemender").level, logging.DEBUG)
    self.assertEqual(logging.getLogger("launcher").level, logging.WARNING)
    self.assertEqual(logging.getLogger("repohost").level, logging.NOTSET)
    self.assertEqual(logging.getLogger("artifactstore").level, logging.INFO)

  def test_scoped_stderr_logging_restores_state_and_preserves_other_handlers(
      self,
  ) -> None:
    self._root.setLevel(logging.WARNING)
    logging.getLogger("codemender").setLevel(logging.ERROR)
    unrelated = _ListHandler()
    self._root.addHandler(unrelated)
    stderr_buf = io.StringIO()

    with contextlib.redirect_stderr(stderr_buf):
      with self.assertRaises(RuntimeError):
        with scoped_stderr_logging("debug"):
          self.assertIn(unrelated, self._root.handlers)
          self.assertEqual(self._root.level, logging.INFO)
          self.assertEqual(
              logging.getLogger("codemender").level, logging.DEBUG
          )
          logging.getLogger("codemender.scoped").debug("inside debug")
          logging.getLogger("thirdparty.scoped").debug("hidden debug")
          raise RuntimeError("abort")

    self.assertFalse(stderr_buf.closed)
    self.assertFalse(unrelated.closed)
    self.assertIn(unrelated, self._root.handlers)
    self.assertEqual(self._root.level, logging.WARNING)
    self.assertEqual(logging.getLogger("codemender").level, logging.ERROR)
    self.assertIn(
        "[DEBUG] codemender.scoped inside debug", stderr_buf.getvalue()
    )
    self.assertNotIn("hidden debug", stderr_buf.getvalue())
    self.assertTrue(any("inside debug" in line for line in unrelated.messages))
    # Verify only the scoped handler was added and subsequently removed.
    self.assertEqual(
        len(self._root.handlers), len(self._orig_handlers) + 1
    )

    with self.assertLogs(level="INFO") as captured:
      with contextlib.redirect_stderr(io.StringIO()):
        with scoped_stderr_logging("info"):
          logging.getLogger("codemender.scoped").info("kept for assertLogs")
    self.assertTrue(
        any("kept for assertLogs" in line for line in captured.output)
    )

  def test_package_scoped_debug_filter_direct(self) -> None:
    log_filter = PackageScopedDebugFilter()
    self._root.setLevel(logging.INFO)

    for pkg in PACKAGE_LOGGERS:
      with self.subTest(pkg=pkg):
        self.assertTrue(
            log_filter.filter(_make_record(name=pkg, level=logging.DEBUG))
        )
        self.assertTrue(
            log_filter.filter(
                _make_record(name=f"{pkg}.child", level=logging.DEBUG)
            )
        )

    for third_party in (
        "thirdparty",
        "thirdparty.http",
        "codemender_extra",
        "launcher2.sub",
        "repohostx",
        "artifactstore_alt",
    ):
      with self.subTest(third_party=third_party):
        self.assertFalse(
            log_filter.filter(
                _make_record(name=third_party, level=logging.DEBUG)
            )
        )
        self.assertTrue(
            log_filter.filter(
                _make_record(name=third_party, level=logging.INFO)
            )
        )

    self._root.setLevel(logging.WARNING)
    self.assertFalse(
        log_filter.filter(
            _make_record(name="thirdparty.http", level=logging.INFO)
        )
    )
    self.assertTrue(
        log_filter.filter(
            _make_record(name="thirdparty.http", level=logging.WARNING)
        )
    )

  def test_configure_handler_applies_formatter_and_filter(self) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    self.assertIs(configure_handler(handler), handler)
    self.assertIsInstance(handler.formatter, CodeMenderFormatter)
    debug_filters = [
        f for f in handler.filters if isinstance(f, PackageScopedDebugFilter)
    ]
    self.assertEqual(len(debug_filters), 1)

    # Calling configure_handler a second time does not stack duplicate filters.
    self.assertIs(configure_handler(handler), handler)
    debug_filters_after = [
        f for f in handler.filters if isinstance(f, PackageScopedDebugFilter)
    ]
    self.assertEqual(len(debug_filters_after), 1)

    self._root.addHandler(handler)
    third = logging.getLogger("thirdparty.configure_handler")
    orig_third_level = third.level
    self.addCleanup(third.setLevel, orig_third_level)
    third.setLevel(logging.DEBUG)

    apply_log_level("debug")
    with task_log_context("task-cfg"):
      third.debug("suppressed-third-debug")
      third.info("visible-third-info")
      logging.getLogger("codemender.configure_handler").debug("visible-pkg-dbg")

    output = stream.getvalue()
    self.assertNotIn("suppressed-third-debug", output)
    self.assertIn(
        "[INFO] thirdparty.configure_handler [task-cfg] visible-third-info",
        output,
    )
    self.assertIn(
        "[DEBUG] codemender.configure_handler [task-cfg] visible-pkg-dbg",
        output,
    )

  def test_scoped_stderr_logging_suppresses_explicit_third_party_debug(
      self,
  ) -> None:
    third = logging.getLogger("thirdparty.http")
    orig_third_level = third.level
    self.addCleanup(third.setLevel, orig_third_level)
    third.setLevel(logging.DEBUG)
    stderr_buf = io.StringIO()

    with contextlib.redirect_stderr(stderr_buf):
      with scoped_stderr_logging("debug"):
        scoped_handlers = [
            h for h in self._root.handlers if h not in self._orig_handlers
        ]
        self.assertEqual(len(scoped_handlers), 1)
        self.assertTrue(
            any(
                isinstance(f, PackageScopedDebugFilter)
                for f in scoped_handlers[0].filters
            )
        )
        third.debug("unexpected")
        third.info("expected-thirdparty-info")
        logging.getLogger("codemender.pkg").debug("expected-package-debug")
        logging.getLogger("codemender").debug("expected-root-package-debug")

    output = stderr_buf.getvalue()
    self.assertNotIn("unexpected", output)
    self.assertIn("[INFO] thirdparty.http expected-thirdparty-info", output)
    self.assertIn("[DEBUG] codemender.pkg expected-package-debug", output)
    self.assertIn("[DEBUG] codemender expected-root-package-debug", output)

  def test_module_imports_only_stdlib(self) -> None:
    probe = (
        "import sys;"
        "import codemender.log_format;"
        "print(sorted(m for m in sys.modules"
        " if m.split('.')[0] in"
        " ('yaml', 'requests', 'google', 'launcher', 'repohost',"
        " 'artifactstore', 'utils')))"
    )
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(_PKG_DIR),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(result.stdout.strip(), "[]")


class TestAlignTruncatedTail(unittest.TestCase):
  """Tests for `align_truncated_tail`."""

  def test_drops_partial_leading_line_at_interior_newline(self) -> None:
    for raw, expected in (
        (b"partial\nline-2\nline-3\n", b"line-2\nline-3\n"),
        (b"\nline-2", b"line-2"),
        (b"\x80\xbfpartial\nline-2\n", b"line-2\n"),
    ):
      with self.subTest(raw=raw):
        self.assertEqual(align_truncated_tail(raw), expected)

  def test_strips_leading_utf8_continuation_bytes_without_interior_newline(
      self,
  ) -> None:
    for raw, expected in (
        (b"\x98\x80tail-ok", b"tail-ok"),
        (b"\x80\xbf\xa0tail-ok\n", b"tail-ok\n"),
        ("🎉hello".encode("utf-8")[1:], b"hello"),
        ("é!".encode("utf-8")[1:], b"!"),
        (b"\x80\x9f\xbf", b""),
    ):
      with self.subTest(raw=raw):
        self.assertEqual(align_truncated_tail(raw), expected)

  def test_preserves_clean_single_line_and_edge_cases(self) -> None:
    for raw in (
        b"",
        b"\n",
        b"single-line",
        b"single-line\n",
        "🎉hello\n".encode("utf-8"),
    ):
      with self.subTest(raw=raw):
        self.assertEqual(align_truncated_tail(raw), raw)


if __name__ == "__main__":
  unittest.main()
