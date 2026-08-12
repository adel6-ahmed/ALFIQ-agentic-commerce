# ALFIQ Agentic Commerce — case study Makefile
# Every target below runs offline except `demo-llm`, which requires credentials.

PY ?= python3

.PHONY: help install test demo-offline demo-llm verify quality api mcp clean

help:
	@echo "make install       - install dependencies (editable install)"
	@echo "make test          - full test suite, no network"
	@echo "make demo-offline  - run the 3 official queries with zero credentials -> outputs/offline/"
	@echo "make demo-llm      - run the 3 official queries via the real provider -> outputs/llm/"
	@echo "make verify        - schema-validate all outputs + print requirement-to-evidence audit"
	@echo "make test-integration - opt-in live-endpoint tests (network required)"
	@echo "make api           - run the FastAPI service (Phase 3) on :8000"
	@echo "make mcp           - run the MCP server over stdio (Phase 2)"

install:
	$(PY) -m pip install -e ".[dev,api,mcp]"

test:
	$(PY) -m pytest

demo-offline:
	$(PY) -m alfiq.cli demo --provider offline

demo-llm:
	$(PY) -m alfiq.cli demo --provider llm

test-integration:
	@echo "Opt-in: these tests reach alfiqcopper.com. Skipped if unreachable."
	$(PY) -m pytest -m integration -v

verify:
	$(PY) -m alfiq.cli verify

quality:
	$(PY) -m alfiq.cli quality

api:
	$(PY) -m uvicorn alfiq.api.app:app --port 8000

mcp:
	$(PY) -m alfiq.mcp_server.server

clean:
	rm -rf runs/* logs/*.jsonl .pytest_cache **/__pycache__
