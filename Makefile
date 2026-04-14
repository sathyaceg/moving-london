API_DIR=apps/api
WEB_DIR=apps/web
VENV=$(API_DIR)/.venv

.PHONY: api-venv api-install api-dev api-test web-install web-dev web-build

api-venv:
	python3 -m venv $(VENV)

api-install: api-venv
	$(VENV)/bin/pip install -r $(API_DIR)/requirements.txt

api-dev:
	cd $(API_DIR) && .venv/bin/uvicorn app.main:app --reload

api-test:
	cd $(API_DIR) && .venv/bin/pytest

web-install:
	cd $(WEB_DIR) && npm install

web-dev:
	cd $(WEB_DIR) && npm run dev

web-build:
	cd $(WEB_DIR) && npm run build

