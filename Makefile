PYTHON ?= python3.12
VENV := .venv
BIN := $(VENV)/bin
PORT ?= 8000
MOCKS_PORT ?= 8001
PERSONA ?= support

.PHONY: install run run-api run-mocks token audit test lint-spec postman mcp freeze ui ui-test

$(BIN)/python:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --quiet --upgrade pip

# Create the virtual environment and install pinned dependencies.
install: $(BIN)/python
	$(BIN)/python -m pip install --quiet -r requirements.txt

# Start the mock upstream systems and the platform API together. Ctrl+C stops both.
run: install
	PORT=$(PORT) MOCKS_PORT=$(MOCKS_PORT) $(BIN)/python src/devserver.py

# Start only the platform API (expects the upstreams at the URLs in the environment).
run-api: install
	$(BIN)/python -m uvicorn --factory platform_api.main:create_app --app-dir src \
		--host 127.0.0.1 --port $(PORT) --no-access-log

# Start only the mock upstream systems.
run-mocks: install
	$(BIN)/python -m uvicorn mocks.main:app --app-dir src --host 127.0.0.1 --port $(MOCKS_PORT)

# Print a local access token. PERSONA is support, finance, readonly or integration.
# Add AGENT=<name> for a token delegated to an AI agent.
#   TOKEN=$$(make -s token PERSONA=finance)
token:
	@PYTHONPATH=src $(BIN)/python -m devtools.tokens $(PERSONA) $(if $(AGENT),--agent $(AGENT))

# Show the most recent audit-log rows.
audit:
	@PYTHONPATH=src $(BIN)/python -m devtools.audit

# Run the Support Copilot MCP server over stdio. Needs SUPPORT_COPILOT_USER_TOKEN
# (minted below if unset) and a running API (`make run`).
mcp: install
	@TOKEN=$${SUPPORT_COPILOT_USER_TOKEN:-$$(PYTHONPATH=src $(BIN)/python -m devtools.tokens support --agent support-copilot)}; \
	SUPPORT_COPILOT_USER_TOKEN=$$TOKEN PYTHONPATH=src:mcp $(BIN)/python -m support_copilot_mcp

# In-process LLM demo (needs OPENAI_API_KEY). Writes mcp/demo/transcript.md.
demo: install
	PYTHONPATH=src:mcp $(BIN)/python mcp/demo/run_demo.py --in-process

test: install
	$(BIN)/python -m pytest

# Check that openapi.yaml is a valid OpenAPI document.
lint-spec: install
	$(BIN)/python -m openapi_spec_validator openapi.yaml

# Run the Postman collection against a live stack (`make run` in another terminal).
postman: install
	@TOKEN=$$(PYTHONPATH=src $(BIN)/python -m devtools.tokens support); \
	FINANCE=$$(PYTHONPATH=src $(BIN)/python -m devtools.tokens finance); \
	READONLY=$$(PYTHONPATH=src $(BIN)/python -m devtools.tokens readonly); \
	npm_config_cache=/tmp/cust-npm-cache npx --yes newman run \
		postman/cust-entitlement-support.postman_collection.json \
		-e postman/local.postman_environment.json \
		--env-var "baseUrl=http://127.0.0.1:$(PORT)" \
		--env-var "token=$$TOKEN" \
		--env-var "financeToken=$$FINANCE" \
		--env-var "readonlyToken=$$READONLY"

# Rewrite the full resolved dependency list after adding a library.
freeze:
	$(BIN)/python -m pip freeze > requirements.lock.txt

frontend/node_modules: frontend/package.json frontend/package-lock.json
	npm --prefix frontend ci
	touch frontend/node_modules

# Start the browser console (needs `make run` in another terminal).
ui: frontend/node_modules
	API_TARGET=http://127.0.0.1:$(PORT) npm --prefix frontend run dev

ui-test: frontend/node_modules
	npm --prefix frontend test
