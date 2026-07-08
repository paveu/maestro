# maestro — local dev helpers.
#   make start       -> build + start the API container (make stop to stop it)
#   make cluster-up  -> create the local kind cluster + MariaDB Operator (slow, one-time)
#   make cluster-down-> delete the local kind cluster
# API runs at http://localhost:18800 (/docs, /healthz).
# The cluster has its own lifecycle on purpose — start/stop never touch it.

# Local Kubernetes cluster settings.
# CLUSTER_NAME is the kind cluster; APP_NAMESPACE is where the app provisions
# MariaDB instances (must match MARIADB_API_NAMESPACE / the settings default).
CLUSTER_NAME  := mariadb-api
APP_NAMESPACE := mariadb-scaffold
OPERATOR_NS   := mariadb-operator

COMPOSE := docker compose -f docker-compose.local.yml

.PHONY: help start stop restart logs sync test lint cluster-up cluster-down cluster-status

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

# --- Everyday workflow --------------------------------------------------------
# start/stop run the API in a container (host networking so it reaches the local
# cluster). They never create or delete the cluster (that is slow) — manage it
# explicitly with cluster-up / cluster-down.

start: ## Build and start the API container (http://localhost:18800)
	$(COMPOSE) up --build -d
	@echo ""
	@echo "  maestro API is up:"
	@echo "    API      -> http://localhost:18800"
	@echo "    API docs -> http://localhost:18800/docs"
	@echo "    Health   -> http://localhost:18800/healthz"
	@echo ""

stop: ## Stop and remove the API container
	$(COMPOSE) down

restart: stop start ## Restart the API container

logs: ## Follow the API container logs
	$(COMPOSE) logs -f

sync: ## Install/refresh the environment from pyproject.toml
	uv sync

test: ## Run the pytest suite (live round-trip skips without a cluster)
	uv run pytest

lint: ## Lint with ruff
	uv run ruff check .

# --- Local Kubernetes cluster (kind + MariaDB Operator) -----------------------
# The cluster is expensive to build (image pulls take minutes), so it has its
# own lifecycle, separate from start/stop. Bring it up once, then run the API
# against it as many times as you like.

cluster-up: ## Create the kind cluster + install the MariaDB Operator (idempotent)
	@command -v kind >/dev/null 2>&1 || { echo "kind not installed - see https://kind.sigs.k8s.io/"; exit 1; }
	@command -v helm >/dev/null 2>&1 || { echo "helm not installed - see https://helm.sh/docs/intro/install/"; exit 1; }
	@if kind get clusters 2>/dev/null | grep -qx "$(CLUSTER_NAME)"; then \
		echo "cluster '$(CLUSTER_NAME)' already exists - skipping create"; \
	else \
		kind create cluster --name "$(CLUSTER_NAME)"; \
	fi
	@echo "Ensuring application namespace '$(APP_NAMESPACE)' exists..."
	kubectl create namespace "$(APP_NAMESPACE)" --dry-run=client -o yaml | kubectl apply -f -
	helm repo add mariadb-operator https://helm.mariadb.com/mariadb-operator --force-update
	helm repo update
	@echo "Installing/upgrading the MariaDB Operator CRDs (must precede the operator)..."
	helm upgrade --install mariadb-operator-crds mariadb-operator/mariadb-operator-crds \
		--namespace "$(OPERATOR_NS)" --create-namespace
	@echo "Installing/upgrading the MariaDB Operator..."
	helm upgrade --install mariadb-operator mariadb-operator/mariadb-operator \
		--namespace "$(OPERATOR_NS)" --create-namespace --wait
	@echo ""
	@echo "  cluster '$(CLUSTER_NAME)' is ready. Verify with: make cluster-status"
	@echo ""

cluster-down: ## Delete the local kind cluster (removes everything in it)
	@command -v kind >/dev/null 2>&1 || { echo "kind not installed - nothing to delete"; exit 0; }
	kind delete cluster --name "$(CLUSTER_NAME)"

cluster-status: ## Show operator pods + any MariaDB instances in the cluster
	kubectl get pods -n "$(OPERATOR_NS)"
	kubectl get mariadb -A
