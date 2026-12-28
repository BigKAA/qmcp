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

"""Plain-text parser for configuration files, shell scripts and templates.

Handles the formats no grammar-based parser covers: nftables and dnsmasq
configs, systemd units, TOML/INI settings, YAML manifests, JSON, shell
scripts, HTML and Jinja templates, CSS and SQL (issue #5). Chunks follow
each format's structure - shell functions, INI/TOML sections, YAML
documents or top-level keys, CSS rules - and formats without exploitable
structure are chunked as documents. Short files stay whole, mirroring how
the Markdown parser treats short documents.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from qmcp.filetypes import (
    MAX_INDEXABLE_FILE_BYTES,
    TEXT_EXTENSION_LANGUAGES,
    TEXT_EXTENSIONS,
    is_minified_lines,
    matches_text_name,
)

from .base import BaseParser, ParsedChunk

# Shell function definition: "name() {" (optionally with leading "function")
# and the bash/ksh "function name" keyword form.
_SHELL_PAREN_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][\w.-]*)\s*\(\)\s*(?:\{.*)?$")
_SHELL_KEYWORD_RE = re.compile(r"^\s*function\s+([A-Za-z_][\w.-]*)\s*(?:\{|\()\s*$")

# INI/TOML/systemd section header: "[section]", "[table.sub]", "[[array]]",
# with an optional trailing comment.
_INI_SECTION_RE = re.compile(r"^\s*\[\[?([^\]]+)\]?\]\s*(?:[#;].*)?$")

# YAML document separator and top-level key ("key:" in column 0; indented
# keys never match, and "https://..." fails the required space after ":").
_YAML_DOC_SEP_RE = re.compile(r"^---\s*$")
_YAML_KEY_RE = re.compile(r"^([A-Za-z_][\w .-]*?)\s*:(?:\s|$)")

# First key of a JSON piece, used as the chunk name.
_JSON_KEY_RE = re.compile(r'"([^"]+)"\s*:')

# Line-comment prefixes for docstring extraction, per language family.
_COMMENT_MARKERS: dict[str, tuple[str, ...]] = {
    "css": ("//", "/*"),
    "sql": ("--",),
}
_DEFAULT_COMMENT_MARKERS = ("#", ";")


@dataclass
class _TextSection:
    """Intermediate plain-text section produced during splitting.

    Attributes:
        start: First line index of the section (0-based, inclusive)
        end: Last line index of the section (0-based, inclusive)
        name: Chunk name (function name, section header, top-level key or
            the file stem)
        kind: Chunk type ("function_def", "section" or "document")
        docstring: Comment block attached to the section (may be empty)
    """

    start: int
    end: int
    name: str
    kind: str
    docstring: str = ""


# Signature of the per-format section splitters.
_Chunker = Callable[[list[str], str], list[_TextSection]]


class PlainTextParser(BaseParser):
    """Parser for configuration files, shell scripts and templates.

    Files up to ``max_document_lines`` lines are emitted as a single
    ``document`` chunk named after the file stem - the same shortcut the
    Markdown parser applies to short documents. Larger files are split by
    their format's structure:

    - shell (``.sh``, ``.bash``, ``.zsh``): one ``function_def`` chunk per
      function definition, leading code as a ``document`` chunk;
    - INI/TOML/systemd (``.conf``, ``.cfg``, ``.ini``, ``.toml``,
      ``.service``): one ``section`` chunk per ``[header]``;
    - YAML (``.yaml``, ``.yml``): one ``section`` chunk per ``---``
      document, or per top-level key in single-document files;
    - JSON: one ``section`` chunk per top-level key when the file is
      oversized, a single chunk otherwise;
    - CSS (``.css``, ``.scss``): one ``section`` chunk per rule block;
    - everything else (HTML, Jinja, SQL, nftables, Makefile, Dockerfile):
      one ``document`` chunk, split at blank-line boundaries when
      oversized.

    A comment block directly above a function/section/key becomes that
    chunk's ``docstring``. Non-UTF-8 files, files over ``max_file_bytes``
    and minified artifacts produce no chunks at all, so the indexer
    reports them as skipped and bundles never enter the index.

    Section ranges always tile the file exactly - no gaps or overlaps -
    which lets searches report precise line numbers.
    """

    extensions = sorted(TEXT_EXTENSIONS)
    language = "text"

    # Configurable limits (override per instance or per subclass). The
    # minified gate itself is shared with the indexer (filetypes.py), so
    # a file skipped here stays skipped when the indexer re-checks it.
    max_file_bytes = MAX_INDEXABLE_FILE_BYTES
    max_document_lines = 80
    max_chunk_chars = 8000
    # Minimum size of a JSON section before the splitter accepts a new
    # top-level boundary - keeps files of many tiny keys from fragmenting.
    min_section_chars = 200

    def can_parse(self, file_path: Path) -> bool:
        """Check extension, then name patterns, then the shebang line.

        Args:
            file_path: Path to check

        Returns:
            True for every plain-text format this parser handles
        """
        suffix = file_path.suffix.lower()
        if suffix in TEXT_EXTENSIONS:
            return True
        if matches_text_name(file_path.name):
            return True
        # Extensionless files (scripts checked out without a suffix) are
        # recognized by their shebang line.
        if not suffix:
            return self._has_shebang(file_path)
        return False

    def parse_file(self, file_path: Path) -> list[ParsedChunk]:
        """Parse a plain-text file.

        Args:
            file_path: Path to the file

        Returns:
            Parsed chunks, or an empty list for unreadable, oversized or
            non-UTF-8 files
        """
        try:
            if file_path.stat().st_size > self.max_file_bytes:
                return []
            content = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        return self.parse_content(content, str(file_path))

    def parse_content(self, content: str, file_path: str | None = None) -> list[ParsedChunk]:
        """Parse plain-text content into chunks.

        Args:
            content: Raw file text
            file_path: Path of the source file (drives chunk metadata and
                the chunking family)

        Returns:
            Chunks tiling the file exactly, or an empty list for blank or
            minified content
        """
        resolved_path = file_path or "unknown"
        lines = content.split("\n")

        if not any(line.strip() for line in lines):
            return []
        if is_minified_lines(lines):
            return []

        language = self._language_for(resolved_path)
        if len(lines) <= self.max_document_lines:
            # Small files stay whole - one document chunk, like short
            # Markdown documents.
            sections = [self._whole_file_section(lines, resolved_path)]
        else:
            chunker = self._chunker_for(resolved_path)
            sections = chunker(lines, resolved_path)

        return self._sections_to_chunks(sections, lines, resolved_path, language)

    # ------------------------------------------------------------------
    # Gates and dispatch
    # ------------------------------------------------------------------

    def _has_shebang(self, file_path: Path) -> bool:
        """Check whether the first line of a file is a ``#!`` shebang.

        Args:
            file_path: Path to read

        Returns:
            True when the file starts with ``#!``; unreadable files never
            match
        """
        try:
            with open(file_path, encoding="utf-8", errors="replace") as handle:
                first_line = handle.readline(256)
        except OSError:
            return False
        return first_line.startswith("#!")

    def _language_for(self, file_path: str) -> str:
        """Map a file path to the language label stored on its chunks.

        Args:
            file_path: Source file path

        Returns:
            Language name (``shell``, ``yaml``, ``ini``, ...) or ``text``
            for unnamed formats such as Makefile and Dockerfile
        """
        name = Path(file_path).name.lower()
        if name.startswith("dockerfile"):
            return "dockerfile"
        if name.startswith("makefile"):
            return "make"
        if name.endswith(".env.example"):
            return "env"
        return TEXT_EXTENSION_LANGUAGES.get(Path(file_path).suffix.lower(), "text")

    def _chunker_for(self, file_path: str) -> _Chunker:
        """Pick the structure-aware section splitter for a file path.

        Args:
            file_path: Source file path

        Returns:
            The splitter producing tiling sections for this format
        """
        language = self._language_for(file_path)
        if language == "shell":
            return self._shell_sections
        if language in ("ini", "toml", "systemd", "env"):
            return self._ini_sections
        if language == "yaml":
            return self._yaml_sections
        if language == "json":
            return self._json_sections
        if language == "css":
            return self._css_sections
        return self._generic_sections

    # ------------------------------------------------------------------
    # Section splitters (one per format family)
    # ------------------------------------------------------------------

    def _shell_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Split a shell script into preamble and function sections.

        Args:
            lines: File lines
            file_path: Source file path (names the preamble chunk)

        Returns:
            Ordered sections tiling the file
        """
        boundaries: list[tuple[int, str]] = []
        for index, line in enumerate(lines):
            match = _SHELL_PAREN_RE.match(line) or _SHELL_KEYWORD_RE.match(line)
            if match:
                boundaries.append((index, match.group(1)))
        return self._boundary_sections(
            lines, boundaries, ("#",), Path(file_path).stem, "function_def"
        )

    def _ini_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Split an INI/TOML/systemd file by ``[section]`` headers.

        Args:
            lines: File lines
            file_path: Source file path (names the preamble chunk)

        Returns:
            Ordered sections tiling the file
        """
        boundaries: list[tuple[int, str]] = []
        for index, line in enumerate(lines):
            match = _INI_SECTION_RE.match(line)
            if match:
                boundaries.append((index, match.group(1).strip()))
        return self._boundary_sections(
            lines, boundaries, _DEFAULT_COMMENT_MARKERS, Path(file_path).stem, "section"
        )

    def _yaml_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Split YAML by ``---`` documents or by top-level keys.

        Args:
            lines: File lines
            file_path: Source file path (names the preamble chunk)

        Returns:
            Ordered sections tiling the file
        """
        stem = Path(file_path).stem
        separators = [index for index, line in enumerate(lines) if _YAML_DOC_SEP_RE.match(line)]

        if separators:
            # Multi-document stream: one section per document, named after
            # its first top-level key. Each section starts at its ``---``
            # separator line so the ranges tile the file exactly.
            edges = separators + [len(lines)]
            sections: list[_TextSection] = []
            if edges[0] > 0:
                sections.append(_TextSection(0, edges[0] - 1, stem, "document"))
            for position in range(len(edges) - 1):
                start, end = edges[position], edges[position + 1] - 1
                if start > end:
                    continue
                name = self._first_yaml_key(lines, start, end) or f"doc{position}"
                sections.append(
                    _TextSection(
                        start,
                        end,
                        name,
                        "section",
                        self._leading_comment(lines, start, end, _DEFAULT_COMMENT_MARKERS),
                    )
                )
            return sections

        keys: list[tuple[int, str]] = []
        for index, line in enumerate(lines):
            match = _YAML_KEY_RE.match(line)
            if match:
                keys.append((index, match.group(1).strip()))
        return self._boundary_sections(lines, keys, _DEFAULT_COMMENT_MARKERS, stem, "section")

    def _json_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Split oversized JSON at top-level value boundaries.

        Cuts before each line that opens a new root-object key (a quoted
        key in column 0 while the brace depth is 1) and before lines that
        start a fresh root value after the previous one closed.

        Args:
            lines: File lines
            file_path: Source file path

        Returns:
            Ordered sections tiling the file
        """
        stem = Path(file_path).stem
        depth = 0
        in_string = False
        escaped = False
        boundaries: list[int] = []

        for index, line in enumerate(lines):
            # Top-level keys of a pretty-printed root object sit at depth 1
            # with their own indentation, hence the lstrip.
            if (
                index > 0
                and not in_string
                and (depth == 0 or (depth == 1 and line.lstrip().startswith('"')))
            ):
                boundaries.append(index)
            for char in line:
                if in_string:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        in_string = False
                elif char == '"':
                    in_string = True
                elif char in "{[":
                    depth += 1
                elif char in "}]":
                    depth = max(0, depth - 1)

        # A boundary is kept only when the lines before it are big enough
        # and hold real content: a piece that is just the root's opening
        # brace, or a run of tiny keys, merges into the following section
        # instead of becoming garbage.
        meaningful: list[int] = []
        previous = 0
        for boundary in boundaries:
            segment = "".join(lines[previous:boundary])
            if len(segment) >= self.min_section_chars and any(char.isalnum() for char in segment):
                meaningful.append(boundary)
                previous = boundary

        edges = meaningful + [len(lines)]
        sections: list[_TextSection] = []
        for position in range(len(edges)):
            start = edges[position - 1] if position > 0 else 0
            end = edges[position] - 1
            if end < start:
                continue
            name = self._first_json_key(lines, start, end) or f"{stem}.{position}"
            sections.append(_TextSection(start, end, name, "section"))
        if not sections:
            sections = [_TextSection(0, len(lines) - 1, stem, "document")]
        return sections

    def _css_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Split CSS/SCSS into rule blocks.

        A block starts at a line carrying the rule's selector and opening
        brace at depth 0, and ends where the next block starts. Selector
        and ``{`` must share a line (the dominant hand-written style);
        ``/* ... */`` comments spanning lines are skipped.

        Args:
            lines: File lines
            file_path: Source file path (names the preamble chunk)

        Returns:
            Ordered sections tiling the file
        """
        stem = Path(file_path).stem
        boundaries: list[tuple[int, str]] = []
        depth = 0
        in_comment = False

        for index, line in enumerate(lines):
            work = line
            if in_comment:
                if "*/" not in work:
                    continue
                work = work.split("*/", 1)[1]
                in_comment = False
            # Strip complete inline comments so their braces never count.
            while "/*" in work:
                head, rest = work.split("/*", 1)
                if "*/" in rest:
                    work = head + rest.split("*/", 1)[1]
                else:
                    in_comment = True
                    work = head
                    break

            stripped = work.strip()
            if depth == 0 and "{" in work and stripped:
                # The selector is the text before the opening brace; a lone
                # "{" falls back to the nearest non-blank line above.
                selector = stripped.rsplit("{", 1)[0].strip()
                if not selector:
                    selector = self._selector_above(lines, index) or stripped
                boundaries.append((index, selector))
            depth += work.count("{") - work.count("}")

        return self._boundary_sections(lines, boundaries, ("//",), stem, "section")

    def _generic_sections(self, lines: list[str], file_path: str) -> list[_TextSection]:
        """Treat a file as one document without format-specific structure.

        Oversized documents are split at blank-line boundaries during
        chunk conversion, so HTML templates, SQL dumps and nftables
        rulesets still land in reasonably sized chunks.

        Args:
            lines: File lines
            file_path: Source file path (names the chunk)

        Returns:
            A single section covering the whole file
        """
        return [_TextSection(0, len(lines) - 1, Path(file_path).stem, "document")]

    def _whole_file_section(self, lines: list[str], file_path: str) -> _TextSection:
        """Build the single whole-file section used for small files.

        Args:
            lines: File lines
            file_path: Source file path (names the chunk)

        Returns:
            One ``document`` section covering the whole file, with the
            leading comment block (shebang excluded) as docstring
        """
        markers = _COMMENT_MARKERS.get(self._language_for(file_path), _DEFAULT_COMMENT_MARKERS)
        start = 1 if lines and lines[0].lstrip().startswith("#!") else 0
        return _TextSection(
            0,
            len(lines) - 1,
            Path(file_path).stem,
            "document",
            self._leading_comment(lines, start, len(lines) - 1, markers),
        )

    # ------------------------------------------------------------------
    # Shared section-building helpers
    # ------------------------------------------------------------------

    def _boundary_sections(
        self,
        lines: list[str],
        boundaries: list[tuple[int, str]],
        markers: tuple[str, ...],
        fallback_name: str,
        kind: str,
    ) -> list[_TextSection]:
        """Build tiling sections from structural boundary lines.

        Everything before the first boundary becomes a ``document``
        section; it is skipped when it holds only comments, which are
        pulled into the first boundary section as its docstring. Each
        boundary section additionally absorbs the comment block directly
        above its own line (blank lines are transparent).

        Args:
            lines: File lines
            boundaries: ``(line_index, name)`` pairs in file order
            markers: Comment prefixes eligible for docstring extraction
            fallback_name: Name for the preamble document chunk
            kind: Chunk type of the boundary sections

        Returns:
            Ordered sections tiling the file; a single whole-file
            ``document`` section when there are no boundaries
        """
        if not boundaries:
            return [_TextSection(0, len(lines) - 1, fallback_name, "document")]

        # Pull each boundary's comment block into its own section, keeping
        # starts strictly increasing so sections never overlap.
        starts: list[tuple[int, int, str]] = []
        previous_start = -1
        for body_start, name in boundaries:
            start = max(self._comment_block_start(lines, body_start, markers), previous_start + 1)
            starts.append((start, body_start, name))
            previous_start = start

        sections: list[_TextSection] = []
        if starts[0][0] > 0:
            sections.append(
                _TextSection(
                    0,
                    starts[0][0] - 1,
                    fallback_name,
                    "document",
                    self._leading_comment(lines, 0, starts[0][0] - 1, markers),
                )
            )
        for position, (start, body_start, name) in enumerate(starts):
            end = starts[position + 1][0] - 1 if position + 1 < len(starts) else len(lines) - 1
            sections.append(
                _TextSection(
                    start,
                    end,
                    name,
                    kind,
                    self._leading_comment(lines, start, body_start - 1, markers),
                )
            )
        return sections

    @staticmethod
    def _comment_block_start(lines: list[str], body_start: int, markers: tuple[str, ...]) -> int:
        """Find the first line of the comment block above ``body_start``.

        The block must be contiguous - a blank line or any non-comment
        line stops the walk (the dominant style puts a section's comment
        directly above it; comments separated by blanks belong to the
        surrounding text, not to the next section).

        Args:
            lines: File lines
            body_start: Index of the function/section/key line
            markers: Comment prefixes to look for

        Returns:
            Index of the first comment line of the block, or
            ``body_start`` when there is no comment above
        """
        start = body_start
        for index in range(body_start - 1, -1, -1):
            stripped = lines[index].strip()
            if not stripped.startswith(markers):
                break
            start = index
        return start

    @staticmethod
    def _leading_comment(lines: list[str], start: int, end: int, markers: tuple[str, ...]) -> str:
        """Collect the comment block at the top of a line range.

        Shebang lines are never docstring content; blank lines inside the
        block are skipped; the first non-comment line stops collection.

        Args:
            lines: File lines
            start: First line index of the range (inclusive)
            end: Last line index of the range (inclusive)
            markers: Comment prefixes to strip from each line

        Returns:
            Comment text with markers stripped, one source line per line
        """
        strip_chars = "".join(markers) + " \t"
        parts: list[str] = []
        for index in range(start, end + 1):
            stripped = lines[index].strip()
            if not stripped or stripped.startswith("#!"):
                continue
            if not stripped.startswith(markers):
                break
            parts.append(stripped.lstrip(strip_chars).rstrip("*/ \t"))
        return "\n".join(parts)

    @staticmethod
    def _selector_above(lines: list[str], brace_line: int) -> str:
        """Find the selector text above a lone ``{`` line.

        Args:
            lines: File lines
            brace_line: Index of the line holding only ``{``

        Returns:
            The nearest preceding non-blank line, stripped
        """
        for index in range(brace_line - 1, -1, -1):
            stripped = lines[index].strip()
            if stripped:
                return stripped
        return ""

    def _first_yaml_key(self, lines: list[str], start: int, end: int) -> str:
        """Return the first top-level key in a line range, if any.

        Args:
            lines: File lines
            start: First line index (inclusive)
            end: Last line index (inclusive)

        Returns:
            The key name, or an empty string when the range holds none
        """
        for index in range(start, end + 1):
            match = _YAML_KEY_RE.match(lines[index])
            if match:
                return match.group(1).strip()
        return ""

    @staticmethod
    def _first_json_key(lines: list[str], start: int, end: int) -> str:
        """Return the first quoted key in a line range, if any.

        Args:
            lines: File lines
            start: First line index (inclusive)
            end: Last line index (inclusive)

        Returns:
            The key name, or an empty string when the range holds none
        """
        for index in range(start, end + 1):
            match = _JSON_KEY_RE.search(lines[index])
            if match:
                return match.group(1)
        return ""

    # ------------------------------------------------------------------
    # Chunk assembly
    # ------------------------------------------------------------------

    def _sections_to_chunks(
        self,
        sections: list[_TextSection],
        lines: list[str],
        file_path: str,
        language: str,
    ) -> list[ParsedChunk]:
        """Convert sections into chunks, splitting oversized ones.

        Args:
            sections: Tiling sections produced by a splitter
            lines: File lines
            file_path: Source file path for chunk metadata
            language: Language label stored on every chunk

        Returns:
            Chunks covering every non-blank line of the file
        """
        stem = Path(file_path).stem
        chunks: list[ParsedChunk] = []
        for section in sections:
            for piece_start, piece_end in self._split_oversized(section.start, section.end, lines):
                piece_lines = lines[piece_start : piece_end + 1]
                if not any(line.strip() for line in piece_lines):
                    continue
                name = section.name or stem
                chunks.append(
                    ParsedChunk(
                        file_path=file_path,
                        content="\n".join(piece_lines),
                        chunk_type=section.kind,
                        name=name,
                        line_start=piece_start + 1,
                        line_end=piece_end + 1,
                        docstring=section.docstring,
                        signature=None,
                        symbol_names=[name],
                        imports=[],
                        language=language,
                    )
                )
        return chunks

    def _blank_ranges(self, lines: list[str]) -> list[tuple[int, int]]:
        """Split lines into ranges delimited by blank lines.

        Blank lines attach to the preceding range so the ranges tile the
        input exactly.

        Args:
            lines: Lines to split

        Returns:
            Contiguous ``(start, end)`` line-index ranges (inclusive)
        """
        break_after = {index for index, line in enumerate(lines) if not line.strip()}
        ranges: list[tuple[int, int]] = []
        start = 0
        for index in range(len(lines)):
            # Break only after the last blank line of a blank run.
            if index in break_after and index + 1 not in break_after and index + 1 < len(lines):
                ranges.append((start, index))
                start = index + 1
        if start < len(lines):
            ranges.append((start, len(lines) - 1))
        return ranges

    def _split_oversized(self, start: int, end: int, lines: list[str]) -> list[tuple[int, int]]:
        """Split an oversized line range into pieces within ``max_chunk_chars``.

        Greedily packs blank-line-delimited ranges; a single range longer
        than the limit is hard-split by lines. Costs count the ``\\n``
        separators too, so a packed piece never exceeds the cap once the
        lines are joined into chunk content.

        Args:
            start: First line index of the range (inclusive)
            end: Last line index of the range (inclusive)
            lines: File lines

        Returns:
            List of ``(start, end)`` ranges covering the input range
        """

        def joined_cost(range_start: int, range_end: int) -> int:
            # Line chars plus one newline separator per line of the range.
            return sum(len(line) for line in lines[range_start : range_end + 1]) + (
                range_end - range_start + 1
            )

        if joined_cost(start, end) <= self.max_chunk_chars:
            return [(start, end)]

        pieces: list[tuple[int, int]] = []
        current_start: int | None = None
        current_len = 0

        def flush(bound: int) -> None:
            nonlocal current_start, current_len
            if current_start is not None:
                pieces.append((current_start, bound))
            current_start = None
            current_len = 0

        for range_start, range_end in self._blank_ranges(lines[start : end + 1]):
            absolute_start = start + range_start
            absolute_end = start + range_end
            piece_len = joined_cost(absolute_start, absolute_end)

            if piece_len > self.max_chunk_chars:
                # Single oversized block (no blank lines): hard-split by
                # lines. flush() is a no-op when nothing is accumulated.
                flush(absolute_start - 1)
                line_start = absolute_start
                running = 0
                for line_index in range(absolute_start, absolute_end + 1):
                    running += len(lines[line_index]) + 1
                    if running >= self.max_chunk_chars:
                        pieces.append((line_start, line_index))
                        line_start = line_index + 1
                        running = 0
                if line_start <= absolute_end:
                    current_start = line_start
                    current_len = joined_cost(line_start, absolute_end)
                continue

            if current_start is None:
                current_start = absolute_start
                current_len = piece_len
            elif current_len + piece_len <= self.max_chunk_chars:
                current_len += piece_len
            else:
                flush(absolute_start - 1)
                current_start = absolute_start
                current_len = piece_len

        if current_start is not None:
            flush(end)

        return pieces or [(start, end)]
