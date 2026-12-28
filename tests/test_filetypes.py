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

"""Tests for the shared file-type registry."""

from qmcp.filetypes import (
    CODE_EXTENSIONS,
    DEFAULT_INDEX_PATTERNS,
    TEXT_EXTENSION_LANGUAGES,
    TEXT_EXTENSIONS,
    WATCHED_EXTENSIONS,
    is_secret_file,
    matches_text_name,
)


class TestFiletypes:
    """Tests for the canonical extension/name registry."""

    def test_default_patterns_cover_code_and_text(self):
        """The default glob list spans code, docs and plain-text formats."""
        for pattern in ["*.py", "*.md", "*.sh", "*.conf", "*.yaml", "*.json", "*.css"]:
            assert pattern in DEFAULT_INDEX_PATTERNS, pattern
        # Name-level patterns match at any depth in the gitignore matcher
        assert "Makefile*" in DEFAULT_INDEX_PATTERNS
        assert "Dockerfile*" in DEFAULT_INDEX_PATTERNS
        assert "*.env.example" in DEFAULT_INDEX_PATTERNS

    def test_watched_extensions_derive_from_registry(self):
        """The watcher set is exactly code extensions plus text extensions."""
        assert WATCHED_EXTENSIONS == frozenset(CODE_EXTENSIONS) | TEXT_EXTENSIONS

    def test_default_patterns_cover_every_registered_extension(self):
        """Every registered extension has a glob in the default patterns."""
        for extension in (*CODE_EXTENSIONS, *TEXT_EXTENSIONS):
            assert f"*{extension}" in DEFAULT_INDEX_PATTERNS, extension

    def test_extension_language_map(self):
        """Every plain-text extension maps to its language label."""
        assert TEXT_EXTENSION_LANGUAGES[".sh"] == "shell"
        assert TEXT_EXTENSION_LANGUAGES[".yml"] == "yaml"
        assert TEXT_EXTENSION_LANGUAGES[".service"] == "systemd"
        assert TEXT_EXTENSION_LANGUAGES[".nft"] == "nft"

    def test_matches_text_name(self):
        """Name patterns catch Makefile/Dockerfile variants and env samples."""
        assert matches_text_name("Makefile")
        assert matches_text_name("Makefile.am")
        assert matches_text_name("Dockerfile")
        assert matches_text_name("Dockerfile.prod")
        assert matches_text_name("app.env.example")
        assert not matches_text_name("makefile")
        assert not matches_text_name("notes.txt")

    def test_is_secret_file(self):
        """Key material matches case-insensitively; source files do not."""
        assert is_secret_file("server.pem")
        assert is_secret_file("SERVER.KEY")
        assert is_secret_file("id_rsa")
        assert is_secret_file("id_ed25519.pub")
        assert is_secret_file("site.p12")
        assert not is_secret_file("main.py")
        assert not is_secret_file("keyboard.conf")
