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

"""Canonical file-type registry shared by all indexing modules.

The supported-extension list used to be duplicated in six places
(``Indexer.DEFAULT_PATTERNS``, the watcher dispatch filter, cleanup,
diagnostics, and the API defaults) and the copies had already drifted
apart. Every module now derives its list from this one, so a new format
is added in a single place (issue #5).

The module is deliberately stdlib-only and free of internal imports: the
watcher and cleanup modules can use it without pulling in the parser
package, and the parser package itself consumes the plain-text lists
from here without a cycle.
"""

from fnmatch import fnmatch

# Extensions parsed by the pre-existing parsers (Python AST, tree-sitter,
# Markdown). Kept here so the default discovery patterns and the watcher
# filter can be built from one place.
CODE_EXTENSIONS: tuple[str, ...] = (".py", ".go", ".js", ".ts", ".java", ".cs", ".md")

# Plain-text formats handled by PlainTextParser (parser/text.py), grouped
# by chunking family. The value is the language label stored on chunks.
TEXT_FAMILIES: dict[str, tuple[str, ...]] = {
    "shell": (".sh", ".bash", ".zsh"),
    "ini": (".conf", ".cfg", ".ini"),
    "toml": (".toml",),
    "systemd": (".service",),
    "yaml": (".yaml", ".yml"),
    "json": (".json",),
    "html": (".html",),
    "jinja": (".jinja", ".j2"),
    "css": (".css", ".scss"),
    "sql": (".sql",),
    "nft": (".nft",),
}

TEXT_EXTENSION_LANGUAGES: dict[str, str] = {
    extension: family for family, extensions in TEXT_FAMILIES.items() for extension in extensions
}

TEXT_EXTENSIONS: frozenset[str] = frozenset(TEXT_EXTENSION_LANGUAGES)

# Files recognized by name rather than extension. ``Makefile*`` also covers
# ``Makefile.am``/``Makefile.in``, ``Dockerfile*`` the per-target variants
# (``Dockerfile.dev``), and ``*.env.example`` sample env files (the suffix
# of ``app.env.example`` is ``.example``, so an extension set cannot match).
TEXT_NAME_PATTERNS: tuple[str, ...] = ("Makefile*", "Dockerfile*", "*.env.example")

# Default discovery patterns: the languages parsed since v0.3.0 plus every
# plain-text format above. Name-level patterns only - the gitignore-style
# matcher treats an exact-ish name without "/" as matching at any depth.
DEFAULT_INDEX_PATTERNS: list[str] = [
    *(f"*{extension}" for extension in CODE_EXTENSIONS),
    *(f"*{extension}" for extension in sorted(TEXT_EXTENSIONS)),
    *TEXT_NAME_PATTERNS,
]

# Suffixes the watcher dispatches on. Files matched by name (Makefile and
# friends) have no suffix, so they are checked separately via
# ``matches_text_name``.
WATCHED_EXTENSIONS: frozenset[str] = frozenset(CODE_EXTENSIONS) | TEXT_EXTENSIONS

# File names that are cryptographic material or credentials and must never
# reach the index, no matter what the include patterns say. Hidden files
# are already excluded everywhere; this closes the hole for non-hidden
# key material (``server.key``, ``tls/site.pem``, ``id_rsa`` ...) that
# wider default patterns would otherwise index.
SECRET_FILE_PATTERNS: tuple[str, ...] = (
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
)


def matches_text_name(name: str) -> bool:
    """Check whether a file name matches the plain-text name patterns.

    Args:
        name: Base name of the file (case-sensitive, like the filesystem)

    Returns:
        True for ``Makefile``, ``Dockerfile.dev``, ``app.env.example`` and
        similar
    """
    return any(fnmatch(name, pattern) for pattern in TEXT_NAME_PATTERNS)


def is_secret_file(name: str) -> bool:
    """Check whether a file name looks like key material or credentials.

    Args:
        name: Base name of the file; matched case-insensitively so
            ``SERVER.KEY`` is caught too

    Returns:
        True when the file must never be indexed or watched
    """
    lowered = name.lower()
    return any(fnmatch(lowered, pattern) for pattern in SECRET_FILE_PATTERNS)


# Content gates (issue #5 garbage protection): oversized files and minified
# artifacts are useless as embeddings and would pollute search results,
# regardless of which parser handles the format. The indexer applies them
# to every parsed file; the plain-text parser applies the same limits when
# used directly.
MAX_INDEXABLE_FILE_BYTES = 1_000_000
MINIFIED_MIN_LINES = 5
MINIFIED_AVG_LINE_CHARS = 500
MINIFIED_MAX_LINE_CHARS = 10_000


def is_minified_lines(lines: list[str]) -> bool:
    """Detect minified artifacts (bundled JS/CSS, one-line JSON dumps).

    Args:
        lines: Content split into lines

    Returns:
        True when the content must not be indexed: any line over
        ``MINIFIED_MAX_LINE_CHARS``, or a high average line length across
        enough lines for the average to be meaningful
    """
    if any(len(line) > MINIFIED_MAX_LINE_CHARS for line in lines):
        return True
    if len(lines) < MINIFIED_MIN_LINES:
        return False
    average = sum(len(line) for line in lines) / len(lines)
    return average > MINIFIED_AVG_LINE_CHARS
