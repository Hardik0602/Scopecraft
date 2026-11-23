# Scopecraft developer commands. `make check` must pass before a milestone is done.

PYTHON ?= python3
VENV := .venv
BIN := $(VENV)/bin

.PHONY: install check lint fmt typecheck test clean

$(BIN)/python:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip

install: $(BIN)/python
	$(BIN)/pip install -e '.[dev]'

lint:
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fmt:
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

typecheck:
	$(BIN)/mypy

test:
	$(BIN)/pytest -m "not network"

check: lint typecheck test

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache dist build
