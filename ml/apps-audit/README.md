# ML 1 apps-audit

[ML 1 · Nehal](../../docs/ml1/README.md) · [ML work areas](../README.md)

This folder is one Python project: the synthetic [canaries](canaries/README.md), the [deployment checks](deployments/open-webui/README.md#checks), the offline [Open WebUI scanner v0](scanners/README.md), the offline [baseline preservation utilities](preservation/README.md), the offline [matched-pair preparation helpers](preparation/README.md), and the offline [pilot framework (F3–F7)](pilot/README.md). The local [OpenAI-compatible embedding endpoint (`P08b`, draft)](embeddings/README.md) keeps its own dedicated `pyproject.toml` so this root project stays zero-dependency. It has its own environment in `.venv` inside this folder. The team agreed on one environment per ML project folder, with no shared root environment. Git ignores `.venv`.

## Python environment

The project needs Python 3.11 or newer. Development uses 3.11, pinned in `.python-version`, and CI also tests 3.13. There are no dependencies yet, because the code uses only the standard library. `pyproject.toml` declares the project, and `uv.lock` pins its dependencies (none so far). The project is not an installable package: its code runs as scripts from the repository root.

**Create the environment** with [uv](https://docs.astral.sh/uv/) (0.8.13 was used), from the repository root:

```sh
uv sync --locked --no-python-downloads --project ml/apps-audit
```

This reads `.python-version` and uses an installed Python 3.11; `--no-python-downloads` makes it stop rather than download one. It creates `ml/apps-audit/.venv` and installs exactly what `uv.lock` lists. `--locked` stops with an error if `uv.lock` no longer matches `pyproject.toml`. Do not add `--no-config`, because it also makes uv ignore `.python-version` and pick any Python 3.11 or newer.

Expected output: `Using CPython 3.11.x interpreter at: …`, `Creating virtual environment at: ml/apps-audit/.venv`, `Resolved 1 package`.

Without uv, and only while there are no dependencies, `python3.11 -m venv ml/apps-audit/.venv` gives an equivalent environment.

**Activate it** (macOS or Linux, bash or zsh):

```sh
source ml/apps-audit/.venv/bin/activate
python --version          # Python 3.11.x
deactivate
```

Without activating, use `ml/apps-audit/.venv/bin/python …` or `uv run --locked --project ml/apps-audit -- python …`.

**Run the checks** from the repository root, with the environment active:

```sh
python -m unittest discover -s ml/apps-audit/canaries -v
python -m unittest discover -s ml/apps-audit/deployments -v
python -m unittest discover -s ml/apps-audit/scanners -v
python -m unittest discover -s ml/apps-audit/preservation -v
python -m unittest discover -s ml/apps-audit/preparation -v
python -m unittest discover -s ml/apps-audit/pilot -v
python ml/apps-audit/canaries/registry.py verify shared/ml1/canaries/<name>.json
```

**Add a dependency** only together with the first code that needs it, at an exact version, after checking its licence:

```sh
uv add --project ml/apps-audit "<package>==<version>"
```

This updates `pyproject.toml` and `uv.lock` and installs the package into `.venv`. Commit both files with the code. Do not `pip install` into `.venv`, because the lock would not record it. Then [CI](../../scripts/ml1/README.md#automated-checks-ci) also needs an install step: today it runs the same commands with plain Python 3.11 and 3.13 and does not use this environment.

**Rebuild** after a Python upgrade or if the environment breaks: delete `ml/apps-audit/.venv` and run the create command again. Everything in it comes from `uv.lock`.

Observed on 2026-12-24 (macOS arm64, uv 0.8.13, Homebrew CPython 3.11.15): the environment is 76 KB, with no packages and no pip. The canary tests (59) and the `scripts/ml1` tests (144) pass inside it, and the layout check passes.
