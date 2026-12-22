---
description: Run all backend and frontend verification checks
---
Review the raw output of all automated checks below and fix any failures before reporting done.

Backend lint & types:
!`cd backend && ruff check . && mypy app`

Backend tests:
!`cd backend && pytest -q`

Frontend types, unit tests, and production build:
!`cd frontend && npx tsc --noEmit && npm run test -- --run && npm run build`
