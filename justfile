set dotenv-load
set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command"]

# Show available commands
default:
    @just --list

# Install dependencies
[group('dev')]
install:
    uv sync

# Install pre-commit hooks
[group('dev')]
hooks:
    uv run prek install

# Update dependencies
[group('dev')]
update:
    uv lock --upgrade
    uv sync

# Run the server locally (needs MCP_* in .env)
[group('dev')]
serve:
    uv run python -m wahoo_systm_mcp_lambda

# Build the AWS Lambda package (build/lambda.zip)
[group('aws')]
build:
    uv run python scripts/build_lambda.py

# Build and deploy to AWS Lambda
[group('aws')]
deploy: build
    sam deploy

# Manage who can sign in on AWS (list, allow EMAIL..., deny EMAIL..., sign-out-all) and athletes (athletes, invite NAME, remove-athlete NAME)
[group('aws')]
users *args:
    uv run python -m wahoo_systm_mcp_lambda.admin {{args}}

# Run tests
[group('test')]
test:
    uv run pytest

# Lint code with ruff
[group('lint')]
lint:
    uv run ruff check

# Type check with ty
[group('lint')]
typecheck:
    uv run ty check src/

# Format and fix lint issues
[group('lint')]
fix:
    uv run ruff check --fix
    uv run ruff format

# Run all lint checks
[group('lint')]
check: lint typecheck

# Security audit dependencies
audit:
    uv run pip-audit
