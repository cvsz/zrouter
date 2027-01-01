# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 1.0.x   | :white_check_mark: |
| < 1.0   | :x:                |

## Reporting a Vulnerability

We take the security of zrouter seriously. If you discover a security vulnerability, please report it to us.

### How to Report

Please do not report security vulnerabilities through public GitHub issues.

Instead, use GitHub's private vulnerability reporting feature if it is enabled for this repository. If it is unavailable, contact the repository owner privately through an authenticated channel. Do not disclose vulnerabilities in public issues.

Include as much of the following information as possible to help us better understand and resolve the issue:

- Type of issue (e.g., buffer overflow, SQL injection, cross-site scripting, etc.)
- Full paths of source file(s) related to the manifestation of the issue
- Location of the affected source code (tag/branch/commit or direct URL)
- Any special configuration required to reproduce the issue
- Step-by-step instructions to reproduce the issue
- Proof-of-concept or exploit code (if possible)
- Impact of the issue, including how an attacker might exploit the vulnerability

This information will help us triage your report more quickly.

## Security Policy

zrouter is designed with security in mind:

- **No hardcoded API keys** - All API keys must be provided via environment variables or provider.json (which is gitignored)
- **No secrets in Docker images** - provider.json is not copied into Docker images
- **Token-based authentication** - The proxy server supports bearer token authentication via `ROUTER_TOKEN` or a bounded `ROUTER_TOKEN_FILE`. It is **mandatory** when binding to a non-loopback interface (e.g. `0.0.0.0`); `serve()` fails closed without it. `/health` and `/stats` require a valid token when one is configured. `/livez` is the only intentionally public health probe and returns only `{"ok": true}`.
- **Input validation** - All request bodies are validated as JSON objects
- **Request size limits** - Maximum request body size is 16 MiB
- **Thread-safe** - All shared state is protected by locks
- **No system command execution** - No shell=True or similar dangerous patterns

## Supported Providers

zrouter supports multiple LLM providers:

| Provider | Base URL | Env Var |
|----------|----------|---------|
| NVIDIA | https://integrate.api.nvidia.com/v1 | NVIDIA_API_KEYS |
| OpenRouter | https://openrouter.ai/api/v1 | OPENROUTER_API_KEYS |
| Groq | https://api.groq.com/openai/v1 | GROQ_API_KEYS |
| Together AI | https://api.together.xyz/v1 | TOGETHER_API_KEYS |
| Google | https://generativelanguage.googleapis.com/v1beta/openai/ | GOOGLE_API_KEYS |
| DeepSeek | https://api.deepseek.com/v1 | DEEPSEEK_API_KEYS |
| Meta | https://integrate.api.nvidia.com/v1 | META_API_KEYS |
| Mistral AI | https://api.mistral.ai/v1 | MISTRAL_API_KEYS |
| Qwen | https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1 | QWEN_API_KEYS |
| ZEAZ | https://zeaz.ai/v1 | ZEAZ_API_KEYS |
| OpenAI | https://api.openai.com/v1 | OPENAI_API_KEYS |
| Anthropic | https://api.anthropic.com/v1 | ANTHROPIC_API_KEYS |
| Gemini | https://generativelanguage.googleapis.com/v1beta/openai/ | GEMINI_API_KEYS |
| Cerebras | https://api.cerebras.ai/v1 | CEREBRAS_API_KEYS |

## Security Best Practices for Users

1. **Never commit API keys** - provider.json is gitignored for a reason
2. **Use environment variables** - Prefer environment variables over provider.json for production
3. **Use ROUTER_TOKEN** - Always set ROUTER_TOKEN when running the proxy on public interfaces
4. **Limit key scope** - Use API keys with the minimum required permissions
5. **Rotate keys regularly** - Rotate API keys periodically
6. **Monitor usage** - Check stats endpoint for unusual activity

## Container security notes

- Docker Compose binds host ports to `127.0.0.1` by default. Use a separately reviewed reverse-proxy/TLS path for external access.
- Docker Compose mounts NVIDIA API keys and router tokens as files under `/run/secrets`; local source files under `secrets/` are gitignored.
- Container images run as a non-root user and persist bot metadata/statistics in named volumes.
- Native OS credential stores are not mounted into the default containers. Vault secret CRUD therefore fails closed inside Docker; use a host-native runtime with SecretService/Keychain/Credential Locker for vault operations.

## Known limitations

- Bot vault values are stored in a supported native OS credential store (SecretService, macOS Keychain, or Windows Credential Locker). The JSON index contains metadata only. Unsupported/insecure keyring backends are rejected and plaintext fallback is disabled. Headless Linux without SecretService cannot use vault operations until a native credential store is configured. Legacy plaintext vaults are rejected until an explicit migration is run; migration does not guarantee secure erasure of historical filesystem blocks, snapshots, or backups. Cooperative zrouter processes running under the same native account and private BOT_HOME use a persistent service-wide OS advisory lock and reload the index while locked; do not remove or replace the lock file while zrouter is running. This is not a keyring compare-and-swap guarantee against other applications, older zrouter versions, different BOT_HOME directories, or direct keyring writers. Stop all such writers before migration or recovery. A process or machine crash between keyring and index writes can leave a partial migration, orphaned value, or (after a delete) a metadata record without its credential; the next migration refuses existing collisions and preserves the legacy index. Back up the index securely before migration, and have the account owner inspect and reconcile the native store and legacy index offline with all writers stopped before retrying; never delete or overwrite a colliding credential automatically. Atomic index replacement and compensating rollback do not constitute a durable transaction across the OS store and filesystem.
- Local bot memory, routine, and skill stores are also JSON files. Treat access to the bot data directory as access to its contents.
- Model discovery reports upstream availability only. Newly discovered models are not considered free until explicitly curated in the model catalog and route allowlist.
