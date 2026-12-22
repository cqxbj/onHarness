#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

command="${1:-all}"
if [[ $# -gt 0 ]]; then
  shift
fi

run_test() {
  (cd tests && python -m pytest -c pytest.ini "$@")
}

run_lint() {
  python -m ruff check --config tests/ruff.toml on_core on_desktop main.py tests
}

case "$command" in
  all)
    run_test
    run_lint
    ;;
  test)
    run_test "$@"
    ;;
  lint)
    run_lint
    ;;
  *)
    echo "Usage: tests/run.sh [all|test|lint] [extra args]" >&2
    exit 2
    ;;
esac
