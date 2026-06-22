# Contributing to Harbinger

Thanks for considering a contribution. Harbinger is a small, opinionated tool with a clear scope — these guidelines are about helping good contributions land quickly, and about being honest up-front when a contribution doesn't fit.

---

## Before you start

### Is your change in scope?

Harbinger is **observe-only by design**. Pull requests that add or enable any of the following will be closed without merge:

- Filtering, routing, or modifying traffic on the way to Sentinel.
- Native WEC/WEF endpoint.
- Sentinel Log Analytics DCR push.
- Cloud LLM inference path (event content leaving the host).
- Interactive analyst-feedback UIs.

The rationale for each is in [`docs/architecture.md`](docs/architecture.md) § 6. If you think a strong case exists for revisiting one of these, open an issue first to discuss — don't open a PR cold.

### Where it makes sense to contribute

The areas most likely to land cleanly:

- **Classifier prompt tuning** — additional few-shot anchors for vendor-specific log shapes (Cisco, Palo Alto, Fortinet, SonicWall, NXLog, Splunk-forwarded, etc.).
- **Parser fixes** — RFC 3164/5424 edge cases, additional anomaly flags.
- **Documentation** — examples, recipes, deployment patterns, model benchmarks on different hardware.
- **Test coverage** — fixtures for log shapes Harbinger doesn't currently exercise.
- **Tooling and CI** — pre-commit hooks, lint rules, release gate improvements.
- **Performance** — listener throughput, classifier cache effectiveness, accumulator query speed.
- **Windows ingest** — more shapes (Snare, ArcSight CEF carrying Windows, custom NXLog modules).

### Found a security issue?

**Do not** open a public issue. See [`SECURITY.md`](SECURITY.md) for the private disclosure process.

---

## Development setup

```bash
git clone https://github.com/azurebeard/harbinger.git
cd harbinger
./scripts/install.sh
.venv/bin/pip install -e ".[dev,evtx]"
```

This installs Harbinger in editable mode plus the dev and evtx extras. The dev extra includes `pytest`, `pytest-asyncio`, `ruff`, `jsonschema`, and `python-evtx` (so EVTX replay tests can actually exercise the parser).

### Optional: pre-commit

Harbinger uses [pre-commit](https://pre-commit.com/) for a gitleaks scan that catches accidentally-committed secrets:

```bash
pip install pre-commit
pre-commit install
```

The hook is configured in [`.pre-commit-config.yaml`](.pre-commit-config.yaml).

---

## Running the tests

```bash
.venv/bin/pytest -q
```

Should report `215 passed, 1 skipped` against a clean checkout. The skip is `tests/integration/test_real_ollama.py` — opt-in via `HARBINGER_REAL_OLLAMA=1` if you have a local Ollama instance with `phi4-mini` pulled.

### Test layout

| Path | Purpose |
|---|---|
| `tests/test_*.py` | Unit tests grouped by module under test. |
| `tests/integration/` | Tests that exercise real subsystems (currently: real Ollama). Opt-in. |
| `tests/fixtures/` | Sample syslog data and Windows event payloads. |

### Schema-validation test

The schema-validation test (`tests/test_schema.py`) round-trips a generated report through `harbinger/schema/profile.schema.json`. If you change the output shape of the report, you must:

1. Update `harbinger/reporter.py` to produce the new shape.
2. Update `harbinger/schema/profile.schema.json` to match.
3. Bump the schema `$id` (see § "Public schema stability" below).
4. Update `docs/schema.md` with the new field documentation.
5. Update `docs/sample-profile.json` to include the new field.

The CI gate runs `python -c "import jsonschema; ..."` against the sample-profile to catch silent drift.

---

## Coding standards

### Lint

Harbinger uses [ruff](https://docs.astral.sh/ruff/) for linting and import sorting. The configuration lives in `pyproject.toml`:

- Line length: 100
- Target version: 3.11
- Selected rules: `E, F, W, I, B, UP, SIM`

Run:

```bash
.venv/bin/ruff check .
```

### Style

- Type hints on all public functions and dataclass fields. Internal helpers are flexible.
- Docstrings on public-facing modules and classes. Implementation comments only where the code's intent isn't obvious from the names.
- No `from typing import *`. Imports are explicit.
- Prefer `dataclasses.dataclass` over hand-rolled `__init__`.
- Async code uses `asyncio`. Don't mix in `trio` or `anyio`.
- Logging via `logging.getLogger(__name__)`. The CLI's `_configure_logging()` centralises level + format.

### What good comments look like

The codebase tries to follow this convention:

- **Don't explain what** the code does — names should do that.
- **Do explain why** when the reason isn't obvious from context (hidden constraint, workaround for an upstream bug, performance trade-off, security-relevant design choice).

### Tests for new code

Every new feature lands with tests. The convention:

- One `test_<module>.py` per module under `harbinger/`.
- Test the public surface, not the internal helpers.
- Use `pytest.mark.parametrize` for table-driven tests.
- For async code, the project is configured with `asyncio_mode = "auto"` — just write `async def test_...` and pytest-asyncio handles it.

---

## Public schema stability

Harbinger's public contract is defined in [`docs/schema.md`](docs/schema.md). The schema `$id` is the version marker.

| Type of change | Treatment |
|---|---|
| **Add a new optional field** | Patch release. No schema `$id` bump. Document in CHANGELOG and `docs/schema.md`. |
| **Add a new enum value to an existing field** | Minor release. Bump schema `$id`. |
| **Rename a field, change its type, or remove it** | Major release. Bump schema `$id`. Announce in CHANGELOG with a migration note. |

The same rules apply to:

- CLI flag names (renames are a major-version break; additions are minor).
- Configuration file keys (renames are a major-version break; additions are minor; default-value changes are minor).
- Heartbeat counter names (open set — new counters can land in any release; renames or removals are minor).

---

## Pull request workflow

1. **Open an issue first** for anything non-trivial (anything beyond a typo, a doc fix, a test fixture, or a one-line bug fix). The issue discussion is where the design conversation happens. PRs without prior issue discussion may be closed with a request to open one.
2. **Branch from `main`**. Use a descriptive branch name (`fix-parser-rfc3164-tag-pid`, `feat-classifier-confidence-floor`, `docs-sample-profile`).
3. **Make the change.** Keep the diff focused — one logical change per PR. If you find yourself adding "while I'm here" tweaks, split them into separate PRs.
4. **Run the local checks.**
    ```bash
    .venv/bin/ruff check .
    .venv/bin/pytest -q
    ```
5. **Update documentation.** If you changed observable behaviour, the change is incomplete without a doc update. Schema changes also require updating the JSON Schema and the sample profile.
6. **Write a clear commit message.** Follow the Conventional Commits convention loosely:
   - `feat: short summary` for new features
   - `fix: short summary` for bug fixes
   - `docs: short summary` for documentation
   - `chore: short summary` for tooling, dependency bumps, CI
   - `refactor: short summary` for internal cleanups with no observable change
   - `test: short summary` for test-only changes

   The body should explain *why*. The CHANGELOG entry for the next release is built from these messages — make them descriptive.
7. **Open the PR** against `main`. Link the issue. Describe the change in a couple of sentences. Note any documentation updates.
8. **Address review.** Code review aims for quality, not gatekeeping — assume good faith on both sides.
9. **Squash on merge** unless you have a specific reason not to. The default is one logical change → one commit on `main`.

---

## Release process

Releases are tag-driven and gated on CI.

1. Bump `__version__` in `harbinger/__init__.py` and `version = "..."` in `pyproject.toml`.
2. Add a `CHANGELOG.md` entry at the top.
3. Open a release PR. Merge after CI is green.
4. Tag the merge commit: `git tag -a v1.x.y -m "Harbinger v1.x.y"` and `git push origin v1.x.y`.
5. The `release.yml` workflow runs `pip-audit` and `pytest`, then creates a GitHub Release with auto-generated notes.

The CI gate is non-negotiable — a release that fails `pip-audit` (a CVE in a runtime dep) or `pytest` is blocked.

---

## Code of conduct

Be kind, be specific, be patient. Disagreements are about the work, not about people. We aim for clear, direct, technically rigorous discussion — no jargon, no name-calling, no "obviously".

Harbinger is a small project. The maintainer reserves the right to close any PR or issue that does not move the project forward. If your contribution is closed and you think that was wrong, say so on the closed thread — we'll re-open if the case is good.

---

## Where to ask questions

- **Bug reports / feature requests** — https://github.com/azurebeard/harbinger/issues
- **Security issues** — see [`SECURITY.md`](SECURITY.md)
- **General questions / discussion** — open a GitHub Discussion or an issue tagged `question`. Email is not a supported channel — keep the conversation public so the next person searching for the same question can find the answer.

Thanks again for contributing.
