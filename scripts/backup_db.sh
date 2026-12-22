#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="./backups"
mkdir -p "$BACKUP_DIR"

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
pg_dump "$DATABASE_URL" > "$BACKUP_DIR/markets_$TIMESTAMP.sql"

echo "Backup written to $BACKUP_DIR/markets_$TIMESTAMP.sql"
