PYTHON ?= python3
IMAGE ?= dove:local

.PHONY: lint test check build

lint:
	$(PYTHON) -m ruff check .

test:
	$(PYTHON) fuzz.py
	$(PYTHON) -m pytest -m "not integration"
	$(PYTHON) test_bot.py

check: lint test

build:
	docker build --tag $(IMAGE) .
