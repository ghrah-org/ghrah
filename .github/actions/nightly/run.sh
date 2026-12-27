#!/usr/bin/env bash
# 托管作业和本地演练共用此入口。各步骤通过冻结回执核对批次。
set -euo pipefail
export GNUPGHOME
GNUPGHOME=$(mktemp -d)
gpg --batch --no-autostart --import .github/release/sources.asc
git verify-commit "$GITHUB_SHA"
py=$(uv python find --system --offline 3.15.2)
export PATH="$(dirname "$py"):$PATH"
export PYTHONNOUSERSITE=1 UV_PYTHON_DOWNLOADS=never
unset PYTHONPATH VIRTUAL_ENV
nightly_step() {
    if [[ "$1" != finish ]]; then export NIGHTLY_STEP="$1"; fi
    echo "::group::Nightly · $1"
    "$py" -B -m scripts.nightly "$1"
    echo '::endgroup::'
}
case "${1:-all}" in
    freeze) nightly_step freeze; exit 0 ;;
    build) ;;
    all) nightly_step freeze ;;
    *) exit 2 ;;
esac
NIGHTLY_SNAPSHOT_SHA256=$(sha256sum .build/nightly/snapshot.json | cut -d" " -f1)
export NIGHTLY_SNAPSHOT_SHA256
record_result() {
    exit_code=$?
    export RESULT=failure
    if ((exit_code == 0)); then RESULT=success; fi
    nightly_step finish
    exit "$exit_code"
}
trap record_result EXIT
export NIGHTLY_STEP=tests
"$py" -B -m unittest discover -s tests
nightly_step sources
nightly_step packages
nightly_step linux
