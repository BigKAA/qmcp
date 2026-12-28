# Copyright 2024 Artur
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

"""Tests for indexer."""

import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from qmcp.client import QdrantClientWrapper
from qmcp.indexer import Indexer


@pytest.fixture
def mock_client():
    """Create mock Qdrant client."""
    client = Mock(spec=QdrantClientWrapper)
    client.collection_exists.return_value = False
    client.create_collection.return_value = None
    client.upsert.return_value = 1
    client.get_file_points.return_value = []
    return client


@pytest.fixture(autouse=True)
def isolated_lock_dir(tmp_path, monkeypatch):
    """Point every test Indexer at a per-test lock directory.

    Keeps single-flight locks out of the developer's ~/.cache and makes
    lock contention deterministic between tests.
    """
    lock_dir = tmp_path / "qmcp-locks"
    monkeypatch.setattr(Indexer, "_resolve_lock_dir", staticmethod(lambda: lock_dir))
    return lock_dir


class TestIndexer:
    """Tests for Indexer class."""

    def test_indexer_initialization(self, mock_client):
        """Test indexer initialization."""
        indexer = Indexer(mock_client)
        assert indexer.qdrant == mock_client
        assert indexer.batch_size == 50

    def test_indexer_custom_batch_size(self, mock_client):
        """Test indexer with custom batch size."""
        indexer = Indexer(mock_client, batch_size=100)
        assert indexer.batch_size == 100

    def test_changed_file_deletes_stale_points(self, mock_client, tmp_path):
        """Changed file removes old chunks before upserting new ones.

        Chunk IDs derive from (file, name, line_start), so a re-sectioned
        markdown file produces different IDs - old points must be deleted
        instead of lingering as duplicates.
        """
        doc = tmp_path / "doc.md"
        doc.write_text(
            "# Title\n\n## Old Section\n\n" + ("text " * 60) + "\n",
            encoding="utf-8",
        )

        # Existing point from the previous (single-chunk) layout
        mock_client.get_file_points.return_value = [
            {"id": "old-point-id", "payload": {"file_path": str(doc), "content_hash": "a" * 64}}
        ]

        indexer = Indexer(mock_client)
        result = indexer._index_file(doc, collection="docs")

        assert result["status"] == "updated"
        assert result["points"] >= 1
        mock_client.delete_points.assert_called_once_with("docs", ["old-point-id"])
        mock_client.upsert.assert_called_once()

    def test_unchanged_file_keeps_points(self, mock_client, tmp_path):
        """Unchanged file (same hash) is skipped without deletes or upserts."""
        import hashlib

        doc = tmp_path / "doc.md"
        doc.write_text("# Title\n\nbody\n", encoding="utf-8")

        current_hash = hashlib.sha256(doc.read_bytes()).hexdigest()
        mock_client.get_file_points.return_value = [
            {"id": "p1", "payload": {"file_path": str(doc), "content_hash": current_hash}}
        ]

        indexer = Indexer(mock_client)
        result = indexer._index_file(doc, collection="docs")

        assert result["status"] == "unchanged"
        mock_client.delete_points.assert_not_called()
        mock_client.upsert.assert_not_called()


class TestSingleFileIndexing:
    """Tests for watch-event driven single-file indexing."""

    def test_index_file_creates_collection_and_indexes(self, mock_client, tmp_path):
        """index_file ensures the collection exists and indexes just that file."""
        doc = tmp_path / "doc.md"
        doc.write_text("# Title\n\n" + ("text " * 60) + "\n", encoding="utf-8")

        indexer = Indexer(mock_client)
        result = indexer.index_file(str(doc), collection="docs")

        assert result["status"] == "added"
        assert result["points"] >= 1
        mock_client.collection_exists.assert_called_once_with("docs")
        mock_client.create_collection.assert_called_once_with("docs")
        mock_client.upsert.assert_called_once()

    def test_index_file_missing_file_skipped(self, mock_client, tmp_path):
        """Watch targets deleted between event and processing are skipped."""
        indexer = Indexer(mock_client)
        result = indexer.index_file(str(tmp_path / "gone.md"), collection="docs")

        assert result == {"status": "skipped", "points": 0}
        mock_client.create_collection.assert_not_called()
        mock_client.upsert.assert_not_called()

    def test_index_file_minified_bundle_skipped(self, mock_client, tmp_path):
        """A minified bundle is skipped before parsing - for every parser.

        The tree-sitter parser would otherwise turn a bundled .js into one
        5 KB garbage chunk; the shared gate protects all formats.
        """
        bundle = tmp_path / "bundle.js"
        bundle.write_text("var a=1;" * 4000 + "\n" * 6)

        indexer = Indexer(mock_client)
        result = indexer._index_file(bundle, "code")

        assert result == {"status": "skipped", "points": 0}
        mock_client.upsert.assert_not_called()

    def test_index_file_oversized_skipped(self, mock_client, tmp_path):
        """Files above max_file_bytes are skipped before parsing."""
        big = tmp_path / "big.conf"
        big.write_text("[main]\n" + "option = value\n" * 2000)

        indexer = Indexer(mock_client)
        indexer.max_file_bytes = 1024
        result = indexer._index_file(big, "code")

        assert result == {"status": "skipped", "points": 0}
        mock_client.upsert.assert_not_called()

    def test_index_file_non_utf8_skipped(self, mock_client, tmp_path):
        """Binary files are skipped, not crashed on."""
        binary = tmp_path / "blob.sh"
        binary.write_bytes(b"\xff\xfe\x00\x01binary")

        indexer = Indexer(mock_client)
        result = indexer._index_file(binary, "code")

        assert result == {"status": "skipped", "points": 0}
        mock_client.upsert.assert_not_called()

    def test_delete_file_removes_points(self, mock_client, tmp_path):
        """delete_file removes all of a deleted file's points by path filter."""
        gone = tmp_path / "gone.md"

        mock_client.get_file_points.return_value = [
            {"id": "p1", "payload": {"file_path": str(gone)}},
            {"id": "p2", "payload": {"file_path": str(gone)}},
        ]

        indexer = Indexer(mock_client)
        result = indexer.delete_file(str(gone), collection="docs")

        assert result == {"status": "deleted", "points": 2}
        mock_client.delete_points_by_path.assert_called_once_with("docs", str(gone))

    def test_delete_file_skips_recreated_file(self, mock_client, tmp_path):
        """A file that reappeared must keep its points - a create/modify
        event will reindex it; deleting now would drop a valid index."""
        back = tmp_path / "back.md"
        back.write_text("# back\n", encoding="utf-8")

        indexer = Indexer(mock_client)
        result = indexer.delete_file(str(back), collection="docs")

        assert result["status"] == "skipped"
        mock_client.delete_points_by_path.assert_not_called()

    def test_delete_file_not_indexed(self, mock_client, tmp_path):
        """Deleting a file that never had points is a no-op, not an error."""
        never = tmp_path / "never.md"

        indexer = Indexer(mock_client)
        result = indexer.delete_file(str(never), collection="docs")

        assert result == {"status": "not_indexed", "points": 0}
        mock_client.delete_points_by_path.assert_not_called()

    def test_locked_file_skipped_by_second_process(self, mock_client, tmp_path):
        """While one process holds the single-flight lock, others skip the file.

        Simulates a second qmcp server watching the same tree: the lock file
        is held externally, so this indexer must not embed or upsert.
        """
        fcntl = pytest.importorskip("fcntl")
        from qmcp.locking import _lock_file_path

        doc = tmp_path / "doc.md"
        doc.write_text("# Title\n\n" + ("text " * 60) + "\n", encoding="utf-8")

        indexer = Indexer(mock_client)
        lock_dir = indexer._lock_dir
        lock_file = _lock_file_path(lock_dir, f"docs:{doc}")
        lock_dir.mkdir(parents=True, exist_ok=True)

        with open(lock_file, "w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            try:
                result = indexer._index_file(doc, collection="docs")
            finally:
                fcntl.flock(holder, fcntl.LOCK_UN)

        assert result["status"] == "skipped_locked"
        mock_client.delete_points.assert_not_called()
        mock_client.upsert.assert_not_called()

    def test_lock_recheck_skips_file_uploaded_by_winner(self, mock_client, tmp_path):
        """Under the lock the hash is re-checked - winner's upload ends the race."""
        import hashlib

        doc = tmp_path / "doc.md"
        doc.write_text("# Title\n\n" + ("text " * 60) + "\n", encoding="utf-8")

        current_hash = hashlib.sha256(doc.read_bytes()).hexdigest()
        # First check (before lock): stale hash; second check (under lock):
        # the other process already uploaded the fresh content.
        mock_client.get_file_points.side_effect = [
            [{"id": "p1", "payload": {"file_path": str(doc), "content_hash": "old"}}],
            [{"id": "p1", "payload": {"file_path": str(doc), "content_hash": current_hash}}],
        ]

        indexer = Indexer(mock_client)
        result = indexer._index_file(doc, collection="docs")

        assert result["status"] == "unchanged"
        mock_client.delete_points.assert_not_called()
        mock_client.upsert.assert_not_called()


class TestGitignore:
    """Tests for file discovery: .gitignore rules, hard exclusions, patterns."""

    @pytest.fixture
    def temp_repo(self):
        """Create a temporary directory structure for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # Create directory structure
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "node_modules").mkdir()
            (root / "build").mkdir()

            # Create files
            (root / "src" / "main.py").write_text("# main")
            (root / "tests" / "test_main.py").write_text("# test")
            (root / "node_modules" / "dep.py").write_text("# dep")
            (root / "build" / "output.py").write_text("# output")
            (root / "config.py").write_text("# config")

            # Create .gitignore
            (root / ".gitignore").write_text("node_modules/\nbuild/\n*.pyc\n")

            yield root

    def test_find_files_respects_gitignore(self, temp_repo, mock_client):
        """Test that _find_files filters out gitignored files."""
        indexer = Indexer(mock_client)

        files = indexer._find_files(temp_repo, ["*.py"])
        file_names = [f.name for f in files]

        # Should find config.py, main.py, test_main.py
        # Should NOT find node_modules/dep.py or build/output.py
        assert "config.py" in file_names
        assert "main.py" in file_names
        assert "test_main.py" in file_names
        assert "dep.py" not in file_names
        assert "output.py" not in file_names

    def test_find_files_without_gitignore(self, temp_repo, mock_client):
        """Without .gitignore the hard exclusions still apply.

        node_modules and build are never entered by the indexer itself -
        they must stay out of the result even when no .gitignore excludes
        them.
        """
        (temp_repo / ".gitignore").unlink()

        indexer = Indexer(mock_client)
        files = indexer._find_files(temp_repo, ["*.py"])
        file_names = [f.name for f in files]

        # Should find config.py, main.py, test_main.py only:
        # node_modules/dep.py and build/output.py are hard-excluded.
        assert "config.py" in file_names
        assert "main.py" in file_names
        assert "test_main.py" in file_names
        assert "dep.py" not in file_names
        assert "output.py" not in file_names

    def test_find_files_nested_gitignore(self, mock_client, tmp_path):
        """A .gitignore in a subdirectory applies relative to its directory."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / ".gitignore").write_text("generated/\n_private.py\n")
        (tmp_path / "src" / "main.py").write_text("# main")
        (tmp_path / "src" / "_private.py").write_text("# private")
        (tmp_path / "src" / "generated").mkdir()
        (tmp_path / "src" / "generated" / "g.py").write_text("# g")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_main.py").write_text("# test")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*.py"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["src/main.py", "tests/test_main.py"]

    def test_find_files_ancestor_gitignore(self, mock_client, tmp_path):
        """A .gitignore above the indexed root applies and never raises."""
        repo = tmp_path / "repo"
        repo.mkdir()
        (tmp_path / ".gitignore").write_text("skipme/\n*.log\n")
        (repo / "main.py").write_text("# main")
        (repo / "notes.log").write_text("log")
        (repo / "skipme").mkdir()
        (repo / "skipme" / "x.py").write_text("# x")

        indexer = Indexer(mock_client)
        files = indexer._find_files(repo, ["*.py", "*.log"])
        rels = [f.relative_to(repo).as_posix() for f in files]

        assert rels == ["main.py"]

    def test_find_files_negation(self, mock_client, tmp_path):
        """A '!' rule re-includes files matched by earlier rules."""
        (tmp_path / ".gitignore").write_text("*.log\n!important.log\n")
        (tmp_path / "a.log").write_text("a")
        (tmp_path / "important.log").write_text("important")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["important.log"]

    def test_find_files_deeper_gitignore_overrides_parent(self, mock_client, tmp_path):
        """A deeper .gitignore wins over the shallower one."""
        sub = tmp_path / "sub"
        sub.mkdir()
        (tmp_path / ".gitignore").write_text("*.log\n")
        (sub / ".gitignore").write_text("!debug.log\n")
        (tmp_path / "a.log").write_text("a")
        (sub / "debug.log").write_text("debug")
        (sub / "other.log").write_text("other")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["sub/debug.log"]

    def test_find_files_excluded_dir_cannot_be_reincluded(self, mock_client, tmp_path):
        """A directory rule prunes the tree: negation cannot reach inside."""
        (tmp_path / ".gitignore").write_text("vendor/\n!vendor/keep.py\n")
        vendor = tmp_path / "vendor"
        vendor.mkdir()
        (vendor / "keep.py").write_text("keep")
        (vendor / "drop.py").write_text("drop")
        (tmp_path / "main.py").write_text("# main")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["main.py"]

    def test_find_files_hard_exclusions_without_gitignore(self, mock_client, tmp_path):
        """Excluded directories are pruned even with no .gitignore at all."""
        for name in ("node_modules", "venv", "vendor", "build", "dist", "__pycache__"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "f.py").write_text("# f")
        for name in (".venv", ".git", ".idea", ".hidden"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "f.py").write_text("# f")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*.py"])

        assert files == []

    def test_find_files_hidden_files_skipped(self, mock_client, tmp_path):
        """Hidden files never reach the index, even when a pattern matches."""
        (tmp_path / ".env").write_text("SECRET=1")
        (tmp_path / ".secret.py").write_text("# s")
        (tmp_path / "main.py").write_text("# main")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / ".hidden.md").write_text("# h")
        (sub / "visible.md").write_text("# v")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["main.py", "sub/visible.md"]

    def test_find_files_hidden_root_not_pruned(self, mock_client, tmp_path):
        """The indexed root itself is never pruned, even when hidden."""
        root = tmp_path / ".myrepo"
        root.mkdir()
        (root / "main.py").write_text("# main")
        (root / "src").mkdir()
        (root / "src" / "a.py").write_text("# a")

        indexer = Indexer(mock_client)
        files = indexer._find_files(root, ["*.py"])
        rels = [f.relative_to(root).as_posix() for f in files]

        assert rels == ["main.py", "src/a.py"]

    def test_find_files_exact_name_pattern(self, mock_client, tmp_path):
        """An exact name without '/' or '*' matches at any depth."""
        docs = tmp_path / "docs"
        docs.mkdir()
        (tmp_path / "AGENTS.md").write_text("root")
        (docs / "AGENTS.md").write_text("nested")
        (tmp_path / "README.md").write_text("readme")
        (tmp_path / "main.py").write_text("# main")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["AGENTS.md"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["AGENTS.md", "docs/AGENTS.md"]

    def test_find_files_star_pattern(self, mock_client, tmp_path):
        """'*' matches every non-hidden file."""
        (tmp_path / "a.py").write_text("a")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "b.go").write_text("b")
        (tmp_path / "c.md").write_text("c")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["a.py", "c.md", "sub/b.go"]

    def test_find_files_slash_pattern(self, mock_client, tmp_path):
        """Patterns with '/' match the root-relative POSIX path."""
        (tmp_path / "etc").mkdir()
        (tmp_path / "etc" / "a.conf").write_text("a")
        (tmp_path / "etc" / "sub").mkdir()
        (tmp_path / "etc" / "sub" / "b.conf").write_text("b")
        (tmp_path / "x.conf").write_text("x")
        other_etc = tmp_path / "other" / "etc"
        other_etc.mkdir(parents=True)
        (other_etc / "c.conf").write_text("c")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["etc/*.conf"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["etc/a.conf"]

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_text("a")
        (tmp_path / "src" / "deep").mkdir()
        (tmp_path / "src" / "deep" / "b.py").write_text("b")
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib" / "c.py").write_text("c")

        files = indexer._find_files(tmp_path, ["src/**/*.py"])
        rels = [f.relative_to(tmp_path).as_posix() for f in files]

        assert rels == ["src/a.py", "src/deep/b.py"]

    def test_find_files_empty_patterns_ignored(self, mock_client, tmp_path):
        """Empty pattern strings are dropped."""
        (tmp_path / "main.py").write_text("# main")

        indexer = Indexer(mock_client)

        # Only empty patterns - nothing to include.
        assert indexer._find_files(tmp_path, ["", "  "]) == []

        # Empty patterns among real ones are ignored.
        files = indexer._find_files(tmp_path, ["", "*.py"])
        assert [f.name for f in files] == ["main.py"]

    def test_find_files_sorted_and_deduplicated(self, mock_client, tmp_path):
        """Overlapping patterns yield each file once; the result is sorted.

        Only regular files are returned: a broken symlink is not one.
        """
        (tmp_path / "z.py").write_text("z")
        (tmp_path / "a.py").write_text("a")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "m.py").write_text("m")
        (tmp_path / "broken.py").symlink_to(tmp_path / "nonexistent.py")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*.py", "a.py", "z.py", "sub/m.py"])

        rels = [f.relative_to(tmp_path).as_posix() for f in files]
        assert rels == sorted(rels)
        assert len(rels) == len(set(rels))
        assert rels == ["a.py", "sub/m.py", "z.py"]

    def test_find_files_plain_text_formats(self, mock_client, tmp_path):
        """The default patterns reach configs, scripts, templates and names."""
        (tmp_path / "deploy.sh").write_text("#!/bin/sh\n")
        (tmp_path / "etc").mkdir()
        (tmp_path / "etc" / "app.conf").write_text("[main]\n")
        (tmp_path / "unit.service").write_text("[Unit]\n")
        (tmp_path / "ci.yaml").write_text("jobs: []\n")
        (tmp_path / "Makefile").write_text("all:\n\techo hi\n")
        (tmp_path / "Dockerfile.dev").write_text("FROM python:3.12\n")
        (tmp_path / "app.env.example").write_text("PORT=8080\n")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, Indexer.DEFAULT_PATTERNS)
        names = {f.name for f in files}

        assert {
            "deploy.sh",
            "app.conf",
            "unit.service",
            "ci.yaml",
            "Makefile",
            "Dockerfile.dev",
            "app.env.example",
        } <= names

    def test_find_files_secret_names_never_indexed(self, mock_client, tmp_path):
        """Key material is excluded by name even when the pattern matches."""
        (tmp_path / "server.pem").write_text("cert")
        (tmp_path / "SERVER.KEY").write_text("key")
        (tmp_path / "id_rsa").write_text("private")
        (tmp_path / "id_ed25519.pub").write_text("public")
        (tmp_path / "tls").mkdir()
        (tmp_path / "tls" / "site.p12").write_text("bundle")
        (tmp_path / "main.py").write_text("# main")

        indexer = Indexer(mock_client)
        files = indexer._find_files(tmp_path, ["*"])
        names = {f.name for f in files}

        assert names == {"main.py"}
