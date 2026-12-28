# AGENTS.md - Instructions for AI Agents

This file contains instructions for AI agents working on or with this project.

## Project Overview

- **Project Name**: qmcp (QDrant MCP Server)
- **Purpose**: Semantic search server for code and documentation using Qdrant vector database
- **Language**: Python 3.11+
- **Framework**: FastMCP (MCP Python SDK)

## Key Commands

### Quick Start

```bash
# Install dependencies
make install

# Install as MCP server for OpenCode
make mcp-install

# Run tests
make test

# Lint code
make lint
```

### Development

```bash
# Run in development mode (with MCP inspector)
make mcp-dev

# Run with coverage
make test-cov

# Format code
make format
```

## Architecture

See [ARCHITECTURE.md](./ARCHITECTURE.md) for detailed system architecture.

## File Structure

```
qmcp/
├── src/
│   ├── qmcp/
│   │   ├── server.py      # FastMCP server, tools definition
│   │   ├── client.py     # Qdrant client wrapper
│   │   ├── config.py     # Pydantic settings
│   │   ├── indexer.py    # Code indexing logic
│   │   ├── watcher.py    # File system watcher
│   │   ├── cleanup.py    # Stale vector cleanup
│   │   ├── logging_config.py  # Logging configuration
│   │   ├── parser/       # Multi-language parsers
│   │   │   ├── base.py   # Parser interface
│   │   │   ├── python.py # AST parser
│   │   │   └── multi.py  # tree-sitter parsers
│   │   └── models.py     # Pydantic models
│   └── main.py           # Entry point
├── tests/
│   ├── test_server.py
│   ├── test_indexer.py
│   ├── test_parser.py
│   ├── test_watcher.py
│   └── test_cleanup.py
├── chart/                # Helm chart (optional, for production)
├── Makefile
└── pyproject.toml
```

## Adding New Features

### Adding a New Tool

1. Add tool function to `src/qmcp/server.py`:
   ```python
   @mcp.tool()
   async def my_new_tool(param: str = Field(...)) -> dict:
       """Tool description for LLM."""
       # Implementation
       return result
   ```

2. Add tests to `tests/test_server.py`

3. Update README.md with tool documentation

### Adding a New Parser

1. Create parser class in `src/qmcp/parser/`
2. Implement `BaseParser` interface:
   - `can_parse(file_path)` - check if parser handles this file
   - `parse_file(file_path)` - parse file and return chunks
3. Add parser to `PARSERS` list in `parser/__init__.py`
4. Add tests

### Adding Configuration

1. Add environment variable to `.env.example`
2. Add to `Settings` class in `src/qmcp/config.py`
3. Update README.md with documentation

### Automatic File Indexing

When implementing features that add or modify files in the project, ensure automatic indexing is enabled:

1. **Use the `WATCH_PATHS` environment variable** - Set paths that should be watched for changes
2. **Enable the file watcher** - Start the watcher with `qdrant_watch_start` or automatically on server start
3. **Ensure incremental indexing** - New features should support incremental mode (`mode="incremental"`) to only update changed files

For this project, one **global MCP server can be shared across multiple repositories**. Implement and use automatic indexing on two levels:

- **Server level**: start watcher automatically for configured `WATCH_PATHS` during MCP startup
- **Agent/session level**: when an agent starts working in a workspace, call `qdrant_get_status` and ensure the workspace root is covered; if not, call `qdrant_watch_ensure(paths=[workspace_root])`

Important behavior for multi-project usage:
- Do **not** replace already watched paths when enabling indexing for the current workspace
- Prefer `qdrant_watch_ensure` over `qdrant_watch_start` for agent-driven workspace activation
- Use `qdrant_watch_start` only when you intentionally want to replace the full watch set

The indexer automatically respects `.gitignore` - ensure your implementation follows this pattern:
- Exclude `node_modules/`, `vendor/`, `.venv/`, `__pycache__/`
- Exclude build artifacts (`dist/`, `build/`, `*.class`, `*.o`)
- Exclude generated files (`*.pyc`, `*.pyo`, `.pytest_cache/`)
- Exclude IDE settings (`.idea/`, `.vscode/`, `*.swp`)

## Testing

### Running Tests

```bash
# All tests
make test

# With coverage
make test-cov

# Specific test file
pytest tests/test_parser.py -v
```

### Test Structure

- `tests/test_server.py` - MCP tools tests
- `tests/test_indexer.py` - Indexer tests
- `tests/test_parser.py` - Parser tests
- `tests/test_watcher.py` - Watcher tests
- `tests/test_cleanup.py` - Cleanup tests

## Integration with OpenCode

### Installation

```bash
# Add MCP server to OpenCode
opencode mcp add qmcp uv run python -m qmcp.server
```

Or edit `~/.config/opencode/opencode.json` directly (for environment variables):

```json
{
  "mcp": {
    "qmcp": {
      "type": "local",
      "command": ["uv", "run", "python", "-m", "qmcp.server"],
      "environment": {
        "QDRANT_URL": "http://192.168.218.190:6333",
        "WATCH_PATHS": "/home/user/shared-docs,/home/user/shared-snippets"
      }
    }
  }
}
```

### Manage MCP Servers

```bash
opencode mcp list          # List all MCP servers
opencode mcp debug qmcp    # Debug connection issues
opencode mcp logout qmcp   # Remove MCP server
```

### Available Tools

Once configured, OpenCode will have access to:

- `qdrant_search` - Semantic search
- `qdrant_index_directory` - Index code
- `qdrant_reindex` - Full/incremental reindex
- `qdrant_list_collections` - List collections
- `qdrant_get_collection_info` - Collection details
- `qdrant_delete_collection` - Delete collection
- `qdrant_watch_start` - Start watcher
- `qdrant_watch_ensure` - Ensure current workspace is watched without dropping others
- `qdrant_watch_stop` - Stop watcher
- `qdrant_cleanup` - Clean stale vectors
- `qdrant_get_status` - Server status

## Troubleshooting

### Qdrant Connection Failed

1. Verify Qdrant is running: `curl http://192.168.218.190:6333`
2. Check network connectivity
3. Verify QDRANT_URL environment variable

### Indexing Not Working

1. Check file permissions
2. Verify embedding model is available
3. Check logs for parsing errors

## Code Style

- **Linter**: ruff
- **Formatter**: ruff format
- **Type Checker**: mypy
- **Line Length**: 100 characters
- **Python Version**: 3.11+

## Common Patterns

### Async Tool

```python
@mcp.tool()
async def my_tool(param: str) -> dict:
    """Description for LLM."""
    # Async operations
    result = await async_function()
    return {"result": result}
```

### Adding Configuration

```python
import os

# From environment
value = os.getenv("MY_VAR", "default")

# From pydantic settings
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    my_var: str = "default"

settings = Settings()
```

### Error Handling

```python
@mcp.tool()
async def safe_tool() -> dict:
    try:
        result = risky_operation()
        return {"status": "success", "data": result}
    except SpecificError as e:
        return {"status": "error", "message": str(e)}
```

## Communication

- **Language**: All communication with users should be in Russian
- **Code comments**: All code comments must be in English
- **Documentation**: Project documentation in English (README.md, etc.)

## Code Comments Guidelines

All code should include detailed comments in English. This includes:

- Module-level docstrings explaining the purpose of each module
- Class docstrings with description, parameters, and return values
- Function/method docstrings with:
  - Brief description
  - Detailed explanation of parameters (type, purpose)
  - Return value description
  - Any exceptions that may be raised
  - Usage examples where helpful
- Inline comments for complex logic or non-obvious decisions

Example:

```python
"""
Module for handling Qdrant client operations.

This module provides a wrapper around the Qdrant client library,
abstracting common operations like collection management and vector search.
"""

class QdrantWrapper:
    """
    Wrapper class for Qdrant client operations.
    
    Provides high-level interface for interacting with Qdrant vector database,
    including collection CRUD operations and semantic search functionality.
    
    Attributes:
        client: The underlying Qdrant client instance
        collection_name: Name of the active collection
    """
    
    def search(self, query: str, limit: int = 10) -> list[dict]:
        """
        Perform semantic search on the collection.
        
        Args:
            query: The search query string
            limit: Maximum number of results to return (default: 10)
            
        Returns:
            List of dictionaries containing search results with scores
            
        Raises:
            ConnectionError: If unable to connect to Qdrant server
            ValueError: If collection does not exist
        """
        # Implementation...
```

## Publishing to PyPI

Publishing is fully automated via GitHub Actions **trusted publishing (OIDC)** —
no API tokens and no `~/.pypirc` are involved. The workflow
`.github/workflows/pypi-publish.yml` triggers on every **published GitHub Release**
(and on manual dispatch): it runs the test suite, builds the distributions
with hatch, checks them with twine, and publishes to PyPI via
`pypa/gh-action-pypi-publish`.

### Release Process

```bash
# 1. Bump the version in all places:
#    - pyproject.toml           (version = "X.Y.Z")
#    - src/qmcp/__init__.py     (__version__)
#    - version badges in README.md and README.ru.md
#    - CHANGELOG.md             (rename [Unreleased] -> [X.Y.Z] - YYYY-MM-DD)

# 2. Sanity-check locally
make test && rm -rf dist/ && uv build

# 3. Commit, tag and push
git commit -am "release: vX.Y.Z - <summary>"
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push && git push origin vX.Y.Z

# 4. Publish the GitHub Release - this triggers the PyPI publish workflow
gh release create vX.Y.Z --title "vX.Y.Z - <summary>" --notes "<changelog section>"

# 5. Verify the run and the result
gh run watch --workflow=pypi-publish.yml
# PyPI page: https://pypi.org/project/qmcp-qdrant/
```

### Security Rules
- **Never** store PyPI tokens in AGENTS.md, .env, or any git-tracked files —
  trusted publishing means no tokens exist anywhere
- The PyPI project `qmcp-qdrant` has a Trusted Publisher bound to owner
  `BigKAA`, repository `qmcp`, workflow `pypi-publish.yml`. Do not rename the
  workflow file without updating the publisher settings on pypi.org

## Dependencies

Key dependencies in `pyproject.toml`:

- `mcp[cli]` - MCP server framework
- `qdrant-client[fastembed]` - Qdrant client + embeddings
- `tree-sitter` - Code parsing (core parser API)
- `tree-sitter-language-pack` - Grammar bindings for the tree-sitter parsers (maintained fork of `tree-sitter-languages`, installs on Python 3.13+)
- `watchdog` - File system watching
- `pytest` - Testing
- `ruff` - Linting/formatting
