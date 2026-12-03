# Scopecraft developer commands. `make check` must pass before a milestone is done.

PYTHON ?= python3
VENV := .venv
BIN := $(VENV)/bin

.PHONY: install lock audit check lint fmt typecheck test eval-retrieval eval-answers clean

$(BIN)/python:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip

# Installs the exact versions in constraints.txt (M9).
install: $(BIN)/python
	$(BIN)/pip install -c constraints.txt -e '.[dev]'

# Re-resolves every dependency to the newest version pyproject.toml allows and writes
# constraints.txt. Run `make install`, `make check` and `make audit` afterwards.
lock:
	$(PYTHON) scripts/lock_constraints.py

# Checks every pin in constraints.txt against PyPI's and OSV's vulnerability data
# (M9). Needs pipx and the network; sends only package names and versions.
PIP_AUDIT := pipx run --spec pip-audit==2.10.1 pip-audit --strict --no-deps --disable-pip
audit:
	$(PIP_AUDIT) -r constraints.txt
	$(PIP_AUDIT) -s osv -r constraints.txt

lint:
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

fmt:
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

typecheck:
	$(BIN)/mypy

test:
	$(BIN)/pytest -m "not network and not realvault"

# M3 retrieval test on the real docs vault: needs SCOPECRAFT_CONFIG pointing at a
# config whose vault is synced and indexed (see tests/fixtures/retrieval/questions.yaml).
eval-retrieval:
	$(BIN)/python scripts/eval_retrieval.py

# M4 answer-quality check: the local model answers tests/fixtures/answers/questions.yaml
# once per way of delivering search results. Needs LM Studio serving local.model and the
# search index; results go to spikes/output/m4/answers/<label>/.
eval-answers:
	$(BIN)/python scripts/eval_answers.py

check: lint typecheck test

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache dist build
