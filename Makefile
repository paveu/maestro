# maestro — local dev helpers. Two ways to run the API:
#   * bare-metal (uv)  -> `make dev`     : fast, uses your shell's ~/.kube directly
#   * Docker (compose) -> `make start`   : host networking so it reaches kind/k3d
# API -> http://localhost:18800 (docker) or :8000 (uv dev default).

COMPOSE := docker compose -f docker-compose.local.yml

.PHONY: help dev start stop restart logs ps build sync test lint

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

# --- Bare-metal (uv) ----------------------------------------------------------

sync: ## Install/refresh the environment from pyproject.toml
	uv sync

dev: ## Run the API on the host with reload (http://localhost:8000, /docs)
	uv run uvicorn app.main:app --reload

test: ## Run the pytest suite (live round-trip skips without a cluster)
	uv run pytest

lint: ## Lint with ruff
	uv run ruff check .

# --- Docker (compose) ---------------------------------------------------------

start: ## Build and start the API in Docker (http://localhost:18800)
	$(COMPOSE) up --build -d
	@echo ""
	@echo "  maestro is up:"
	@echo "    API      -> http://localhost:18800"
	@echo "    API docs -> http://localhost:18800/docs"
	@echo "    Health   -> http://localhost:18800/healthz"
	@echo ""

stop: ## Stop and remove the container
	$(COMPOSE) down

restart: stop start ## Restart the container

build: ## Build the image without starting
	$(COMPOSE) build

logs: ## Follow container logs
	$(COMPOSE) logs -f

ps: ## Show container status
	$(COMPOSE) ps
