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

"""Tests for parsers."""

import json
from pathlib import Path

from qmcp.parser import MarkdownParser, PlainTextParser, PythonParser, find_parser


class TestPythonParser:
    """Tests for Python parser."""

    def test_can_parse_python_file(self):
        """Test that parser recognizes Python files."""
        parser = PythonParser()
        assert parser.can_parse(Path("test.py"))
        assert parser.can_parse(Path("test.pyi"))
        assert not parser.can_parse(Path("test.js"))

    def test_parse_simple_function(self):
        """Test parsing a simple function."""
        parser = PythonParser()
        content = '''
def hello(name: str) -> str:
    """Greet someone."""
    return f"Hello, {name}!"
'''
        chunks = parser.parse_content(content, "test.py")

        assert len(chunks) >= 1
        func_chunk = next((c for c in chunks if c.chunk_type == "function_def"), None)
        assert func_chunk is not None
        assert func_chunk.name == "hello"
        assert "def hello" in func_chunk.content
        # Check new metadata fields
        assert func_chunk.signature == "def hello(name: str) -> str"
        assert "hello" in func_chunk.symbol_names
        assert "name" in func_chunk.symbol_names
        assert func_chunk.language == "python"

    def test_parse_class(self):
        """Test parsing a class."""
        parser = PythonParser()
        content = '''
class User:
    """A user model."""

    def __init__(self, name: str):
        self.name = name
'''
        chunks = parser.parse_content(content, "test.py")

        class_chunk = next((c for c in chunks if c.chunk_type == "class_def"), None)
        assert class_chunk is not None
        assert class_chunk.name == "User"
        # Check new metadata fields
        assert class_chunk.signature == "class User"
        assert "User" in class_chunk.symbol_names
        assert class_chunk.language == "python"

    def test_parse_async_function(self):
        """Test parsing async function."""
        parser = PythonParser()
        content = '''
async def fetch_data(url: str) -> dict:
    """Fetch data from URL."""
    return {}
'''
        chunks = parser.parse_content(content, "test.py")

        func_chunk = next((c for c in chunks if c.chunk_type == "async_function_def"), None)
        assert func_chunk is not None
        assert func_chunk.name == "fetch_data"
        assert func_chunk.signature == "async def fetch_data(url: str) -> dict"

    def test_parse_function_with_imports(self):
        """Test that imports are extracted."""
        parser = PythonParser()
        content = '''
from typing import List, Dict
import json

def process(data: List[str]) -> Dict[str, int]:
    """Process data."""
    return {}
'''
        chunks = parser.parse_content(content, "test.py")

        func_chunk = next((c for c in chunks if c.chunk_type == "function_def"), None)
        assert func_chunk is not None
        # Check imports are extracted (as separate items per alias)
        assert "from typing import List" in func_chunk.imports
        assert "from typing import Dict" in func_chunk.imports
        assert "import json" in func_chunk.imports


class TestMarkdownParser:
    """Tests for Markdown parser section chunking."""

    @staticmethod
    def _make_content(sections: list[tuple[str, str]], paragraph_lines: int = 8) -> str:
        """Build markdown content from (header, body) pairs.

        Args:
            sections: List of (header_line, body_text) tuples; body text is
                padded with extra lines to exceed the min section size
            paragraph_lines: Number of filler lines added to each body

        Returns:
            Markdown text where every section is long enough to stand alone
        """
        parts = []
        for header, body in sections:
            parts.append(header)
            parts.append(body)
            parts.extend(f"Filler line {i} with some words." for i in range(paragraph_lines))
        return "\n".join(parts)

    def test_can_parse_markdown_file(self):
        """Test that parser recognizes Markdown files."""
        parser = MarkdownParser()
        assert parser.can_parse(Path("doc.md"))
        assert parser.can_parse(Path("doc.mdx"))
        assert not parser.can_parse(Path("doc.txt"))

    def test_sections_produce_chunks_with_exact_lines(self):
        """Headers split the file into chunks with precise line ranges."""
        parser = MarkdownParser()
        content = self._make_content(
            [
                ("# Title", "Intro paragraph."),
                ("## Install", "How to install."),
                ("### Advanced", "Advanced setup."),
            ]
        )
        chunks = parser.parse_content(content, "doc.md")

        assert len(chunks) >= 3
        section_chunks = [c for c in chunks if c.chunk_type == "section"]
        install = next(c for c in section_chunks if c.name == "Install")
        advanced = next(c for c in section_chunks if c.name == "Advanced")

        # Exact boundaries: section starts at its header line
        lines = content.split("\n")
        assert lines[install.line_start - 1].startswith("## Install")
        assert lines[advanced.line_start - 1].startswith("### Advanced")
        assert install.line_end == advanced.line_start - 1

        # Parents: nearest parent header goes to docstring and symbol_names
        assert advanced.docstring == "Install"
        assert "Install" in advanced.symbol_names
        assert "Advanced" in advanced.symbol_names
        assert all(c.language == "markdown" for c in chunks)

        # Coverage: chunks tile the file without gaps or overlaps
        ranges = sorted((c.line_start, c.line_end) for c in chunks)
        assert ranges[0][0] == 1
        assert ranges[-1][1] == len(lines)
        for (_, prev_end), (next_start, _) in zip(ranges, ranges[1:]):
            assert next_start == prev_end + 1

    def test_file_without_headers_single_document_chunk(self):
        """File without headers produces one document chunk."""
        parser = MarkdownParser()
        content = "\n".join(f"Plain line {i} of text." for i in range(20))

        chunks = parser.parse_content(content, "plain.md")

        assert len(chunks) == 1
        assert chunks[0].chunk_type == "document"
        assert chunks[0].name == "plain"
        assert chunks[0].line_start == 1
        assert chunks[0].line_end == len(content.split("\n"))

    def test_headers_inside_code_blocks_ignored(self):
        """Header-looking lines inside fenced code blocks do not split."""
        parser = MarkdownParser()
        content = self._make_content(
            [
                ("# Title", "Intro."),
                ("## Real Section", "Body."),
            ]
        )
        # Append a code block containing fake headers
        content += "\n## Fake\n```python\n# not a header\nfake = 1\n```\n"
        chunks = parser.parse_content(content, "doc.md")

        names = [c.name for c in chunks]
        assert "Real Section" in names
        assert "Fake" not in names

    def test_oversized_section_split_by_paragraphs(self):
        """Section longer than max_section_chars is split into several chunks."""
        parser = MarkdownParser()
        paragraph = "word " * 40  # ~200 chars
        long_body = "\n".join(paragraph for _ in range(40))  # ~8000+ chars
        content = f"# Title\n\n## Long Section\n\n{long_body}\n"

        chunks = parser.parse_content(content, "doc.md")

        section_chunks = [c for c in chunks if c.name == "Long Section"]
        assert len(section_chunks) > 1
        # All pieces keep the section name and stay within the size cap
        for chunk in section_chunks:
            assert chunk.chunk_type == "section"
            assert len(chunk.content) <= parser.max_section_chars + 200

    def test_short_sections_merged_into_previous(self):
        """Sections below min_section_chars are merged into the previous chunk."""
        parser = MarkdownParser()
        content = (
            "# Title\n\nIntro paragraph.\n\n"
            "## Big Section\n" + ("text " * 60) + "\n\n"
            "## Tiny\nsmall\n\n"
            "## Another Big\n" + ("more " * 60) + "\n"
        )
        chunks = parser.parse_content(content, "doc.md")

        names = [c.name for c in chunks]
        assert "Tiny" not in names
        # Tiny content was absorbed into the preceding chunk
        big = next(c for c in chunks if c.name == "Big Section")
        assert "small" in big.content

    def test_imports_contain_code_block_languages_only(self):
        """imports holds opener languages, not first words of block lines."""
        parser = MarkdownParser()
        content = (
            "# Title\n\n## Section\n\n"
            "```bash\nhelm install vm operator\nanother command line\n```\n\n"
            "```python\nx = 1\n```\n" + ("text " * 60)
        )
        chunks = parser.parse_content(content, "doc.md")

        section = next(c for c in chunks if c.name == "Section")
        assert section.imports == ["bash", "python"]
        # First words of inner lines must not leak in
        assert "helm" not in section.imports
        assert "another" not in section.imports

    def test_empty_content_returns_no_chunks(self):
        """Empty or whitespace-only content produces no chunks."""
        parser = MarkdownParser()
        assert parser.parse_content("", "doc.md") == []
        assert parser.parse_content("\n\n", "doc.md") == []


class TestPlainTextParser:
    """Tests for the plain-text parser (configs, shell, templates)."""

    @staticmethod
    def _structural() -> PlainTextParser:
        """Parser instance with the whole-file shortcut disabled.

        The samples below are tiny; structural chunking normally kicks in
        only past ``max_document_lines``.
        """
        parser = PlainTextParser()
        parser.max_document_lines = 0
        return parser

    @staticmethod
    def _assert_tiling(chunks, content: str) -> None:
        """Assert that chunks tile the content exactly (no gaps/overlaps)."""
        lines = content.split("\n")
        ranges = sorted((c.line_start, c.line_end) for c in chunks)
        assert ranges[0][0] == 1
        assert ranges[-1][1] == len(lines)
        for (_, prev_end), (next_start, _) in zip(ranges, ranges[1:]):
            assert next_start == prev_end + 1

    def test_can_parse_formats(self):
        """All registry extensions and name patterns are accepted."""
        parser = PlainTextParser()
        for name in [
            "run.sh",
            "run.bash",
            "run.zsh",
            "app.conf",
            "settings.cfg",
            "app.ini",
            "pyproject.toml",
            "unit.service",
            "ci.yaml",
            "ci.yml",
            "data.json",
            "page.html",
            "tpl.jinja",
            "tpl.j2",
            "style.css",
            "style.scss",
            "query.sql",
            "rules.nft",
            "app.env.example",
        ]:
            assert parser.can_parse(Path(name)), name
        assert parser.can_parse(Path("Makefile"))
        assert parser.can_parse(Path("Dockerfile.dev"))
        # Not plain-text formats
        assert not parser.can_parse(Path("notes.txt"))
        assert not parser.can_parse(Path("data.bin"))
        assert not parser.can_parse(Path("image.png"))

    def test_shebang_recognized_for_extensionless_file(self, tmp_path):
        """Extensionless scripts are recognized by their shebang line."""
        parser = PlainTextParser()

        script = tmp_path / "deploy"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        assert parser.can_parse(script)

        plain = tmp_path / "data"
        plain.write_text("just text\n", encoding="utf-8")
        assert not parser.can_parse(plain)

    def test_small_file_single_document_chunk(self):
        """A file within max_document_lines stays whole with its docstring."""
        parser = PlainTextParser()
        content = "#!/usr/bin/env bash\n# Sets up the environment.\nset -euo pipefail\nexport PATH=/opt/bin:$PATH\n"
        chunks = parser.parse_content(content, "setup.sh")

        assert len(chunks) == 1
        chunk = chunks[0]
        assert chunk.chunk_type == "document"
        assert chunk.name == "setup"
        assert chunk.docstring == "Sets up the environment."
        assert chunk.language == "shell"
        assert chunk.line_start == 1
        assert chunk.line_end == len(content.split("\n"))

    def test_shell_functions_produce_chunks(self):
        """Shell functions become function_def chunks with comment docstrings."""
        parser = self._structural()
        content = (
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            "\n"
            "# Build the image.\n"
            "build() {\n"
            "    docker build -t app .\n"
            "}\n"
            "\n"
            "push_image() {\n"
            "    docker push app\n"
            "}\n"
        )
        chunks = parser.parse_content(content, "deploy.sh")

        preamble = chunks[0]
        assert preamble.chunk_type == "document"
        assert preamble.name == "deploy"

        build = next(c for c in chunks if c.name == "build")
        assert build.chunk_type == "function_def"
        assert build.docstring == "Build the image."
        lines = content.split("\n")
        assert lines[build.line_start - 1].startswith("# Build the image.")
        assert "docker build" in build.content

        push = next(c for c in chunks if c.name == "push_image")
        assert push.chunk_type == "function_def"
        # A blank line breaks the comment block: no docstring leaks from above
        assert push.docstring == ""

        assert all(c.language == "shell" for c in chunks)
        self._assert_tiling(chunks, content)

    def test_ini_sections(self):
        """INI/TOML sections become section chunks named after [headers]."""
        parser = self._structural()
        content = "# main settings\n[main]\nport = 6333\n\n[logging]\nlevel = debug\n"
        chunks = parser.parse_content(content, "app.conf")

        main = next(c for c in chunks if c.name == "main")
        assert main.chunk_type == "section"
        assert main.docstring == "main settings"
        assert main.language == "ini"

        logging = next(c for c in chunks if c.name == "logging")
        assert logging.chunk_type == "section"
        assert "level = debug" in logging.content

        self._assert_tiling(chunks, content)

    def test_toml_language_label(self):
        """TOML files carry the toml language label."""
        parser = PlainTextParser()
        chunks = parser.parse_content('[project]\nname = "x"\n', "pyproject.toml")
        assert chunks[0].language == "toml"

    def test_yaml_splits_by_documents(self):
        """Multi-document YAML splits at --- separators."""
        parser = self._structural()
        content = "---\napiVersion: v1\nkind: Service\n---\nkind: Deployment\n"
        chunks = parser.parse_content(content, "k8s.yaml")

        assert [c.name for c in chunks] == ["apiVersion", "kind"]
        assert all(c.chunk_type == "section" for c in chunks)
        assert all(c.language == "yaml" for c in chunks)
        self._assert_tiling(chunks, content)

    def test_yaml_splits_by_top_level_keys(self):
        """Single-document YAML splits at top-level keys only."""
        parser = self._structural()
        content = "# app services\nservices:\n  web:\n    image: app\n\nvolumes:\n  data: {}\n"
        chunks = parser.parse_content(content, "compose.yaml")

        services = next(c for c in chunks if c.name == "services")
        assert services.docstring == "app services"
        volumes = next(c for c in chunks if c.name == "volumes")
        assert volumes.chunk_type == "section"
        # Indented keys never split
        assert "image: app" in services.content
        assert not any(c.name == "web" for c in chunks)
        self._assert_tiling(chunks, content)

    def test_json_splits_by_top_level_keys_when_oversized(self):
        """A large JSON object splits into per-key sections past the minimum."""
        parser = self._structural()
        parser.min_section_chars = 100
        content = json.dumps({f"key{i}": "x" * 120 for i in range(6)}, indent=2)
        chunks = parser.parse_content(content, "data.json")

        assert len(chunks) >= 2
        assert all(c.chunk_type == "section" for c in chunks)
        assert chunks[0].language == "json"
        self._assert_tiling(chunks, content)

    def test_json_small_stays_whole(self):
        """A small JSON file is one document chunk."""
        parser = PlainTextParser()
        content = json.dumps({"alpha": 1, "beta": [1, 2, 3]}, indent=2)
        chunks = parser.parse_content(content, "data.json")

        assert len(chunks) == 1
        assert chunks[0].chunk_type == "document"
        assert chunks[0].name == "data"
        self._assert_tiling(chunks, content)

    def test_css_rule_blocks(self):
        """CSS rules become section chunks named after their selector."""
        parser = self._structural()
        content = (
            ".card {\n"
            "  padding: 1rem;\n"
            "}\n"
            "\n"
            "// navigation links\n"
            ".nav > .link {\n"
            "  color: red;\n"
            "}\n"
        )
        chunks = parser.parse_content(content, "style.css")

        card = next(c for c in chunks if c.name == ".card")
        assert card.chunk_type == "section"
        assert card.language == "css"

        link = next(c for c in chunks if c.name == ".nav > .link")
        assert link.docstring == "navigation links"

        self._assert_tiling(chunks, content)

    def test_generic_formats_use_document_chunks(self):
        """SQL and other structure-less formats chunk as documents."""
        parser = self._structural()
        content = "SELECT *\nFROM users\nWHERE active = 1;\n"
        chunks = parser.parse_content(content, "report.sql")

        assert len(chunks) == 1
        assert chunks[0].chunk_type == "document"
        assert chunks[0].name == "report"
        assert chunks[0].language == "sql"

    def test_oversized_generic_split_by_blank_lines(self):
        """A long structure-less file splits at blank lines within the cap."""
        parser = PlainTextParser()
        parser.max_document_lines = 10_000  # force the structural path
        paragraph = "rule { allow tcp from any to any }"
        content = "\n\n".join(paragraph for _ in range(400))
        chunks = parser.parse_content(content, "firewall.nft")

        assert len(chunks) > 1
        assert all(c.chunk_type == "document" for c in chunks)
        assert all(c.name == "firewall" for c in chunks)
        for chunk in chunks:
            assert len(chunk.content) <= parser.max_chunk_chars + 200
        self._assert_tiling(chunks, content)

    def test_minified_file_skipped(self):
        """Minified bundles produce no chunks."""
        parser = PlainTextParser()

        # One giant line (bundled JS)
        assert parser.parse_content("var a=1;" * 3000 + "\n" * 9, "bundle.js") == []
        # High average line length across enough lines for the average
        assert parser.parse_content("\n".join(["x" * 600] * 6), "app.min.css") == []

    def test_empty_content_returns_no_chunks(self):
        """Empty or whitespace-only content produces no chunks."""
        parser = PlainTextParser()
        assert parser.parse_content("", "x.sh") == []
        assert parser.parse_content("\n\n", "x.sh") == []

    def test_parse_file_size_limit(self, tmp_path):
        """Files above max_file_bytes produce no chunks."""
        parser = PlainTextParser()
        parser.max_file_bytes = 16
        big = tmp_path / "big.conf"
        big.write_text("[main]\n" + "option = value\n" * 50, encoding="utf-8")

        assert parser.parse_file(big) == []

    def test_parse_file_non_utf8_skipped(self, tmp_path):
        """Binary (non-UTF-8) files produce no chunks."""
        parser = PlainTextParser()
        binary = tmp_path / "blob.conf"
        binary.write_bytes(b"\xff\xfe\x00\x01binary")

        assert parser.parse_file(binary) == []


class TestParserRegistry:
    """Tests for parser registry."""

    def test_find_parser_for_python(self):
        """Test finding Python parser."""
        parser = find_parser(Path("test.py"))
        assert parser is not None
        assert isinstance(parser, PythonParser)

    def test_find_parser_for_unknown(self):
        """Test unknown file type."""
        parser = find_parser(Path("test.unknown"))
        assert parser is None

    def test_find_parser_for_markdown(self):
        """Test finding Markdown parser."""
        parser = find_parser(Path("doc.md"))
        assert parser is not None
        assert isinstance(parser, MarkdownParser)

    def test_find_parser_for_plain_text(self):
        """Configs, shell scripts and templates find the plain-text parser."""
        for name in ["deploy.sh", "app.conf", "ci.yaml", "Makefile", "Dockerfile"]:
            parser = find_parser(Path(name))
            assert parser is not None, name
            assert isinstance(parser, PlainTextParser), name
