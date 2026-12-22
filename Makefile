.PHONY: up migrate check backup

up:
	docker compose -f infrastructure/docker-compose.yml up -d

migrate:
	cd backend && alembic upgrade head

check:
	cd backend && ruff check . && mypy app
	cd frontend && npx tsc --noEmit && npm run test -- --run && npm run build

backup:
	./scripts/backup_db.sh
