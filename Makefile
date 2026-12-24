PYTHON ?= python3
IMAGE ?= dove:local

.PHONY: lint test check build lock

lint:
	$(PYTHON) -m ruff check .

test:
	$(PYTHON) fuzz.py
	$(PYTHON) -m pytest -m "not integration"
	$(PYTHON) test_bot.py

check: lint test

build:
	docker build --tag $(IMAGE) .

# Re-resolve the hashed lock files after editing a .in file (existing pins are kept).
lock:
	for f in requirements requirements-dev; do \
		uv pip compile --universal --python-version 3.13 --generate-hashes $$f.in -o $$f.txt || exit 1; \
	done
