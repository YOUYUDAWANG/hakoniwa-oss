# Contributing to Hakoniwa

Thank you for your interest in Hakoniwa!

## Local Development

1. Install Python 3.12+, PostgreSQL 16+, Node.js 20+, and `uv`.
2. Sync dependencies:
   ```bash
   uv sync --extra dev
   ```
3. Run the privacy boundary & unit tests:
   ```bash
   uv run pytest tests/test_open_source_boundary.py -q
   HAKONIWA_TEST_DATABASE_URL="postgresql://..." uv run pytest -q
   ```
4. Check frontend ES module syntax:
   ```bash
   for f in $(find hakoniwa/static -name '*.js' ! -path '*/vendor/*' ! -path '*/agent-ui/*'); do
     node --input-type=module --check < "$f"
   done
   ```

## Hygiene Rules

- Never commit real credentials, private keys, personal email addresses, home directory paths, or copyrighted character assets.
- All new integrations must default to **disabled** when their environment variables are empty, and clearly display an unconfigured state in the UI.
- Keep commits focused and well-tested.
