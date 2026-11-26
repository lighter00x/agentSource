.PHONY: up down migrate lint test test-int serve agents

UV ?= uv

up:
	docker compose up -d --wait

down:
	docker compose down

# 数据库迁移（DATABASE_URL；未配置时为本地 SQLite ./data/drugpaper.db）
migrate:
	$(UV) run drugpaper db upgrade

lint:
	$(UV) run ruff check drugpaper tests skills
	$(UV) run ruff format --check drugpaper tests skills
	$(UV) run mypy

# 单元测试：不访问任何外部服务
test:
	$(UV) run pytest tests -q

# PostgreSQL 集成测试：需要 TEST_DATABASE_URL
test-int:
	$(UV) run pytest tests -q -m integration

serve:
	$(UV) run drugpaper serve

agents:
	$(UV) run drugpaper agents
