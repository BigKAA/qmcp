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

"""Code indexer for qmcp."""

import hashlib
import os
import time
import uuid
from pathlib import Path
from typing import Any

from pathspec import GitIgnoreSpec

from .client import QdrantClientWrapper
from .filetypes import (
    DEFAULT_INDEX_PATTERNS,
    MAX_INDEXABLE_FILE_BYTES,
    is_minified_lines,
    is_secret_file,
)
from .locking import resolve_lock_dir, try_singleflight
from .logging_config import get_logger
from .parser import find_parser

# Directory names that are never entered during file discovery, even when no
# .gitignore says so. This implements the AGENTS.md contract that the indexer
# automatically excludes dependencies (node_modules/, vendor/, .venv/, venv/),
# build artifacts (build/, dist/), caches (__pycache__/, .pytest_cache/,
# .mypy_cache/, .ruff_cache/) and IDE settings (.idea/, .vscode/). Hidden
# directories (leading ".") are pruned separately during the walk, so .git and
# friends are covered twice. The list lives in the indexer on purpose:
# watcher.py and cleanup.py intentionally cover a smaller set, and widening
# their lists would change their documented behavior.
EXCLUDED_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".git",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".idea",
        ".vscode",
        "node_modules",
        ".venv",
        "venv",
        "vendor",
        "build",
        "dist",
    }
)


class Indexer:
    """Indexes code files into Qdrant vector database."""

    # Kept as a copy so callers mutating their instance attribute cannot
    # change the shared default; the canonical list lives in filetypes.py.
    DEFAULT_PATTERNS = list(DEFAULT_INDEX_PATTERNS)

    # Files above this size are skipped before parsing (shared garbage
    # gate, see filetypes.py).
    max_file_bytes = MAX_INDEXABLE_FILE_BYTES

    def __init__(
        self,
        qdrant_client: QdrantClientWrapper,
        batch_size: int = 50,
    ):
        self.qdrant = qdrant_client
        self.batch_size = batch_size
        self.logger = get_logger(f"{__name__}.Indexer")
        self._lock_dir = resolve_lock_dir()

    @staticmethod
    def _resolve_lock_dir() -> Path:
        """Directory for cross-process index locks.

        Kept as a thin alias for backwards compatibility; the canonical
        implementation moved to :func:`qmcp.locking.resolve_lock_dir` so the
        watcher and lifecycle guards share the same directory.
        """
        return resolve_lock_dir()

    def index_file(self, path: str, collection: str = "code") -> dict[str, Any]:
        """Index a single file.

        Counterpart to ``index_directory`` for watch events: touching one
        file must not walk (and hash) its whole parent directory.

        Args:
            path: File path to index
            collection: Target collection name

        Returns:
            Indexing result with ``status`` and ``points``
        """
        file_path = Path(path)
        self.logger.debug(f"Indexing single file {file_path} into collection {collection}")

        if not file_path.is_file():
            self.logger.debug(f"Watch target is not a file anymore: {path}")
            return {"status": "skipped", "points": 0}

        # Ensure collection exists (watch events may arrive before any
        # directory-level indexing has created it).
        if not self.qdrant.collection_exists(collection):
            self.logger.debug(f"Creating collection {collection}")
            self.qdrant.create_collection(collection)

        return self._index_file(file_path, collection)

    def delete_file(self, path: str, collection: str = "code") -> dict[str, Any]:
        """Remove every indexed point of a file.

        Counterpart to ``index_file`` for "deleted" watch events: without it,
        points of deleted files linger in Qdrant forever and search keeps
        returning pointers to files nothing can read.

        Args:
            path: File path whose points should be removed
            collection: Collection to clean

        Returns:
            Result with ``status`` ("deleted" / "skipped" / "not_indexed")
            and the number of removed ``points``
        """
        file_path = Path(path)
        self.logger.debug(f"Deleting points of {file_path} from collection {collection}")

        # Guard against races: if the file reappeared (atomic save, quick
        # recreate), a create/modify event will (re)index it - deleting its
        # live points now would drop a valid index.
        if file_path.exists():
            self.logger.debug(f"Watch target exists again, not deleting: {path}")
            return {"status": "skipped", "points": 0}

        existing_points = self._get_file_points(collection, str(file_path))
        if not existing_points:
            return {"status": "not_indexed", "points": 0}

        try:
            self.qdrant.delete_points_by_path(collection, str(file_path))
        except Exception as e:
            self.logger.warning(f"Failed to delete points for {file_path}: {e}")
            return {"status": "error", "points": 0, "error": str(e)}

        self.logger.info(f"Deleted {len(existing_points)} points of {file_path}")
        return {"status": "deleted", "points": len(existing_points)}

    def index_directory(
        self,
        path: str,
        collection: str = "code",
        patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        """Index all files in a directory.

        Args:
            path: Directory path to index
            collection: Target collection name
            patterns: File patterns to include

        Returns:
            Indexing results
        """
        self.logger.info(f"Starting indexing of {path} into collection {collection}")
        start_time = time.time()
        path_obj = Path(path)

        if not path_obj.exists():
            self.logger.error(f"Path does not exist: {path}")
            return {
                "files_processed": 0,
                "points_added": 0,
                "error": f"Path does not exist: {path}",
            }

        # Ensure collection exists
        if not self.qdrant.collection_exists(collection):
            self.logger.debug(f"Creating collection {collection}")
            self.qdrant.create_collection(collection)

        # Find all matching files
        files = self._find_files(path_obj, patterns or self.DEFAULT_PATTERNS)
        self.logger.debug(f"Found {len(files)} files to index")

        # Parse and index files
        files_processed = 0
        points_added = 0
        points_updated = 0

        for file_path in files:
            result = self._index_file(file_path, collection)
            if result["status"] == "added":
                points_added += result["points"]
            elif result["status"] == "updated":
                points_updated += result["points"]
            files_processed += 1

        duration = time.time() - start_time
        self.logger.info(
            f"Indexing complete: {files_processed} files, "
            f"{points_added} points added, {points_updated} updated "
            f"in {duration:.2f}s"
        )

        return {
            "files_processed": files_processed,
            "points_added": points_added,
            "points_updated": points_updated,
            "duration_seconds": round(duration, 2),
        }

    def _find_files(self, path: Path, patterns: list[str]) -> list[Path]:
        """Find all files matching patterns, respecting .gitignore.

        Discovery is a single top-down ``os.walk`` over the indexed root. The
        walker prunes ``dirnames`` in place, so it never descends into
        directories that are hard-excluded (see ``EXCLUDED_DIR_NAMES``),
        hidden (leading ``.``) or ignored by any applicable ``.gitignore`` -
        large ignored trees (``.venv``, ``node_modules``) are not even
        stat'ed. The root itself is never pruned, even when its own name is
        hidden.

        ``.gitignore`` rules follow git semantics:

        - rules are collected from every visited directory (nested files)
          and from all directories above the root;
        - each file's rules apply relative to its own directory;
        - within one file the last matching rule wins, and a deeper
          ``.gitignore`` overrides shallower files;
        - ``!`` negation is honored, but a directory excluded by a rule is
          pruned entirely, so files inside it cannot be re-included (as in
          git);
        - missing files, absent git and unreadable files are not errors.

        Hidden files (``.env``, ``.gitignore``, swap files, ...) are never
        returned, and neither are files whose name looks like key material
        or credentials (``server.pem``, ``id_rsa``, ... - see
        ``filetypes.SECRET_FILE_PATTERNS``), so secrets cannot reach the
        index even when an include pattern would match them.

        Args:
            path: Root directory to scan
            patterns: Include patterns, matched gitignore-style against the
                root-relative POSIX path: ``*.py`` matches by extension at
                any depth, an exact name without ``/`` or ``*`` (e.g.
                ``AGENTS.md``) matches at any depth, ``*`` matches every
                file, and patterns containing ``/`` match the root-relative
                path (``etc/*.conf``, ``src/**/*.py``). Empty patterns are
                ignored.

        Returns:
            Sorted list of unique regular file paths (absolute, normalized).
        """
        root = Path(os.path.abspath(path))

        # Include patterns reuse gitignore (gitwildmatch) semantics relative
        # to the root, so extension, exact-name, "*" and path patterns all
        # work as documented. A negation pattern ("!") excludes its matches.
        include_patterns = [p for p in patterns if p and p.strip()]
        if not include_patterns:
            return []
        # GitIgnoreSpec.from_lines picks the right pattern class per pathspec
        # version when no factory is given (gitwildmatch in 0.12, gitignore in
        # 1.x) - identical gitignore semantics on both.
        include_spec = GitIgnoreSpec.from_lines(include_patterns)

        # .gitignore rules per directory, keyed by absolute path string.
        # Ancestors above the root are preloaded; every visited directory
        # fills its entry while walking (top-down walk guarantees a file's
        # whole directory chain up to the root is already loaded).
        specs: dict[str, GitIgnoreSpec | None] = {}

        # Directories above the root (deepest first) paired with the root's
        # path relative to them: prepending this prefix turns a root-relative
        # path into a path relative to that ancestor's .gitignore rules.
        ancestors: list[tuple[str, str]] = []
        prefix = root.name
        parent = root.parent
        while parent != parent.parent:
            ancestors.append((str(parent), prefix))
            prefix = f"{parent.name}/{prefix}"
            parent = parent.parent
        for ancestor, _ in ancestors:
            specs[ancestor] = self._load_gitignore_spec(Path(ancestor))

        def _is_ignored(rel: str, parent_dir: Path, is_dir: bool) -> bool:
            """Evaluate .gitignore rules for one path, deepest level first.

            The closest .gitignore (the path's own directory, then upward
            through the chain to the root, then the ancestors above it) that
            has a matching rule decides; when no rule matches anywhere the
            path is kept.

            Args:
                rel: Path relative to the root (POSIX, no trailing slash)
                parent_dir: Absolute path of the directory containing rel
                is_dir: Whether rel names a directory

            Returns:
                True when a matching rule says "ignore".
            """
            marker = "/" if is_dir else ""
            rel_to_dir = f"{rel.rsplit('/', 1)[-1]}{marker}"
            current = parent_dir
            while True:
                spec = specs.get(str(current))
                if spec is not None:
                    decision = spec.check_file(rel_to_dir).include
                    if decision is not None:
                        return decision
                if current == root:
                    break
                rel_to_dir = f"{current.name}/{rel_to_dir}"
                current = current.parent
            for ancestor, ancestor_prefix in ancestors:
                spec = specs.get(ancestor)
                if spec is not None:
                    decision = spec.check_file(f"{ancestor_prefix}/{rel}{marker}").include
                    if decision is not None:
                        return decision
            return False

        def _on_walk_error(error: OSError) -> None:
            self.logger.debug(f"Error while scanning {error.filename}: {error}")

        files: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_error):
            directory = Path(dirpath)
            specs[str(directory)] = self._load_gitignore_spec(directory)

            rel_dir = directory.relative_to(root)
            rel_parts = () if rel_dir == Path(".") else rel_dir.parts

            # Prune directories in place (top-down walk) so the walker never
            # descends into excluded or ignored trees.
            dirnames[:] = [
                name
                for name in dirnames
                if name not in EXCLUDED_DIR_NAMES
                and not name.startswith(".")
                and not _is_ignored("/".join((*rel_parts, name)), directory, is_dir=True)
            ]

            for name in filenames:
                if name.startswith("."):
                    # Hidden files are never indexed (.env, swap files, ...).
                    continue
                if is_secret_file(name):
                    # Key material and credentials by name (id_rsa, *.pem,
                    # ...) are never indexed, pattern or not.
                    continue
                rel = "/".join((*rel_parts, name))
                if include_spec.check_file(rel).include is not True:
                    continue
                if _is_ignored(rel, directory, is_dir=False):
                    continue
                candidate = directory / name
                if candidate.is_file():
                    files.append(candidate)

        return sorted(files)

    def _load_gitignore_spec(self, directory: Path) -> GitIgnoreSpec | None:
        """Load one directory's .gitignore as a compiled gitwildmatch spec.

        Args:
            directory: Directory that may contain a .gitignore file

        Returns:
            The compiled spec, or None when the file is missing, has no
            effective rules or cannot be read (.gitignore is optional and
            absent git must never break indexing).
        """
        try:
            with open(directory / ".gitignore", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return None
        except OSError as e:
            self.logger.warning(f"Failed to read {directory / '.gitignore'}: {e}")
            return None

        # Strip comments and blank lines so they cannot take part in the
        # last-matching-rule-wins decision. Line endings are removed only;
        # trailing whitespace stays because an escaped trailing space is
        # meaningful in gitignore patterns.
        rules = []
        for line in lines:
            rule = line.rstrip("\r\n")
            if not rule or rule.startswith("#"):
                continue
            rules.append(rule)
        if not rules:
            return None

        self.logger.debug(f"Loaded .gitignore for {directory} ({len(rules)} rules)")
        return GitIgnoreSpec.from_lines(rules)

    def _index_file(self, file_path: Path, collection: str) -> dict[str, Any]:
        """Index a single file."""
        parser = find_parser(file_path)

        if not parser:
            return {"status": "skipped", "points": 0}

        # Garbage gates shared by every parser (issue #5): oversized files
        # and minified bundles are useless as embeddings and pollute search
        # results. Reading here (not inside the parser) applies the gates
        # uniformly - .js bundles would otherwise still be indexed by the
        # tree-sitter parser.
        try:
            if file_path.stat().st_size > self.max_file_bytes:
                return {"status": "skipped", "points": 0}
            content = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return {"status": "skipped", "points": 0}
        if is_minified_lines(content.split("\n")):
            return {"status": "skipped", "points": 0}

        # Parse file
        chunks = parser.parse_content(content, str(file_path))
        if not chunks:
            return {"status": "skipped", "points": 0}

        # Get existing file hash
        current_hash = self._compute_file_hash(file_path)

        # Check if file needs updating
        existing_points = self._get_file_points(collection, str(file_path))

        if existing_points:
            existing_hash = existing_points[0].get("payload", {}).get("content_hash", "")
            if existing_hash == current_hash:
                return {"status": "unchanged", "points": 0}

        # Single-flight: several qmcp processes may watch the same tree and
        # react to the same change. The first one embeds and uploads; the
        # rest skip - the winner's upload is visible to everyone.
        with try_singleflight(f"{collection}:{file_path}", self._lock_dir) as acquired:
            if not acquired:
                self.logger.debug(f"Skipping {file_path}: another process is indexing it")
                return {"status": "skipped_locked", "points": 0}

            # Re-check under the lock: the winner may have uploaded the new
            # content while this process was waiting for the change event.
            existing_points = self._get_file_points(collection, str(file_path))
            if existing_points:
                existing_hash = existing_points[0].get("payload", {}).get("content_hash", "")
                if existing_hash == current_hash:
                    return {"status": "unchanged", "points": 0}

                # Chunk IDs are derived from (file, name, line_start), so a changed
                # file may produce a different chunk set (e.g. re-sectioned
                # markdown). Delete stale points first to avoid duplicates.
                try:
                    self.qdrant.delete_points(
                        collection, [str(point["id"]) for point in existing_points]
                    )
                except Exception as e:
                    self.logger.warning(f"Failed to delete stale points for {file_path}: {e}")

            # Prepare points for upsert
            points = []
            for chunk in chunks:
                point = {
                    "id": str(
                        uuid.uuid5(
                            uuid.NAMESPACE_DNS, f"{file_path}:{chunk.name}:{chunk.line_start}"
                        )
                    ),
                    "content": chunk.content,
                    "payload": {
                        "file_path": str(file_path),
                        "content_hash": current_hash,
                        "type": chunk.chunk_type,
                        "name": chunk.name,
                        "docstring": chunk.docstring,
                        "line_start": chunk.line_start,
                        "line_end": chunk.line_end,
                        # Extended metadata for structured filtering
                        "signature": chunk.signature,
                        "symbol_names": chunk.symbol_names,
                        "imports": chunk.imports,
                        "language": chunk.language,
                    },
                }
                points.append(point)

            # Upsert points
            if points:
                self.qdrant.upsert(collection, points, self.batch_size)

            status = "updated" if existing_points else "added"
            return {"status": status, "points": len(points)}

    def _compute_file_hash(self, file_path: Path) -> str:
        """Compute SHA256 hash of file content."""
        content = file_path.read_bytes()
        return hashlib.sha256(content).hexdigest()

    def _get_file_points(self, collection: str, file_path: str) -> list[dict]:
        """Get existing points for a file.

        Delegates to the client's filtered scroll so only this file's points
        cross the network (``get_all_points`` would download the entire
        collection on every per-file hash check).
        """
        try:
            return self.qdrant.get_file_points(collection, file_path)
        except Exception as e:
            # A missing collection (or transient error) must not break the
            # indexing pass - treat the file as new.
            self.logger.debug(f"Could not fetch points for {file_path}: {e}")
            return []

    def full_reindex(
        self,
        path: str,
        collection: str = "code",
        patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        """Perform full reindex - delete and recreate collection.

        Args:
            path: Directory path
            collection: Collection name
            patterns: File patterns

        Returns:
            Indexing results
        """
        # Delete existing collection
        if self.qdrant.collection_exists(collection):
            self.qdrant.delete_collection(collection)

        # Recreate and index
        return self.index_directory(path, collection, patterns)

    def incremental_reindex(
        self,
        path: str,
        collection: str = "code",
        patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        """Perform incremental reindex - only new/changed files.

        This is the same as index_directory since it already checks hashes.
        """
        return self.index_directory(path, collection, patterns)
