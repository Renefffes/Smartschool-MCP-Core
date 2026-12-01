# Contributing to Smartschool MCP

Thank you for your interest in contributing! This document explains how to get
started, what we expect, and how the project works.

---

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [Getting Started](#getting-started)
- [Development Setup](#development-setup)
- [Project Structure](#project-structure)
- [Making Changes](#making-changes)
- [Tests](#tests)
- [Commit & PR Conventions](#commit--pr-conventions)
- [Release Process](#release-process)

---

## Code of Conduct

This project follows the [Contributor Covenant v2.1](CODE_OF_CONDUCT.md).
Please read it before participating.

---

## Getting Started

1. **Fork** the repository and clone your fork:
   ```bash
   git clone https://github.com/<your-username>/Smartschool-MCP.git
   cd Smartschool-MCP
   ```

2. **Install [uv](https://docs.astral.sh/uv/)** (if you don't have it):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

3. **Install all dependencies**, including dev tools:
   ```bash
   uv sync --extra dev
   ```

4. **Install pre-commit hooks** (runs linters automatically on `git commit`):
   ```bash
   uv run pre-commit install
   ```

---

## Development Setup

### Environment Variables (for manual testing only)

Running tools against a real Smartschool account requires credentials.
Copy the example and fill it in — **never commit `.env`**:

```bash
cp .env.example .env   # if it exists, otherwise create it manually
```

```dotenv
SMARTSCHOOL_USERNAME=your_username
SMARTSCHOOL_PASSWORD=your_password
SMARTSCHOOL_MAIN_URL=your-school.smartschool.be
SMARTSCHOOL_MFA=YYYY-MM-DD
```

### Running the server locally

```bash
# stdio mode (Claude Desktop)
uv run smartschool-mcp

# HTTP mode (claude.ai / remote)
uv run smartschool-mcp --transport streamable-http --port 8000
```

---

## Project Structure

```
smartschool_mcp/
├── __init__.py          # Package version
├── __main__.py          # CLI entry point and transport selection
├── core.py              # JSON-RPC dispatch + tool registry
├── stdio_transport.py   # stdio transport
├── http_transport.py    # Streamable HTTP transport (raw sockets)
├── session.py           # Lazy, TTL-cached, liveness-probed session
├── guard.py             # Login lockout guard (imports smartschool)
├── settings.py          # SMARTSCHOOL_* validation
└── server.py            # `mcp` instance and `session` helper

tests/                   # test_core, test_stdio, test_http, test_session, ...

.github/
├── workflows/
│   ├── ci.yml       # Lint, typecheck, test matrix (Python 3.10–3.13)
│   └── publish.yml  # Build, publish to PyPI + MCP Registry on release
├── ISSUE_TEMPLATE/  # Structured bug/feature templates
└── PULL_REQUEST_TEMPLATE.md
```

---

## Making Changes

### Adding a new tool

1. Find the corresponding class in the
   [smartschool library](https://github.com/svaningelgem/smartschool).
   [`docs/portal-api/`](docs/portal-api/README.md) maps the website's calls to
   library classes.
2. Register it with `@mcp.tool(description=..., input_schema=...)` and call
   `session()` inside the body (see `README.md`).
3. Import `smartschool` classes **inside** the function body, so startup stays
   free of heavy imports (`tests/test_session.py` checks this).
4. Raise `ToolError` for a clean error; other exceptions are reported as
   `isError` results automatically.
5. Add tests, update `CHANGELOG.md` and `README.md`, and list the tool under
   `tools` in `manifest.json` (`tests/test_mcpb_bundle.py` checks this).

### Changing the transports

`stdio_transport.py` and `http_transport.py` use only the standard library.
Keep it that way: every import costs startup time on a 0.1 vCPU machine.

### Writing tests

- All tests run without real credentials: patch `smartschool_mcp.server.session`
  (or `smartschool_mcp.session._new_session`) with a `MagicMock`.
- Mark any test that needs real credentials with `@pytest.mark.integration`.
- Test **error paths** too: make the smartschool class raise and assert the
  tool result has `isError: true`.

---

## Commit & PR Conventions

We use [Conventional Commits](https://www.conventionalcommits.org/):

| Prefix | When to use |
|--------|-------------|
| `feat:` | New tool or feature |
| `fix:` | Bug fix |
| `docs:` | Documentation only |
| `refactor:` | Code change with no behaviour change |
| `test:` | Adding or fixing tests |
| `ci:` | CI/CD changes |
| `chore:` | Dependency bumps, tooling |

**Breaking changes** must include `BREAKING CHANGE:` in the commit footer
(or `!` after the prefix: `feat!:`).

PR titles should also follow this format — the CI checks it.

---

## Release Process

Releases are fully automated via GitHub Actions:

1. Bump `version` in `pyproject.toml`, `smartschool_mcp/__init__.py`, and
   `server.json` — all three must match.
2. Update `CHANGELOG.md`: move `[Unreleased]` entries under a new version heading.
3. Open a PR, get it merged to `main`.
4. Create a GitHub Release (tag `vX.Y.Z`) — the `publish.yml` workflow then:
   - Builds the wheel and sdist with `uv build`
   - Publishes to PyPI via OIDC trusted publishing (no API key needed)
   - Publishes to the MCP Registry
