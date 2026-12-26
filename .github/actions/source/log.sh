# 保留完整步骤日志，同时把失败末尾写入 GitHub 检查结果。
set -o pipefail
"$@" 2>&1 | tee "$RUNNER_TEMP/step.log" || {
  tail -24 "$RUNNER_TEMP/step.log" | cut -c1-300 | sed 's/^/::error::/'
  exit 1
}
