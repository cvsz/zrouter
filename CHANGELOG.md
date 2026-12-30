# Changelog

All notable changes to zrouter will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Extract router settings/provider configuration and API-key loading into `zrouter_config.py`, curated model catalog into `zrouter_catalog.py`, inference/routing application into `zrouter_application.py`, and CLI dispatch into `zrouter_cli.py`; retain the legacy `zrouter.py` facade and public import identities.
- Add authenticated HTTP stream-disconnect and bounded concurrent-load regression tests.
- Add public, metadata-free `/livez` probes while keeping `/health` and operational endpoints bearer-authenticated.
- Add Docker runtime/web image build and smoke-test workflows, including synthetic-key container checks and Compose configuration validation.
- Add native OS keyring integration workflow for Linux SecretService, macOS Keychain, and Windows Credential Locker.
- Add a manual, one-request NVIDIA NIM smoke workflow gated by explicit typed authorization and the `NVIDIA_NIM_API_KEY` repository secret.

### Security
- Support bounded, regular-file-only, no-symlink reads for `ROUTER_TOKEN_FILE`; inject Docker Compose API keys and router tokens through mounted secrets instead of container environment values.
- Bind Docker Compose host ports to loopback by default and persist bot metadata/statistics in named volumes.
- Provision a writable, non-root application home in both container images.
- Keep the containerized vault fail-closed: Docker images do not mount a host native credential store, so vault secret CRUD is not available inside the default containers.

### Changed
- Split production runtime and web dependency manifests; ensure Flask/Gunicorn are installed in the web image.
- Add the extracted modules to setuptools, Docker images, Makefile lint, and build/source bundles.
- Change Docker health checks to use `/livez`, which does not disclose key status or require credentials.

### Operational
- Add an explicit migration and rollback runbook. Legacy vault migration is not backward-compatible with the prior plaintext implementation; rollback after migration requires a separately approved recovery procedure.
- Add an optional manual NVIDIA NIM smoke script with no retries, a fixed official NVIDIA endpoint, a curated model allowlist, and a synthetic prompt.

### Security
- Fail closed when live model discovery cannot match an explicitly configured route allowlist; no fallback to arbitrary live models.
- Do not infer a model's free/paid status from its name or route classification.
- Require exact model IDs or explicit glob patterns for route matching.
- Validate provider base URLs and reject non-loopback plaintext HTTP, embedded credentials, query strings, and fragments.
- Replace plaintext bot-vault persistence with native OS credential-store integration; reject unsupported/insecure backends and disable plaintext fallback.
- Detect legacy plaintext vault files and require explicit migration; keep credential values out of the on-disk JSON index.
- Add Dependabot configuration for weekly dependency vulnerability scanning (GitHub Actions + pip).
- Remove default `ROUTER_TOKEN=changeme` from `Dockerfile`, `Dockerfile.web`, and `.env.web` — no default credentials; token must be set at runtime.
- Change default gunicorn bind from `0.0.0.0` to `127.0.0.1` — prevents unauthenticated public exposure when run via `gunicorn -c gunicorn.conf.py web_app:app`.
- Add module-level `ROUTER_TOKEN` fail-closed check in `web_app.py` for gunicorn deployment (bypasses `main()`).
- Require a configured token for Gunicorn non-loopback effective binds, including CLI overrides; retain loopback-only host port mapping for Compose.
- Reject malformed/non-object JSON and oversized Flask request bodies before invoking the router; return 400 or 413 respectively.

### Changed
- Extract the HTTP adapter into `zrouter_http.py` and shared error/request-size contracts into `zrouter_contracts.py`; retain the public `zrouter.py` compatibility wrappers.
- Extract 3 bot enums and 17 serializable domain models into `zrouter_bot_models.py`; keep their original `zrouter_bot` import paths as compatibility re-exports.
- Extract `Vault`, `Memory`, and bot-home storage paths into `zrouter_bot_storage.py`; preserve the original `zrouter_bot` import surface.
- Extract `RateLimiter`, `Stats`, `TTLCache`, and `mask` into `zrouter_runtime.py`; preserve their original `zrouter` import paths.
- Include extracted modules and the keyring runtime dependency in Python packaging, Docker images, Makefile source bundles, lint, and regression tests.
- Introduce a dedicated provider registry module while preserving the existing ProviderConfig compatibility surface.
- Validate provider metadata before it is accepted by the router.
- Expand the test target to discover all test modules and include provider-registry and HTTP-boundary checks.
- Correct the CI Make invocation and reduce the unit-test job token to read-only permissions.
- Add CodeQL analysis for Python and GitHub Actions on main-branch pushes and pull requests.
- Restrict POSIX vault-index directory/file permissions to 0700/0600 and use atomic replacement; encryption/key management is delegated to the OS credential store.
- Remove private `provider.json` from release artifact copy steps; runtime credentials/config remain external.
- Retain `zcloud` as a compatibility alias for the `zrouter` CLI.
- Add `pytest-cov` to dev dependencies to enable coverage measurement.

### Fixed
- `make lint` fails: 3 unused exception variables (F841) — `zrouter.py`, `web_app.py`
- `make format --check` fails: 4 files unformatted — `web_app.py`, `gunicorn.conf.py`, `make_icon.py`
- CI `ci-cd.yml` uses `.venv/bin/make` but `make` is not in `.venv/bin/`
- Windows build `build-windows.yml` references nonexistent `zcloud-gui.py`
- `Dockerfile.web` healthcheck uses `${ROUTER_TOKEN}` not set as ENV → always 401
- `Dockerfile` healthcheck uses `${ROUTER_TOKEN}` not set as ENV → always 401
- `CHANGELOG.md` references `zcloud-gui.py`/`zcloud-tui.py`/`zcloud` (actual: `zrouter-gui.py`/`zrouter-tui.py`/`zrouter`)
- README badges reference non-existent workflows and unverified "100% coverage"
- Fix `chat_stream()` `UnboundLocalError` when `open_chat_stream()` raises `RouterError` — error now propagates instead of being masked — `zrouter_application.py`
- Fix same `UnboundLocalError` pattern in `web_app.py` streaming handler — `web_app.py`
- Fix HTTP response resource leaks in `probe()` and `available_ids()` — responses now closed on all code paths — `zrouter_application.py`
- Replace real API keys in `.env` and `.env.web` with placeholders — no credentials on disk

## [1.0.0] - 2026-11-15

### Added

- **Core Router**: Full-featured OpenAI-compatible proxy/router for NVIDIA NIM endpoints
- **Model Allowlisting**: Free-only model filtering to prevent accidental paid model calls
- **Multi-Key Rotation**: Automatic key rotation on HTTP 429 with Retry-After honoring
- **Per-Key Rate Limiting**: Token-bucket style rate limiter per API key
- **Exponential Backoff**: Per (key, model) pair backoff on failures
- **Streaming Support**: SSE streaming with failover before the first byte
- **Response Caching**: Cache for temperature == 0, no tools, non-stream requests
- **Persistent Stats**: Per model / per key counters (ok, fail, 429, latency)
- **OpenAI-Compatible Proxy**: Full /v1/chat/completions, /v1/embeddings endpoints
- **CLI**: `chat`, `list`, `probe`, `stats`, `keys`, `serve`, `models`, `discover`, `providers`
- **GUI**: Tkinter-based desktop GUI (`zrouter-gui.py`)
- **TUI**: Textual-based terminal UI (`zrouter-tui.py`)
- **Models Catalog**: 40 models across 14 providers with free/paid metadata
- **Provider Configuration**: provider.json for multi-provider API key management
- **CLI Executable**: `zrouter` shell script entry point

### Features Implemented

- Model discovery from NVIDIA API
- Per-key rate limiting with token bucket
- Key rotation on HTTP 429 with bench/cooldown
- Per-key rate limiting and exponential backoff
- Stream failover before first byte
- Response caching for temperature == 0
- Persistent stats (per model / per key)
- Local OpenAI-compatible proxy server
- JSON config file for routes / limits
- Thread-safe, type-annotated, input-validated

### Bug Fixes

- Fixed TUI Static.expand crash
- Fixed plan() route fallback for live-discovered models
- Key rotation status view
- Cache only when temperature == 0
- Streaming failover before first byte

### Bugs Fixed

- `key.dead`, `key.benched_until`, `hits_429`, `ok` accessed without lock in multi-threaded environments
- `chat()` crash with `IndexError` when NVIDIA sends empty `choices`
- `available_ids()` cached model list permanently without expiration
- `--route` CLI received only route in `DEFAULT_ROUTES`, rejected route added via config
- `chat_stream()` may close upstream response if client cancels mid-stream
- `Settings.load()` used `setattr` without validation

### Architecture Upgrades

- Separated configuration layer (`Settings`) from router (`FreeRouter`) clearly
- `Settings.load()` validates type of each key
- `Stats` uses atomic file writing (`tmp + os.replace`)
- `TTLCache` supports TTL and LRU eviction with lock
- `RouterError` attaches HTTP status code every time
- `_read_body()` combines reading and converting request body with size limit

### Security

- API key masking in logs and display
- Request body size limit (16 MiB hard cap)
- Request body must be JSON object
- Paid model rejection (allowlist enforcement)
- Thread-safe counters and state management

## [0.1.0] - 2026-11-01

### Added

- Initial release of NVIDIA Free-Model Router
- Basic chat functionality
- Model allowlisting
- Key rotation on 429
- Basic CLI
