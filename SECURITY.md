# Security Policy

## Encryption & Threat Model

Hakoniwa is designed as a **single-owner, self-hosted** personal intelligence system:

- **Authentication**: Browser access uses WebAuthn passkeys bound to `HAKONIWA_RP_ID` / `HAKONIWA_ORIGIN`. Programmatic & MCP access uses scoped `hk_` API keys.
- **Sealed Columns**: Sensitive personal columns (people notes, health records, journal text, LLM API keys, OAuth tokens) are encrypted at rest with `HAKONIWA_SEAL_KEY` (32-byte key via `hakoniwa/seal.py`). Keep this key backed up securely outside the database.
- **Zero-Trust Sandbox**: User/assistant-created mini-widgets in Sanctuary run inside `<iframe sandbox="allow-scripts">` without `allow-same-origin`.
- **Host Allowlist**: MCP endpoints enforce `HAKONIWA_ALLOWED_HOSTS` to prevent DNS rebinding attacks.

## Deployment Guidelines

- Never set `HAKONIWA_DEV_OWNER=true` on a network-accessible server.
- Place Hakoniwa behind HTTPS (e.g., Caddy, Nginx, or Cloudflare Tunnel) when exposing it beyond `localhost`, and update `HAKONIWA_RP_ID`, `HAKONIWA_ORIGIN`, and `HAKONIWA_ALLOWED_HOSTS` accordingly.
- Never commit `.env`, database dumps, or private API keys.

## Reporting a Vulnerability

Please open a private security advisory on GitHub (or contact the repository maintainer privately) rather than disclosing sensitive vulnerabilities in public issues.
