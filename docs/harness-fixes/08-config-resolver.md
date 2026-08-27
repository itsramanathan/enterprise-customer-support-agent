# Fix 08 — One database-endpoint resolver for Python, gate, and e2e

Closes the remainder of D5 and review point #4.

## Problem (as it is at HEAD)

Three resolvers, two of them wrong on this machine:

| path | resolves how | on a clean checkout with `.env` holding `POSTGRES_PORT=55432` |
|---|---|---|
| `api/config.py` `Settings` | pydantic `env_file=".env"`; `database_url` default is a literal with port **5432** | wrong port unless `DATABASE_URL` exported |
| `tools/harness/gate.py` `_compose_database_url` | `POSTGRES_PORT` env → `.env` → 5432 (fixed in Step 0) | right |
| `e2e/fixtures.ts` `databaseUrl()` | `E2E_DATABASE_URL` → `DATABASE_URL` → `POSTGRES_PORT` (env, `.env` via dotenv) → 5432 | right |

So `tests/api/conftest.py` (`infra_settings = Settings(...)`) still needs a
manual `export DATABASE_URL=...` and otherwise reports SKIPPED-BLOCKING —
loud, but still a manual step the review calls out.

## Design — precedence lives in `Settings`, everyone else imports it

### 1. `api/config.py`

- New setting `postgres_port: int = 5432` (env `POSTGRES_PORT`).
- `database_url: str | None = None` (env `DATABASE_URL`). A model validator
  fills it, when unset, from the compose defaults with `postgres_port`
  substituted — the same literal user/password/db the compose file
  declares, referenced from one constant `COMPOSE_POSTGRES_DEFAULTS` in
  `config.py` (not duplicated in gate.py or fixtures.ts as strings; e2e
  keeps its TS copy but a test pins the two to be equal — see §4).
- Precedence, documented in the module docstring and tested:
  1. explicit constructor argument (CLI override)
  2. process environment
  3. repo-root `.env` (pydantic `env_file`, resolved from the **repo
     root**, not CWD — set `env_file` to an absolute path computed from
     `__file__`, so `pytest` run from any directory sees the same file)
  4. compose defaults with `POSTGRES_PORT` applied
- `Settings.database_fingerprint` property: `host:port/dbname` plus the
  first 8 hex of sha256(dsn) — never the DSN. Used everywhere evidence is
  recorded.

### 2. `gate.py`

Delete `_env_file_value` and `_compose_database_url`; `observe_conditions`
uses `Settings().database_url` and records `Settings().database_fingerprint`
in `conditions`. `_redact` stays for any DSN that appears in command output.

### 3. `tests/api/conftest.py`

`infra_settings` unchanged in shape — it now resolves correctly because
`Settings` does. The SKIPPED-BLOCKING path stays (a genuinely unreachable
DB must still fail loudly), and its message prints the fingerprint, not the
DSN.

### 4. e2e parity

`e2e/fixtures.ts` `databaseUrl()` precedence is already the same order; add
`databaseFingerprint()` with the same algorithm (sha256 first 8 hex) and log
it from `global-setup.ts`. A Python test (`tests/invariants/test_database_
resolver_parity.py`) parses the TS constant for the default DSN template and
asserts it equals `COMPOSE_POSTGRES_DEFAULTS` rendered — the two copies
cannot drift silently.

### 5. Secrets never in evidence

Universal test: every string written into a gate's `evidence` or
`conditions` by `gate.py`, and every `SKIPPED-BLOCKING` message, is run
through a redaction assertion (`postgresql://` with a password segment
must not appear). Already partly done via `_redact`; make it a test.

### 6. Documentation

`.env.example`: state the precedence order verbatim. `docs/harness-design.md`
gains "Configuration resolution" with the table. Delete the "Python-side
infra tests still need DATABASE_URL" limitation from the defects doc.

## Tests — RED first, own commit

`tests/api/test_config_resolution.py` (new): each precedence level wins
over the next (monkeypatched env + temp `.env` + constructor arg);
`POSTGRES_PORT=55432` in `.env` alone yields a DSN on 55432; fingerprint
excludes password; `env_file` resolves from repo root regardless of CWD.
`tests/harness/test_gate_uses_settings.py`: `gate.py` has no
`_compose_database_url`/`_env_file_value` (AST) and `observe_conditions`
records the fingerprint. Parity test from §4. Redaction test from §5.

Real-infra confirmation (not mocked; runs when the compose stack is up):
`pytest tests/api -q` with **no** `DATABASE_URL` exported and `.env`
carrying `POSTGRES_PORT=55432` shows 0 SKIPPED-BLOCKING. Report that run's
summary line.

## Commits

1. `harness(fix08): RED — single database resolver, fingerprint, parity`
2. `harness(fix08): GREEN — Settings owns precedence; gate and conftest resolve through it`

No gate runs. Report counts, mypy, shas, files, and the real-infra summary.

## Non-goals

Redis/other endpoints (same pattern, not needed by any current check);
frontend runtime config.
