COMPOSE ?= docker compose
COMPOSE_DEV := $(COMPOSE) -f docker-compose.yml -f docker-compose.dev.yml
.DEFAULT_GOAL := help

# Local URLs (override if you change ports in docker-compose.yml)
FRONTEND_URL ?= http://localhost:80
DEV_FRONTEND_URL ?= http://localhost:3000
BACKEND_URL  ?= http://localhost:8000
PROD_URL     ?= http://localhost:80
API_DOCS     ?= $(BACKEND_URL)/docs

.PHONY: help urls up dev dev-down logs logs-dev build dev-build restart ps psql postgres migrate worker prod prod-down clean

help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

urls: ## Print local service URLs
	@echo ""
	@echo "  Dev UI:      $(FRONTEND_URL)"
	@echo "  Dev API:     $(BACKEND_URL)"
	@echo "  API docs:    $(API_DOCS)"
	@echo "  Liveness:    $(BACKEND_URL)/api/live"
	@echo "  Readiness:   $(BACKEND_URL)/api/ready"
	@echo "  Access API:  $(BACKEND_URL)/api/v1"
	@echo "  Prod (all):  $(PROD_URL)"
	@echo ""

up: ## Production-like stack: Postgres, API, worker, frontend build+start (:80)
	@test -f backend/.env || { cp backend/.env.example backend/.env && echo "Created backend/.env from .env.example (set JWT_SECRET for non-dev use)"; }
	# Retry once: Docker+systemd cgroup setup can fail transiently with
	# "Message recipient disconnected from message bus without replying".
	@$(COMPOSE) up -d || { \
		echo "Compose up failed; retrying..."; \
		sleep 2; \
		$(COMPOSE) start 2>/dev/null || { \
			echo "Removing stale fixed-name containers (if any)..."; \
			docker rm -f dhara-postgres dhara-backend dhara-worker dhara-frontend dhara-app 2>/dev/null || true; \
			$(COMPOSE) up -d; \
		}; \
	}
	@echo ""
	@echo "  UI:      $(FRONTEND_URL)"
	@echo "  Backend: $(BACKEND_URL)"
	@echo "  Docs:    $(API_DOCS)"
	@echo "  Access:  $(BACKEND_URL)/api/v1"
	@echo ""

dev: ## Dev stack: API --reload, frontend npm run dev (:3000); use instead of `make up` while coding
	@test -f backend/.env || { cp backend/.env.example backend/.env && echo "Created backend/.env from .env.example (set JWT_SECRET for non-dev use)"; }
	@$(COMPOSE_DEV) up -d --build postgres backend worker frontend || { \
		echo "Compose dev up failed; retrying..."; \
		sleep 2; \
		$(COMPOSE_DEV) up -d --build postgres backend worker frontend; \
	}
	@echo ""
	@echo "  Dev UI:      $(DEV_FRONTEND_URL)  (next dev — hot reload)"
	@echo "  Backend:     $(BACKEND_URL)  (uvicorn --reload)"
	@echo "  Docs:        $(API_DOCS)"
	@echo ""
	@echo "  When finished developing, run: make dev-down && make up"
	@echo ""

dev-down: ## Stop dev-stack containers (same DB volume as make up)
	$(COMPOSE_DEV) down

down: ## Stop containers (keeps the database volume)
	$(COMPOSE) down

logs: ## Follow logs from all running services
	$(COMPOSE) logs -f

logs-dev: ## Follow dev-stack logs (backend reload + next dev)
	$(COMPOSE_DEV) logs -f

build: ## Rebuild production frontend/backend images (make up)
	$(COMPOSE) build

dev-build: ## Rebuild dev frontend image (Dockerfile.dev)
	$(COMPOSE_DEV) build frontend

restart: ## Restart running services
	$(COMPOSE) restart

ps: ## Show container status
	$(COMPOSE) ps

psql: ## Open a psql shell on the Docker Postgres
	$(COMPOSE) exec postgres psql -U dhara -d dhara

migrate: ## Apply Alembic migrations (Postgres + backend must be up)
	$(COMPOSE) exec backend alembic upgrade head

postgres: ## Start only Postgres (run backend/frontend on the host)
	$(COMPOSE) up -d postgres
	@echo ""
	@echo "  Postgres: postgresql://dhara:dhara_local_password@localhost:5432/dhara"
	@echo "  UI:       $(FRONTEND_URL)  (run frontend on host)"
	@echo "  Backend:  $(BACKEND_URL)  (run backend on host)"
	@echo "  Worker:   cd backend && python -m app.workers.job_worker"
	@echo "            (or set DHARA_INLINE_JOBS=1 to run jobs inside the API)"
	@echo ""

worker: ## Start / follow only the extraction worker container
	$(COMPOSE) up -d worker
	$(COMPOSE) logs -f worker

prod: ## Start Postgres + combined app image on :80
	@test -f backend/.env || { cp backend/.env.example backend/.env && echo "Created backend/.env from .env.example (set JWT_SECRET for non-dev use)"; }
	$(COMPOSE) --profile prod up -d --build postgres app
	@echo ""
	@echo "  App (UI + API): $(PROD_URL)"
	@echo "  Liveness:       $(PROD_URL)/api/live"
	@echo "  Readiness:      $(PROD_URL)/api/ready"
	@echo ""

prod-down: ## Stop prod-profile services
	$(COMPOSE) --profile prod down

clean: ## Stop everything and delete the Postgres volume
	$(COMPOSE) --profile prod down -v
