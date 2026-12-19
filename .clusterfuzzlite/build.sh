#!/bin/bash -eu

# base-builder-python doesn't ship atheris itself -- every OSS-Fuzz Python
# project installs it explicitly in build.sh.
# Pinned to 3.0.0: 3.1.0 ships only cp312+ wheels and no sdist, while the
# OSS-Fuzz builder image runs Python 3.11, so pip cannot find it there.
pip3 install "atheris==3.0.0"

# Installs backend/app as a real importable package (pyproject.toml already
# declares `packages = [{ include = "app" }]`), so the fuzz harnesses below
# can `import app.scanner.*` without any PYTHONPATH wiring.
cd "$SRC/magewiki/backend"
pip3 install .

cd "$SRC/magewiki"
for fuzzer in .clusterfuzzlite/fuzz_*.py; do
  compile_python_fuzzer "$fuzzer"
done
