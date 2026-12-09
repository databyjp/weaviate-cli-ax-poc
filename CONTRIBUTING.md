# Contributing to Weaviate CLI

Thank you for looking into contributing to Weaviate CLI! We really appreciate that you are willing to spend some time and effort to make Weaviate better for everyone!

We have a detailed [contributor guide](https://weaviate.io/developers/contributor-guide/current/) as a part of our documentation. If you are new, we recommend reading through the [getting started guide for contributors](https://weaviate.io/developers/contributor-guide/current/getting-started/index.html) after reading this overview.

## Finding a Good First Issue
We use the `good-first-issue` labels on issues that we think are great to get started. These issues are typically isolated to a specific area of the CLI.

## Prerequisites
To contribute to Weaviate CLI you should have:
- Basic Python skills
- Experience using Weaviate CLI to understand the effects of changes
- Knowledge of writing tests (see our test files for examples)

## Development Setup
*Note: The Weaviate team uses Linux and Mac (darwin/arm64) machines exclusively. Development on Windows may lead to unexpected issues.*

1. Fork the repository
2. Clone your fork
3. Create a virtual environment with Python 3.11 or later:
    ```bash
    python -m venv .venv
    source .venv/bin/activate
    ```
4. Install development dependencies using Makefile:
    ```bash
    make install-dev
    ```

### Code Style
`make install-dev` installs pre-commit hooks that run Ruff's safe lint fixes and formatter on staged Python files. If a hook changes a file, review and stage the change before retrying the commit.

With the virtual environment active, run:

- `make format` to format the CLI and tests with Ruff.
- `make lint` to check Ruff rules, formatting, and the Import Linter contracts in `pyproject.toml` without changing source files.
- `make typecheck` to check the CLI and tests with BasedPyright in recommended mode, using the project baseline. This checks integration test code without running it. To check one file, run `basedpyright --pythonpath "$(command -v python)" test/integration/test_auth_integration.py`.
- `make test` to run the unit suite without a cluster.
- Optionally, run `make deadcode` for Vulture's advisory report on potentially unused code. Make exits nonzero if Vulture reports candidates or encounters a scan error.
- Optionally, run `make depcheck` to check imports in `weaviate_cli` against the runtime dependency metadata that `make install-dev` generates. After changing `install_requires` in `setup.cfg`, run `python -m pip install -e .` to refresh the metadata before rerunning the check. You do not need to reinstall for import-only edits. Make exits nonzero if deptry reports a dependency issue or encounters an error.

CI runs `make lint` and `make typecheck` before `make test` on pull requests and pushes to `main`. Unit tests cover Python 3.11–3.13. Integration and RBAC jobs use Python 3.11 and the CLI's pinned SDK against the pinned Weaviate `1.41.x` server in [`server_versions.json`](weaviate_cli/server_versions.json). See [the architecture and command conventions](AGENTS.md#architecture) before adding a command or manager.

## Tagging Your Commit
Please tag your commit(s) with the appropriate GH issue that your change refers to, e.g. `gh-9001 reduce memory allocations of ACME widget`. Please also include something in your PR description to indicate which issue it will close, e.g. `fixes #9001` or `closes #9001`.

## Pull Request
If you open an external pull request our CI pipeline will get started. This external run will not have access to secrets. This prevents people from submitting a malicious PR to steal secrets. As a result, the CI run will be slightly different from an internal one. For example, it will not automatically push a Docker image. If your PR is merged, a container with your changes will be built from the trunk.

## Agreements

### Code of Conduct
Please note that this project is released with a Contributor Code of Conduct. By participating in this project you agree to abide by its terms.
[![Contributor Covenant](https://img.shields.io/badge/Contributor%20Covenant-v2.0%20adopted-ff69b4.svg)](CODE_OF_CONDUCT.md)

### Contributor License Agreement
Contributions to Weaviate must be accompanied by a Contributor License Agreement. You (or your employer) retain the copyright to your contribution; this simply gives us permission to use and redistribute your contributions as part of Weaviate. Go to [this page](https://www.semi.technology/playbooks/misc/contributor-license-agreement.html) to read the current agreement.

The process works as follows:
- You contribute by opening a [pull request](#pull-request).
- If you have not contributed before, our bot will ask you to agree with the CLA.

## If in Doubt, Ask
The Weaviate team consists of some of the nicest people on this planet. If something is unclear or you'd like a second opinion, please don't hesitate to ask. We are glad that you want to help us, so naturally, we will also do our best to help you on this journey.

## Thanks for Contributing!
We really appreciate your effort in making Weaviate better for everyone!
