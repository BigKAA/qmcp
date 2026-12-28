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

"""MCP Server for Qdrant - main entry point."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from .__init__ import __version__
from .cleanup import CleanupManager
from .client import QdrantClientWrapper, QdrantConnectionError
from .config import get_settings
from .diagnostics import DiagnosticsManager
from .filetypes import DEFAULT_INDEX_PATTERNS
from .indexer import Indexer
from .locking import resolve_lock_dir
from .logging_config import get_logger, init_logging
from .orphan import start_idle_guard, start_orphan_guard, start_replacement_guard
from .watcher import AsyncWatcher

# Initialize logging
init_logging()
logger = get_logger(__name__)


# Get settings
settings = get_settings()

# Global state
_qdrant_client: QdrantClientWrapper | None = None
_indexer: Indexer | None = None
_cleanup_manager: CleanupManager | None = None
_watcher: AsyncWatcher | None = None
_watch_paths: list[str] = settings.watch_paths

# Client-activity tracking, the liveness signal for the stdio self-termination
# guards (see qmcp.orphan). One monotonic timestamp plus two in-flight
# counters; everything runs on the single event loop, so no locking needed.
_last_activity_monotonic: float = time.monotonic()
_active_requests: int = 0
_indexing_in_progress: int = 0


class _ActivityMiddleware:
    """MCP middleware recording every inbound message as client activity.

    Wraps all requests and notifications (initialize, pings, tool calls...),
    so even a silent-but-alive connection keeps the idle guard at bay, while
    an abandoned one (no messages at all) lets the server exit. Also counts
    in-flight requests so a long tool call is never mistaken for idleness.
    """

    async def __call__(self, ctx, call_next):  # noqa: ANN001 - SDK protocol types
        global _last_activity_monotonic, _active_requests
        _last_activity_monotonic = time.monotonic()
        _active_requests += 1
        try:
            return await call_next(ctx)
        finally:
            _active_requests -= 1


def _idle_seconds() -> float:
    """Seconds since the last inbound MCP message."""
    return time.monotonic() - _last_activity_monotonic


def _is_active() -> bool:
    """Whether a client request or an indexing task is in flight.

    The idle guard must never cut short work it observes as silence.
    """
    return _active_requests > 0 or _indexing_in_progress > 0


def _normalize_watch_paths(paths: list[str]) -> list[str]:
    """Normalize watch paths, remove duplicates, and preserve order.

    Args:
        paths: Raw watch paths provided by configuration or tool calls

    Returns:
        Normalized absolute paths with duplicates removed
    """
    normalized_paths: list[str] = []
    seen_paths: set[str] = set()

    for raw_path in paths:
        if not raw_path:
            continue

        normalized_path = str(Path(raw_path).expanduser().resolve())
        if normalized_path in seen_paths:
            continue

        normalized_paths.append(normalized_path)
        seen_paths.add(normalized_path)

    return normalized_paths


def _split_existing_watch_paths(paths: list[str]) -> tuple[list[str], list[str]]:
    """Split requested watch paths into existing and missing paths.

    Args:
        paths: Normalized watch paths to validate

    Returns:
        Tuple of (existing_paths, missing_paths)
    """
    existing_paths: list[str] = []
    missing_paths: list[str] = []

    for path in _normalize_watch_paths(paths):
        if Path(path).exists():
            existing_paths.append(path)
        else:
            missing_paths.append(path)

    return existing_paths, missing_paths


async def _handle_watch_change(path: str, event_type: str) -> None:
    """Handle a filesystem change event and trigger incremental indexing.

    Created/modified events index exactly the changed file. Indexing its
    parent directory here (an earlier approach) re-hashed every sibling on
    each keystroke-debounced save, multiplied by every watching qmcp
    process. Deleted events remove the file's points so search stops
    returning pointers to files that no longer exist.

    Args:
        path: Changed filesystem path
        event_type: Type of filesystem event
    """
    indexer = get_indexer()
    extension = Path(path).suffix
    # Markdown stays the only "docs" content; plain-text configs and
    # scripts (PlainTextParser formats) are searchable code.
    collection = "docs" if extension == ".md" else "code"

    logger.info("Processing watch event '%s' for %s", event_type, path)

    global _indexing_in_progress
    _indexing_in_progress += 1
    try:
        if event_type == "deleted":
            indexer.delete_file(path=path, collection=collection)
            return

        indexer.index_file(
            path=path,
            collection=collection,
        )
    finally:
        _indexing_in_progress -= 1


# Fire-and-forget deletion tasks; a module-level set keeps them alive until
# done (asyncio only keeps weak references to running tasks).
_stale_cleanup_tasks: set[asyncio.Task] = set()


def _is_stale_local_hit(file_path: str, watch_roots: list[str]) -> bool:
    """Check whether a search hit points to a locally deleted file.

    Only paths under one of the watched roots are judged: the Qdrant instance
    may be shared, and a path indexed on another machine is always "missing"
    here - dropping or deleting those points would corrupt someone else's
    index.

    Args:
        file_path: Absolute file path from the hit payload
        watch_roots: Normalized absolute roots this server watches

    Returns:
        True when the file lives under a watched root but is gone from disk
    """
    if not file_path:
        return False

    for root in watch_roots:
        if file_path.startswith(root.rstrip("/") + "/"):
            return not Path(file_path).exists()

    return False


def _drop_stale_hits(results: list[dict[str, Any]], collection: str) -> list[dict[str, Any]]:
    """Filter deleted-file hits out of search results and schedule cleanup.

    Synchronous part of lazy self-healing: hits that point to files deleted
    while no watcher was running are useless to the caller, so they never
    reach the response; their points are removed in the background.

    Args:
        results: Raw search results
        collection: Collection the results came from

    Returns:
        Results without stale hits
    """
    watch_roots = _watch_paths
    kept: list[dict[str, Any]] = []
    stale_paths: set[str] = set()

    for item in results:
        file_path = item.get("file_path", "")
        if _is_stale_local_hit(file_path, watch_roots):
            stale_paths.add(file_path)
        else:
            kept.append(item)

    if stale_paths:
        logger.info(
            "Dropping %d stale hit(s) in '%s' (deleted files): %s",
            len(stale_paths),
            collection,
            sorted(stale_paths),
        )
        _schedule_stale_cleanup(collection, sorted(stale_paths))

    return kept


def _schedule_stale_cleanup(collection: str, file_paths: list[str]) -> None:
    """Delete points of deleted files in a background task.

    Deletion runs off the search request path - a read tool must not mutate
    the database synchronously, and the caller should not wait for it.

    Args:
        collection: Collection to clean
        file_paths: Deleted file paths whose points should go
    """

    async def _delete_stale() -> None:
        global _indexing_in_progress
        _indexing_in_progress += 1
        try:
            indexer = get_indexer()
            for file_path in file_paths:
                result = indexer.delete_file(file_path, collection)
                logger.debug("Background cleanup of %s: %s", file_path, result)
        finally:
            _indexing_in_progress -= 1

    task = asyncio.create_task(_delete_stale())
    _stale_cleanup_tasks.add(task)
    task.add_done_callback(_stale_cleanup_tasks.discard)


async def _stop_watcher() -> None:
    """Stop the active watcher if it is running."""
    global _watcher

    if _watcher and _watcher.is_running:
        await _watcher.stop()

    _watcher = None


async def _start_watcher(paths: list[str]) -> dict[str, Any]:
    """Start watcher for the given set of paths.

    Args:
        paths: Paths that should be watched

    Returns:
        Status payload describing active and skipped paths
    """
    global _watcher, _watch_paths

    valid_paths, skipped_paths = _split_existing_watch_paths(paths)

    if not valid_paths:
        await _stop_watcher()
        _watch_paths = []

        return {
            "status": "skipped",
            "watching": [],
            "skipped_paths": skipped_paths,
            "message": "No existing watch paths were provided.",
        }

    await _stop_watcher()

    _watcher = AsyncWatcher(
        valid_paths,
        _handle_watch_change,
        debounce_seconds=settings.debounce_seconds,
        lock_dir=resolve_lock_dir(),
    )
    await _watcher.start()
    _watch_paths = valid_paths

    logger.info("Started watcher for %d path(s): %s", len(valid_paths), valid_paths)

    return {
        "status": "started",
        "watching": valid_paths,
        "skipped_paths": skipped_paths,
    }


async def _ensure_watcher_started(paths: list[str]) -> dict[str, Any]:
    """Ensure watcher is running for the provided paths.

    Args:
        paths: Target watch paths after normalization

    Returns:
        Status payload describing whether watcher was started, restarted, or reused
    """
    global _watcher

    normalized_paths = _normalize_watch_paths(paths)
    valid_paths, skipped_paths = _split_existing_watch_paths(normalized_paths)
    watcher_was_running = _watcher is not None and _watcher.is_running

    if _watcher and _watcher.is_running and _watch_paths == valid_paths:
        return {
            "status": "already_running",
            "watching": valid_paths,
            "skipped_paths": skipped_paths,
        }

    result = await _start_watcher(normalized_paths)
    if result["status"] == "started" and watcher_was_running:
        result["status"] = "restarted"

    return result


def _resolve_watch_autostart() -> bool:
    """Decide whether the watcher starts with the server process.

    Policy (CPU overheat incident, 2026-11-27): a shared HTTP daemon is the
    single machine-wide indexer, so it must start watching immediately; a
    per-connection stdio server must not - every client would spawn its own
    poller - so stdio instances enable watching explicitly via
    ``qdrant_watch_ensure`` (the documented agent workflow). The
    ``WATCH_AUTOSTART`` setting overrides the policy in either direction.

    Returns:
        Whether to start the watcher for configured WATCH_PATHS on startup.
    """
    if settings.watch_autostart is not None:
        return settings.watch_autostart
    return settings.transport != "stdio"


@asynccontextmanager
async def app_lifespan(_server: MCPServer) -> AsyncIterator[dict[str, Any]]:
    """Manage watcher and self-termination-guard lifecycle.

    On startup the server attempts to enable automatic indexing for configured
    WATCH_PATHS - for stdio transports only when WATCH_AUTOSTART forces it
    (see ``_resolve_watch_autostart``). This is best-effort so the MCP server
    can still start even if no valid filesystem paths are configured.

    The stdio self-termination guards (see qmcp.orphan) bound the server's
    lifetime: the process exits when the parent client dies (orphan), when
    the connection has been silent past the idle timeout, or when a newer
    sibling from the same client has replaced it. Under HTTP transports the
    daemon's lifetime belongs to its service manager, so the guards stay off.
    """
    if _resolve_watch_autostart():
        configured_paths = _normalize_watch_paths(settings.watch_paths)

        try:
            startup_result = await _ensure_watcher_started(configured_paths)
            if startup_result["status"] == "skipped":
                logger.warning(
                    "Automatic indexing was not enabled on startup. Invalid watch paths: %s",
                    startup_result.get("skipped_paths", []),
                )
        except Exception as exc:
            logger.exception("Failed to start watcher during MCP startup: %s", exc)
    else:
        logger.info(
            "Watcher autostart disabled for transport=%s; call qdrant_watch_ensure "
            "to enable watching for a workspace",
            settings.transport,
        )

    guard_task = start_orphan_guard(shutdown=_stop_watcher)
    idle_task = start_idle_guard(
        shutdown=_stop_watcher,
        timeout_seconds=settings.idle_timeout_seconds,
        idle_seconds=_idle_seconds,
        is_active=_is_active,
    )
    replacement_task = start_replacement_guard(
        shutdown=_stop_watcher,
        registry_dir=resolve_lock_dir(),
        grace_seconds=settings.replacement_grace_seconds,
        idle_seconds=_idle_seconds,
    )

    try:
        yield {}
    finally:
        for task in (guard_task, idle_task, replacement_task):
            if task is not None:
                task.cancel()
        try:
            await _stop_watcher()
        except Exception as exc:
            logger.exception("Failed to stop watcher during MCP shutdown: %s", exc)


# Initialize MCP server (SDK v2: MCPServer replaces FastMCP).
# Transport options (host, port, json_response) are passed to run() instead
# of the constructor - see __main__.py and main.py.
# version= populates serverInfo in the initialize response.
# middleware= records every inbound message as client activity for the
# stdio idle/replacement guards.
mcp = MCPServer(
    "Qdrant Vector Search",
    version=__version__,
    lifespan=app_lifespan,
    middleware=(_ActivityMiddleware(),),
)


def get_qdrant_client() -> QdrantClientWrapper:
    """Get or create Qdrant client."""
    global _qdrant_client
    if _qdrant_client is None:
        logger.info("Creating new Qdrant client")
        _qdrant_client = QdrantClientWrapper()
        _qdrant_client.connect()
    return _qdrant_client


def get_indexer() -> Indexer:
    """Get or create indexer."""
    global _indexer
    if _indexer is None:
        client = get_qdrant_client()
        _indexer = Indexer(client, batch_size=settings.batch_size)
    return _indexer


def get_cleanup_manager() -> CleanupManager:
    """Get or create cleanup manager."""
    global _cleanup_manager
    if _cleanup_manager is None:
        client = get_qdrant_client()
        _cleanup_manager = CleanupManager(client)
    return _cleanup_manager


def get_diagnostics_manager() -> DiagnosticsManager:
    """Get or create diagnostics manager."""
    client = get_qdrant_client()
    return DiagnosticsManager(client)


# ============================================================================
# TOOLS
# ============================================================================


@mcp.tool()
async def qdrant_search(
    query: str = Field(..., description="Search query text"),
    collection: str = Field(
        ..., description="Collection name to search in (use project-specific name to isolate data)"
    ),
    limit: int = Field(default=5, ge=1, le=100, description="Maximum number of results"),
    score_threshold: float = Field(
        default=0.7, ge=0.0, le=1.0, description="Minimum score threshold"
    ),
    chunk_type: str | None = Field(
        default=None,
        description="Filter by chunk type (e.g., 'function_def', 'class_def', 'document')",
    ),
    symbol_name: str | None = Field(
        default=None,
        description="Filter by exact symbol name (function, class, variable name)",
    ),
    language: str | None = Field(
        default=None,
        description="Filter by programming language (e.g., 'python', 'go', 'javascript')",
    ),
) -> list[dict[str, Any]]:
    """Search for similar code or documentation using semantic search.

    This tool performs vector search in Qdrant to find relevant code snippets
    or documentation based on semantic similarity to the query.

    Use optional filters to narrow down results:
    - chunk_type: Find only specific code constructs (function_def, class_def, etc.)
    - symbol_name: Find exact symbol by name (e.g., 'get_user', 'MyClass')
    - language: Find only files of a specific language
    """
    try:
        client = get_qdrant_client()
        results = client.search(
            collection=collection,
            query=query,
            limit=limit,
            score_threshold=score_threshold,
            chunk_type=chunk_type,
            symbol_name=symbol_name,
            language=language,
        )
        # Lazy self-healing: never return pointers to locally deleted files;
        # their points are cleaned up in the background.
        return _drop_stale_hits(results, collection)
    except QdrantConnectionError as e:
        return [{"error": str(e)}]


@mcp.tool()
async def qdrant_index_directory(
    path: str = Field(..., description="Directory path to index"),
    collection: str = Field(
        ...,
        description="Collection name to index into (use unique name per project for data isolation)",
    ),
    patterns: list[str] = Field(
        default=list(DEFAULT_INDEX_PATTERNS),
        description=(
            "File patterns to include; gitignore-style: '*.py' matches by extension at "
            "any depth, an exact name without '/' or '*' (e.g. 'AGENTS.md') matches at "
            "any depth, '*' matches every file, and a pattern with '/' matches the path "
            "relative to the indexed root (e.g. 'etc/*.conf', 'src/**/*.py')"
        ),
    ),
) -> dict[str, Any]:
    """Index a directory of code or documentation into Qdrant.

    This tool parses source files and adds their content as vectors
    to the specified collection for semantic search.
    """
    try:
        indexer = get_indexer()
        result = indexer.index_directory(
            path=path,
            collection=collection,
            patterns=patterns,
        )
        return result
    except Exception as e:
        return {"error": str(e), "files_processed": 0}


@mcp.tool()
async def qdrant_reindex(
    path: str = Field(..., description="Directory path to reindex"),
    collection: str = Field(..., description="Collection name to reindex"),
    mode: str = Field(default="incremental", description="Reindex mode: 'full' or 'incremental'"),
) -> dict[str, Any]:
    """Reindex a directory - either full rebuild or incremental update.

    Full mode deletes the collection and recreates it from scratch.
    Incremental mode only updates changed files.
    """
    try:
        indexer = get_indexer()

        if mode == "full":
            result = indexer.full_reindex(path, collection)
        else:
            result = indexer.incremental_reindex(path, collection)

        return result
    except Exception as e:
        return {"error": str(e), "files_processed": 0}


@mcp.tool()
async def qdrant_list_collections() -> list[str]:
    """List all collections in Qdrant."""
    try:
        client = get_qdrant_client()
        return client.get_collections()
    except Exception:
        return []


@mcp.tool()
async def qdrant_get_collection_info(
    name: str = Field(..., description="Collection name"),
) -> dict[str, Any]:
    """Get information about a collection."""
    try:
        client = get_qdrant_client()
        return client.get_collection_info(name)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_delete_collection(
    name: str = Field(..., description="Collection name to delete"),
) -> dict[str, str]:
    """Delete a collection from Qdrant."""
    try:
        client = get_qdrant_client()
        client.delete_collection(name)
        return {"status": "deleted", "collection": name}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_watch_start(
    paths: list[str] = Field(..., description="Paths to watch for changes"),
) -> dict[str, Any]:
    """Start watching paths for file changes and auto-reindex.

    This enables live updates - files are reindexed when modified.
    """
    try:
        return await _start_watcher(paths)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_watch_ensure(
    paths: list[str] = Field(..., description="Workspace paths that must be watched"),
    include_existing: bool = Field(
        default=True,
        description="Keep paths that are already being watched by the running server",
    ),
    include_configured: bool = Field(
        default=True,
        description="Keep paths configured through WATCH_PATHS on server startup",
    ),
) -> dict[str, Any]:
    """Ensure watcher is active for the current workspace without dropping other projects.

    This tool is designed for OpenCode sessions where one global MCP server is
    shared across multiple repositories. It merges workspace paths with the
    configured and/or currently watched paths and only restarts the watcher when
    the effective watch set changes.
    """
    requested_paths: list[str] = []

    if include_configured:
        requested_paths.extend(settings.watch_paths)
    if include_existing:
        requested_paths.extend(_watch_paths)
    requested_paths.extend(paths)

    try:
        return await _ensure_watcher_started(requested_paths)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_watch_stop() -> dict[str, str]:
    """Stop watching paths for file changes."""
    global _watch_paths

    try:
        await _stop_watcher()
        _watch_paths = []

        return {"status": "stopped"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_cleanup(
    collection: str = Field(..., description="Collection name to clean"),
    repo_path: str = Field(
        ..., description="Repository path to compare against (directory that was indexed)"
    ),
    dry_run: bool = Field(default=True, description="If True, only report what would be deleted"),
) -> dict[str, Any]:
    """Clean up stale vectors - remove vectors for deleted or changed files."""
    try:
        cleanup = get_cleanup_manager()
        result = cleanup.cleanup(
            collection=collection,
            repo_path=repo_path,
            dry_run=dry_run,
        )
        return result
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_get_status() -> dict[str, Any]:
    """Get status of the Qdrant MCP server."""
    global _watcher, _watch_paths

    try:
        client = get_qdrant_client()
        collections = client.get_collections()

        return {
            "status": "healthy",
            "version": __version__,
            "qdrant_connected": client.is_connected,
            "collections": collections,
            "watcher_active": _watcher.is_running if _watcher else False,
            "watcher_role": _watcher.role if _watcher else None,
            "watched_paths": _watch_paths,
            "configured_watch_paths": _normalize_watch_paths(settings.watch_paths),
        }
    except QdrantConnectionError:
        return {
            "status": "disconnected",
            "version": __version__,
            "qdrant_connected": False,
            "collections": [],
            "watcher_active": False,
            "watcher_role": None,
            "watched_paths": [],
            "configured_watch_paths": _normalize_watch_paths(settings.watch_paths),
        }
    except Exception as e:
        return {
            "status": "error",
            "error": str(e),
        }


@mcp.tool()
async def qdrant_diagnose_collection(
    collection: str = Field(..., description="Collection name to diagnose"),
) -> dict[str, Any]:
    """Perform full diagnostics of a collection.

    Analyzes the collection and returns:
    - Total vectors and files count
    - File type distribution
    - Chunk type distribution
    - Indexing timestamp range (oldest/newest)
    - Issues found (missing hashes, empty chunks, etc.)
    - List of all indexed files with details
    """
    try:
        diagnostics = get_diagnostics_manager()
        return diagnostics.diagnose_collection(collection)
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_list_indexed_files(
    collection: str = Field(..., description="Collection name"),
    limit: int = Field(default=100, ge=1, le=1000, description="Max files to return"),
    offset: int = Field(default=0, ge=0, description="Pagination offset"),
    file_type: str | None = Field(
        default=None, description="Filter by file extension (e.g., '.py', '.go')"
    ),
) -> dict[str, Any]:
    """List all indexed files in a collection with pagination.

    Returns file metadata including:
    - File path
    - Number of chunks
    - Content hash
    - Indexed timestamp
    - Chunk types found in file
    """
    try:
        diagnostics = get_diagnostics_manager()
        return diagnostics.list_indexed_files(
            collection=collection,
            limit=limit,
            offset=offset,
            file_type_filter=file_type,
        )
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
async def qdrant_diff_collection(
    collection: str = Field(..., description="Collection name to compare"),
    repo_path: str = Field(..., description="Repository path to compare against"),
) -> dict[str, Any]:
    """Compare Qdrant collection state with filesystem.

    Detects three types of discrepancies:
    - orphans: Vectors in Qdrant but file doesn't exist on disk
    - missing: Files on disk but not indexed in Qdrant
    - modified: Files that exist but content has changed (hash mismatch)
    """
    try:
        diagnostics = get_diagnostics_manager()
        return diagnostics.diff_collection(collection=collection, repo_path=repo_path)
    except Exception as e:
        return {"error": str(e)}


# ============================================================================
# RESOURCES
# ============================================================================


@mcp.resource("status://collections")
async def get_collections_status() -> str:
    """Get status of all collections."""
    try:
        client = get_qdrant_client()
        collections = client.get_collections()

        lines = ["# Collections Status\n"]
        for name in collections:
            info = client.get_collection_info(name)
            lines.append(f"## {name}")
            lines.append(f"- Points: {info.get('points_count', 0)}")
            lines.append(f"- Indexed Vectors: {info.get('indexed_vectors_count', 0)}")
            lines.append(f"- Status: {info.get('status', 'unknown')}")
            lines.append("")

        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"
