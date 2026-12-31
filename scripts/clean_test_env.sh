#!/usr/bin/env bash
# Run a command in a clean environment (EXAMCRAFT-448).
#
#   scripts/clean_test_env.sh [NAME=value ...] command [args ...]
#
# `just` loads the .env of the repository, in a worktree without its own the one
# of the main checkout. The test recipes start pytest through this script, so
# that no address or key from there (LLM gateway, Redis, broker, Qdrant, email,
# ...) reaches the tests. Only the variables listed below are passed on; what a test
# run needs beyond them is given as NAME=value.
#
# Call it inside `uv run`, not around it: uv needs the caller's proxy, CA and
# index settings to install packages, the tests must not see them.
set -euo pipefail

# Exact names only: a pattern such as LC_* would let .env values through.
passed_on=(
    PATH HOME USER LOGNAME SHELL TMPDIR TERM LANG LC_ALL LC_CTYPE
    VIRTUAL_ENV
)

# database.py and main.py call load_dotenv(), which searches the parent
# directories for a .env as well.
clean=(PYTHON_DOTENV_DISABLED=1)

# Unset, these fall back to the dev stack (local ports, its broker host name).
# Port 1 refuses connections at once. NAME=value arguments override them.
clean+=(
    DATABASE_URL=postgresql://127.0.0.1:1/unused
    REDIS_URL=redis://127.0.0.1:1
    CELERY_BROKER_URL=amqp://127.0.0.1:1//
    QDRANT_URL=http://127.0.0.1:1
)

for name in "${passed_on[@]}"; do
    if [ -n "${!name+set}" ]; then clean+=("$name=${!name}"); fi
done

exec env -i "${clean[@]}" "$@"
