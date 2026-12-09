.PHONY: format lint typecheck deadcode test install-dev

build:
	python -m build

build-check:
	python -m twine check dist/*

install-dev:
	pip install -r requirements-dev.txt
	pre-commit install

format:
	ruff format weaviate_cli test

lint:
	ruff check weaviate_cli test
	ruff format --check weaviate_cli test

typecheck:
	basedpyright --pythonpath "$$(command -v python)"

deadcode:
	vulture weaviate_cli test --min-confidence 60 --sort-by-size

test:
	pytest test/unittests

build-all: build build-check

all: format lint test build-all
