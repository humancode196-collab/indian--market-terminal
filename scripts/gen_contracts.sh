#!/usr/bin/env bash
set -euo pipefail

# Exports Pydantic JSON Schema from backend/app/contracts -> frontend/src/contracts/
# Run from repo root: ./scripts/gen_contracts.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$REPO_ROOT/backend"

python -m app.contracts.export_schema "$REPO_ROOT/frontend/src/contracts/schema.json"
