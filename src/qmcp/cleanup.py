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

"""Cleanup module for removing stale vectors from Qdrant."""

import hashlib
import os
from pathlib import Path
from typing import Any

from .client import QdrantClientWrapper
from .filetypes import WATCHED_EXTENSIONS, is_secret_file, matches_text_name
from .logging_config import get_logger

# Directory names pruned during the walk. Exact-name mirror of the
# substring list in ``_should_ignore``, so ignored trees are never
# descended into; hidden directories (leading ".") are pruned separately.
IGNORED_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".git",
        ".pytest_cache",
        "node_modules",
        ".venv",
        "venv",
        ".mypy_cache",
        ".ruff_cache",
        ".idea",
        ".vscode",
    }
)


class CleanupManager:
    """Manages cleanup of stale vectors in Qdrant."""

    def __init__(self, qdrant_client: QdrantClientWrapper):
        self.qdrant = qdrant_client
        self.logger = get_logger(f"{__name__}.CleanupManager")

    def cleanup(
        self,
        collection: str,
        repo_path: str,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Clean up stale vectors.

        Compares files in the repository with vectors in Qdrant
        and removes vectors for files that no longer exist or have changed.

        Args:
            collection: Collection to clean
            repo_path: Path to the repository
            dry_run: If True, only report what would be deleted

        Returns:
            Cleanup results with counts
        """
        self.logger.info(f"Starting cleanup for collection '{collection}' (dry_run={dry_run})")

        # Get current files from filesystem
        current_files = self._get_current_files(repo_path)
        self.logger.debug(f"Found {len(current_files)} files in repository")

        current_hashes = {path: self._compute_hash(Path(path)) for path in current_files}

        # Get all points from Qdrant
        all_points = self.qdrant.get_all_points(collection)
        self.logger.debug(f"Found {len(all_points)} points in collection")

        # Categorize points
        to_delete = []
        to_update = []

        for point in all_points:
            payload = point.get("payload", {})
            file_path = payload.get("file_path", "")

            if not file_path:
                to_delete.append(point["id"])
                continue

            # File no longer exists
            if file_path not in current_files:
                to_delete.append(point["id"])
                continue

            # File has changed
            stored_hash = payload.get("content_hash", "")
            current_hash = current_hashes.get(file_path, "")

            if stored_hash != current_hash:
                to_update.append(file_path)

        if not dry_run:
            # Delete stale points
            if to_delete:
                self.qdrant.delete_points(collection, to_delete)

        self.logger.info(
            f"Cleanup complete: {len(to_delete)} to delete, "
            f"{len(to_update)} to update, {len(all_points) - len(to_delete)} kept"
        )

        return {
            "dry_run": dry_run,
            "total_points": len(all_points),
            "files_in_repo": len(current_files),
            "to_delete": len(to_delete),
            "to_update": len(to_update),
            "kept": len(all_points) - len(to_delete),
            "deleted_ids": to_delete if dry_run else [],
        }

    def _get_current_files(self, repo_path: str) -> set[str]:
        """Get all indexable files from repository.

        A single ``os.walk`` collects every file whose suffix or name
        matches the shared filetypes registry - one traversal regardless
        of how many formats are supported (the per-extension ``rglob``
        loop this replaces walked the whole tree once per extension).

        Args:
            repo_path: Repository root path

        Returns:
            Paths of files that the indexer could have indexed
        """
        path = Path(repo_path)
        if not path.exists():
            return set()

        files: set[str] = set()

        def _on_walk_error(error: OSError) -> None:
            self.logger.debug(f"Error while scanning {error.filename}: {error}")

        for dirpath, dirnames, filenames in os.walk(path, onerror=_on_walk_error):
            # Prune ignored/hidden directories in place so their trees are
            # never descended into.
            dirnames[:] = [
                name
                for name in dirnames
                if name not in IGNORED_DIR_NAMES and not name.startswith(".")
            ]
            for filename in filenames:
                file_path = Path(dirpath) / filename
                if self._is_indexable_file(file_path):
                    files.add(str(file_path))

        return files

    def _is_indexable_file(self, file_path: Path) -> bool:
        """Check whether a file is indexable and not to be ignored.

        Applies the same rules as the indexer's discovery: watched
        suffixes or plain-text name patterns, no hidden files, no key
        material by name, and the legacy substring ignore list.

        Args:
            file_path: Candidate file path

        Returns:
            True when the file belongs in the comparison set
        """
        if not self._should_ignore(file_path):
            return file_path.suffix in WATCHED_EXTENSIONS or matches_text_name(file_path.name)
        return False

    def _should_ignore(self, file_path: Path) -> bool:
        """Check if file should be ignored."""
        path_str = str(file_path)

        ignore_patterns = [
            "__pycache__",
            ".git",
            ".pytest_cache",
            "node_modules",
            ".venv",
            "venv",
            ".mypy_cache",
            ".ruff_cache",
            ".idea",
            ".vscode",
        ]

        for pattern in ignore_patterns:
            if pattern in path_str:
                return True

        # Ignore hidden files
        if file_path.name.startswith("."):
            return True

        # Ignore key material and credentials by name
        if is_secret_file(file_path.name):
            return True

        return False

    def _compute_hash(self, file_path: Path) -> str:
        """Compute SHA256 hash of file content."""
        try:
            content = file_path.read_bytes()
            return hashlib.sha256(content).hexdigest()
        except (OSError, UnicodeDecodeError):
            return ""
