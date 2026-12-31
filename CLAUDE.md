# ExamCraft AI (Core)

Open-Source-Plattform (MIT) zur KI-gestützten Erzeugung von Prüfungsfragen für
OpenBook-Prüfungen. Dieses Verzeichnis ist die Community Edition. Installation,
Architektur und Beitragen stehen in `README.md` und `CONTRIBUTING.md`.

## Stack

- **Backend**: FastAPI, SQLAlchemy, Alembic (Python 3.13), Tests mit pytest
- **Frontend**: React 18, TypeScript, Tailwind CSS v3, MUI (CRA mit CRACO)
- **KI**: Claude API über PydanticAI
- **Infrastruktur**: Docker Compose, PostgreSQL, Redis
- **Paketmanager**: uv (Python), Bun (JavaScript/TypeScript)

## Befehle

Alle Befehle laufen im Verzeichnis dieser Datei; `just` ohne Argument listet
alle Rezepte.

```bash
just dev               # Stack starten (Migrationen laufen mit)
just stop              # Stack stoppen
just test              # Backend- und Frontend-Tests
just test-file backend/tests/test_auth_service.py  # Wegwerf-Postgres, braucht Docker
just lint              # ruff (Backend) und ESLint (Frontend)
just ci-check          # Lint plus Backend-Tests, wie die CI
```

## Aufbau

- `backend/`: `api/` (Routen), `models/`, `services/` (Geschäftslogik),
  `middleware/`, `tasks/` (Celery), `tests/`
- `frontend/src/`: `components/`, `contexts/`, `pages/`, `services/`, `types/`
- `docs-site/`: Dokumentation

## Konventionen

- Funktionen werden ausschliesslich über Rollen und Berechtigungen (RBAC)
  gesteuert, es gibt keine Feature-Flags per Umgebungsvariable.
- Python: ruff für Lint und Format, Type Hints. TypeScript: ESLint und Prettier.
- Dokumentation und UI-Texte sind deutsch (Schweizer Orthografie, kein ß),
  Code, Bezeichner und API-Schnittstellen englisch.
- Commits als Conventional Commits.
