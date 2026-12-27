#!/usr/bin/env bash
# 显式传入本地仓库集合、wheel 缓存和全新的模拟运行目录。
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "用法：bash scripts/simulate-nightly.sh 仓库集合目录 wheel目录 新输出目录" >&2
    exit 2
fi
export NIGHTLY_REPOS NIGHTLY_WHEELS GITHUB_SHA GITHUB_RUN_ID GITHUB_STEP_SUMMARY
NIGHTLY_REPOS=$(realpath -e "$1")
NIGHTLY_WHEELS=$(realpath -e "$2")
mkdir -- "$3"
out=$(realpath "$3")
cd "$(dirname "$0")/.."
state=${NIGHTLY_STATE:-"$PWD/.build/nightly-history"}
mkdir -p "$state"
state=$(realpath "$state")
exec 9>"$state/lock"
flock 9
unset NIGHTLY_PREVIOUS
if [[ -f "$state/latest.json" ]]; then export NIGHTLY_PREVIOUS="$state/latest.json"; fi
GITHUB_SHA=$(git rev-parse HEAD)
GITHUB_RUN_ID="local-$(date -u +%Y%m%dT%H%M%SZ)-$$"
GITHUB_STEP_SUMMARY="$out/summary.md"
export GITHUB_RUN_ATTEMPT=1 GITHUB_EVENT_NAME=local UV_OFFLINE=1 CARGO_NET_OFFLINE=true
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}" GIT_ALLOW_PROTOCOL=file
git clone -q --no-local --depth=1 --revision="$GITHUB_SHA" . "$out/checkout"
cd "$out/checkout"
echo "本地演练 $GITHUB_RUN_ID · $GITHUB_SHA"
bash .github/actions/nightly/run.sh 2>&1 | tee "$out/run.log"
cp .build/nightly/nightly.json "$state/$GITHUB_RUN_ID.json"
cp "$state/$GITHUB_RUN_ID.json" "$state/latest.tmp"
mv "$state/latest.tmp" "$state/latest.json"
