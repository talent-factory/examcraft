# ExamCraft AI Core — OSS Task Runner
#
# Prereqs:
#   just ≥ 1.18 (Homebrew: `brew install just`)
#   bash (Windows contributors: Git Bash or WSL — recipes are POSIX-shell)
#
# List all recipes grouped by category:  `just`

set dotenv-load
set shell := ["bash", "-uc"]
set positional-arguments

default:
    @just --list --unsorted

# ──────────────────────── Development ────────────────────────

# Start Core dev stack with Alembic migrations.
[group('Development')]
dev:
    #!/usr/bin/env bash
    set -euo pipefail

    # Pre-flight: docker daemon reachable?
    if ! docker info >/dev/null 2>&1; then
        echo "✖ Docker daemon is not running or not accessible." >&2
        echo "  Start Docker Desktop or 'sudo systemctl start docker'." >&2
        exit 1
    fi

    echo "▸ Starting ExamCraft AI Core"

    if [ ! -f .env ] && [ -f .env.example ]; then
        cp .env.example .env
        echo "▸ Created .env from .env.example — configure before production."
    fi

    docker compose down 2>/dev/null || true

    # Migrate BEFORE the API starts (EXAMCRAFT-220): on an empty database the API
    # migrates itself during startup, so a second `alembic upgrade head` next to
    # it races for `alembic_version` and kills one of the two. This way there is
    # one migrator, and the API runs its startup seeds against the final schema.
    # The retry also covers Postgres reporting healthy during its first-time init.
    docker compose build
    docker compose up -d --wait db
    for i in 1 2 3; do
        echo "▸ Running migrations (attempt $i/3)…"
        if docker compose run --rm -T --no-deps api alembic upgrade head; then
            echo "▸ Migrations completed"
            break
        fi
        if [ "$i" -eq 3 ]; then
            echo "✖ Migrations failed after 3 attempts (output above)" >&2
            exit 1
        fi
        sleep 3
    done

    docker compose up -d

    # Health gate: probe /health, a running container proves nothing. The
    # `uvicorn --reload` parent survives a failed application startup, so that case is read from the log.
    # An import error in main.py leaves no such marker: the API log shown every
    # 15 s makes it visible before the timeout.
    echo "▸ Waiting for the API…"
    api_deadline=$((SECONDS + 300))
    next_hint=$((SECONDS + 15))
    until docker compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" >/dev/null 2>&1; do
        api_logs="$(docker compose logs api 2>&1 || true)"
        if [[ "$api_logs" == *"Application startup failed"* ]] || [ "$SECONDS" -ge "$api_deadline" ]; then
            echo "✖ API is not healthy after startup." >&2
            echo "  Dumping last 60 log lines:" >&2
            docker compose logs api --tail=60 >&2 || true
            exit 1
        fi
        if [ "$SECONDS" -ge "$next_hint" ]; then
            echo "  Still waiting, latest API log lines:"
            docker compose logs api --no-log-prefix --tail=3 2>&1 | sed 's/^/    /' || true
            next_hint=$((SECONDS + 15))
        fi
        sleep 2
    done

    # First start: create the development institution (see README.md,
    # "Development Login"). Never touches a filled DB. Without the admin user:
    # its placeholder `sub` would block the real login with the same e-mail.
    institutions="$(docker compose exec -T db psql -U examcraft -d examcraft -Atc 'SELECT count(*) FROM institutions')"
    if [ "$institutions" = "0" ]; then
        echo "▸ Empty database: seeding development data…"
        if ! docker compose exec -T api python scripts/seed_dev_data.py --without-admin; then
            echo "✖ Seeding failed (output above). The stack is running." >&2
            echo "  Fix the cause, then run 'just dev' again." >&2
            exit 1
        fi
    fi

    echo ""
    echo "✓ ExamCraft AI Core is running:"
    echo "  Frontend: http://localhost:3000"
    echo "  Backend:  http://localhost:8000"
    echo "  API Docs: http://localhost:8000/docs"

[group('Development')]
stop:
    docker compose down

# Asks for confirmation; `--yes` or EXAMCRAFT_STOP_VOLUMES_YES=1 skip the prompt.
# Non-interactive runs without them abort (CI=true deliberately does not count,
# agent and tool shells often set it).
# Stop the stack AND remove its volumes (deletes all dev data!).
[group('Development')]
stop-volumes *args:
    #!/usr/bin/env bash
    set -euo pipefail
    assume_yes=0
    for arg in "$@"; do
        case "$arg" in
            --yes|-y) assume_yes=1 ;;
            *) echo "✖ Unknown argument: $arg (only --yes is supported)" >&2; exit 2 ;;
        esac
    done
    if [ "${EXAMCRAFT_STOP_VOLUMES_YES:-}" = "1" ]; then
        assume_yes=1
    fi
    echo "⚠  just stop-volumes deletes ALL local dev data (Postgres, Redis, RabbitMQ, storage volumes)." >&2
    echo "   Back up the database first if you need it, e.g.:" >&2
    echo "   docker compose exec -T db pg_dump -U examcraft -Fc examcraft > examcraft.dump" >&2
    if [ "$assume_yes" -eq 1 ]; then
        echo "   Confirmation skipped (--yes / EXAMCRAFT_STOP_VOLUMES_YES=1)." >&2
    elif [ ! -t 0 ]; then
        echo "✖ Not an interactive terminal: refusing to delete volumes without confirmation." >&2
        echo "  Pass --yes (just stop-volumes --yes) or set EXAMCRAFT_STOP_VOLUMES_YES=1." >&2
        exit 1
    else
        printf "   Type 'yes' to delete the volumes: " >&2
        answer=""
        read -r answer || true
        if [ "$answer" != "yes" ]; then
            echo "✖ Aborted, nothing was removed." >&2
            exit 1
        fi
    fi
    docker compose down -v

# Seed dev data. Requires the stack to be running (just dev first).
[group('Development')]
seed:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! docker compose exec -T api echo ok >/dev/null 2>&1; then
        echo "✖ Core stack is not running." >&2
        echo "  Start it first:  just dev" >&2
        exit 1
    fi
    docker compose exec -T api python scripts/seed_dev_data.py
    echo ""
    echo "✓ Development data seeded."
    echo "  Admin login: admin@talent-factory.ch (über tessera/Zitadel)"

# ──────────────────────── Lint & Format ────────────────────────

[group('Lint & Format')]
lint: lint-backend lint-frontend

[group('Lint & Format')]
lint-backend:
    cd backend && ruff check .
    cd backend && ruff format --check .

[group('Lint & Format')]
lint-frontend:
    cd frontend && bun run lint || echo "ESLint warnings (non-blocking)"

[group('Lint & Format')]
lint-fix: lint-fix-backend lint-fix-frontend

[group('Lint & Format')]
lint-fix-backend:
    cd backend && ruff check . --fix
    cd backend && ruff format .

[group('Lint & Format')]
lint-fix-frontend:
    cd frontend && bun run lint:fix

# ──────────────────────── Testing ────────────────────────

[group('Testing')]
test: test-backend test-frontend

# Backend tests run locally via uv (no running container required).
[group('Testing')]
test-backend:
    uv run pytest backend/tests/ -v

[group('Testing')]
test-frontend:
    cd frontend && bun test -- --watchAll=false

# Run a single pytest file via uv.
# Example: just test-file backend/tests/test_auth_service.py
[group('Testing')]
test-file path:
    uv run pytest --no-cov {{path}} -v

# Run a single pytest test function via uv.
# Example: just test-one backend/tests/test_auth_service.py::test_login
[group('Testing')]
test-one target:
    uv run pytest --no-cov {{target}} -v

# ──────────────────────── E2E (Playwright) ────────────────────────

[group('E2E')]
e2e:
    cd frontend && bun run test:e2e

[group('E2E')]
e2e-ui:
    cd frontend && bun run test:e2e:ui

[group('E2E')]
e2e-headed:
    cd frontend && bun run test:e2e:headed

[group('E2E')]
e2e-debug:
    cd frontend && bun run test:e2e:debug

# ──────────────────────── Quality ────────────────────────

# Full CI check chain. Called by the pre-push git hook.
[group('Quality')]
ci-check:
    #!/usr/bin/env bash
    set -euo pipefail

    echo "▸ Ruff lint (backend)…"
    (cd backend && ruff check .)

    echo "▸ Ruff format check (backend)…"
    (cd backend && ruff format --check .)

    # Strict ESLint: warnings still pass, but errors fail the recipe.
    # (The standalone `just lint-frontend` keeps the non-blocking behavior.)
    echo "▸ ESLint (frontend)…"
    (cd frontend && bun run lint)

    echo "▸ Backend tests…"
    uv run pytest backend/tests/ -v

    echo ""
    echo "✓ CI checks passed."

[group('Quality')]
pre-commit:
    pre-commit run --all-files

# ──────────────────────── Setup ────────────────────────

# Remove Python cache dirs/files. Permission errors are printed (not swallowed).
[group('Setup')]
clean:
    find . -type d -name "__pycache__" -exec rm -rf {} + || true
    find . -type d -name ".pytest_cache" -exec rm -rf {} + || true
    find . -type d -name ".ruff_cache" -exec rm -rf {} + || true
    find . -type f -name "*.pyc" -delete || true

[group('Setup')]
install:
    cd backend && uv pip install -r requirements.txt
    cd frontend && bun install

# Install pre-commit + pre-push hooks.
# --allow-missing-config: safe when the hook runs from a directory without a
# .pre-commit-config.yaml (e.g. a monorepo root that doesn't carry the config).
[group('Setup')]
install-hooks:
    pre-commit install --allow-missing-config
    pre-commit install --hook-type pre-push --allow-missing-config

[group('Setup')]
setup: install install-hooks
    @echo ""
    @echo "Setup complete. Next:"
    @echo "  1. cp .env.example .env   (if not done)"
    @echo "  2. Configure environment variables"
    @echo "  3. just dev"

# ──────────────────────── Documentation (MkDocs) ────────────────────────

# Live-Preview der Benutzer-Dokumentation auf http://127.0.0.1:8000
# Dependencies werden ephemer via uv resolved (kein persistenter Install).
[group('Documentation')]
docs-serve:
    cd docs-site && uv run --with-requirements requirements.txt mkdocs serve

# Statische Site nach docs-site/site/ bauen. --strict: Warnings werden Fehler
# (tote Links, missing nav entries, etc.) — geeignet als CI-Gate vor Deploy.
[group('Documentation')]
docs-build:
    cd docs-site && uv run --with-requirements requirements.txt mkdocs build --strict

# Dependencies persistent ins aktive Python-Env installieren (Alternative zu uv run).
[group('Documentation')]
docs-deps:
    cd docs-site && uv pip install -r requirements.txt

# Docs neu vektorisieren (Qdrant collection "docs_help") nach Docs-Änderungen.
# Mechanik: api-Container restart; DocsIndexerService indexiert beim Startup
# alle markdown-Files unter DOCS_SITE_PATH (siehe backend/main.py:103).
[group('Documentation')]
reindex-docs:
    #!/usr/bin/env bash
    set -euo pipefail
    if ! docker compose exec -T api echo ok >/dev/null 2>&1; then
        echo "✖ Core stack is not running. Start it first:  just dev" >&2
        exit 1
    fi
    echo "▸ Restarting api container to trigger docs re-indexing…"
    docker compose restart api
    echo "▸ Waiting for startup indexing…"
    sleep 8
    docker compose logs api --tail=30 | grep -iE "docs indexed|docs indexing" || true
    echo "✓ Done. If no 'Docs indexed' line above, check full logs:  docker compose logs api --tail=100"
