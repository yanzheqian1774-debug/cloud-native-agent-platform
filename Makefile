.DEFAULT_GOAL := help

.PHONY: help setup sync lock format format-check lint test check clean tree status console-e2e frontend-check agent-workbench-e2e skill-mcp-workbench-e2e knowledge-workbench-e2e knowledge-real-check test-targeted release-check

help:
	@echo "Cloud Native Multi-Agent Platform"
	@echo ""
	@echo "Available commands:"
	@echo "  make setup         Install dependencies and Git hooks"
	@echo "  make sync          Sync dependencies from uv.lock"
	@echo "  make lock          Update the dependency lockfile"
	@echo "  make format        Format Python code"
	@echo "  make format-check  Verify Python formatting"
	@echo "  make lint          Run Ruff lint checks"
	@echo "  make test          Run the full pytest suite"
	@echo "  make test-targeted TEST_TARGETS=...  Run explicit affected test node IDs"
	@echo "  make release-check Run full backend and frontend release checks"
	@echo "  make check         Run all local quality checks"
	@echo "  make clean         Remove local Python caches"
	@echo "  make tree          Show project structure"
	@echo "  make status        Show Git status"

setup:
	uv sync
	uv run pre-commit install

sync:
	uv sync --frozen

lock:
	uv lock

format:
	uv run ruff check . --fix
	uv run ruff format .

format-check:
	uv run ruff format --check .

lint:
	uv run ruff check .

test:
	uv run pytest

test-targeted:
	@test -n "$(strip $(TEST_TARGETS))" || { echo "TEST_TARGETS is required; use make test for the full suite." >&2; exit 2; }
	@for target in $(TEST_TARGETS); do case "$$target" in -*|*..*) echo "Explicit existing test file/node required: $$target" >&2; exit 2;; esac; file=$${target%%::*}; test -f "$$file" || { echo "Test file not found: $$file" >&2; exit 2; }; done
	uv run pytest $(TEST_TARGETS)

release-check: check frontend-check

check: lint format-check test
	@echo "All local quality checks passed."

frontend-check:
	cd console/frontend && npm run lint && npm run build

agent-workbench-e2e:
	cd console/frontend && npm run test:e2e

skill-mcp-workbench-e2e:
	cd console/frontend && npx playwright test tests/e2e/skill-mcp-workbench.spec.ts

knowledge-workbench-e2e:
	cd console/frontend && npx playwright test tests/e2e/knowledge-workbench.spec.ts

knowledge-real-check:
	uv run pytest console/backend/tests/test_knowledge_postgres.py console/backend/tests/test_knowledge_qdrant.py

clean:
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -prune -exec rm -rf {} +
	find . -type d -name ".ruff_cache" -prune -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete

tree:
	tree -a -L 3 -I ".git|.venv|__pycache__|.pytest_cache|.ruff_cache"

status:
	git status

console-e2e:
	./scripts/e2e/console-real-workflow.sh

.PHONY: resource-management-e2e
resource-management-e2e:
	cd console/frontend && npm run test:resource-management
