# Default: list available recipes
default:
    @just --list

# Install the virtual environment
install:
    @echo "🚀 Creating virtual environment using uv"
    uv sync

# Format code with ruff
format:
    @echo "🚀 Formatting code: Running ruff"
    uv run ruff check --fix
    uv run ruff format

# Run code quality tools (lock check, ruff, ty)
check:
    @echo "🚀 Checking lock file consistency with 'pyproject.toml'"
    uv lock --locked
    @echo "🚀 Linting code: Running ruff"
    uv run ruff check
    uv run ruff format --check
    @echo "🚀 Static type checking: Running ty"
    uv run ty check src

# Test the code with pytest
test:
    @echo "🚀 Testing code: Running pytest"
    uv run python -m pytest --doctest-modules

# Run all CI checks locally (check + test)
ci: check test
    @echo "✅ All CI checks passed!"

# Run the tests job locally with act
act:
    @echo "🚀 Running tests job locally with act"
    act -j tests-and-type-check --container-architecture linux/amd64 -P ubuntu-latest=catthehacker/ubuntu:act-latest

# Build wheel file
build: clean-build
    @echo "🚀 Creating wheel file"
    uvx --from build pyproject-build --installer uv

# Clean build artifacts
clean-build:
    @echo "🚀 Removing build artifacts"
    uv run python -c "import shutil; import os; shutil.rmtree('dist') if os.path.exists('dist') else None"

# Publish a release to PyPI
publish:
    @echo "🚀 Publishing."
    uvx twine upload --repository-url https://upload.pypi.org/legacy/ dist/* --verbose

# Build and publish
build-and-publish: build publish
