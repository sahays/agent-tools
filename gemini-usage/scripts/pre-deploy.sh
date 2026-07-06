#!/bin/bash
set -e

# Find project root (this script lives in <root>/scripts).
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$SCRIPT_DIR/.."
cd "$PROJECT_ROOT"

echo "🔍 Running Pre-Deployment Checks (gemini-usage)..."

# --- Environment -------------------------------------------------------------
# Persist the venv at .venv (gitignored) so lint AND tests run against the full
# dependency set, and repeat runs are fast.
if [ ! -d ".venv" ]; then
    echo "📦 Creating virtual environment at .venv..."
    python3 -m venv .venv || {
        echo "❌ Failed to create virtual environment. Ensure python3-venv is installed."
        exit 1
    }
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo "📦 Installing dependencies (package + ruff, pytest)..."
pip install -q --upgrade pip
pip install -q -e ".[dev]"

# --- Lint --------------------------------------------------------------------
echo "   Running Ruff linting..."
if ruff check .; then
    echo "   ✅ Ruff lint passed."
else
    echo "   ❌ Ruff lint failed. Please fix issues."
    exit 1
fi

echo "   Running Ruff format..."
ruff format .
echo "   ✅ Ruff format applied."

# --- Tests -------------------------------------------------------------------
echo "   Running tests (pytest)..."
if python3 -m pytest -q; then
    echo "   ✅ Tests passed."
else
    echo "   ❌ Tests failed. Please fix before executing/deploying."
    exit 1
fi

echo "✨ All pre-deployment checks passed!"
