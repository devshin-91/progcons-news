#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
monitor_python="${PROGCONS_MONITOR_PYTHON:-python3}"
session="${PROGCONS_MONITOR_SESSION:-progcons-monitor}"
case "${1:-}" in
  --help|-h)
    echo 'Usage: bash deploy/scripts/monitor.sh [--detach]'
    echo 'Read-only four-pane monitor. Does not start DB/API/UI or run a load test.'
    exit 0 ;;
  --detach|'') ;;
  *) echo 'Use --help for usage.' >&2; exit 2 ;;
esac
command -v tmux >/dev/null || { echo 'Install tmux: sudo apt-get install tmux' >&2; exit 2; }
command -v "$monitor_python" >/dev/null || { echo 'python3 is required.' >&2; exit 2; }
[[ "$session" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo 'Invalid tmux session name.' >&2; exit 2; }
cd "$project_dir"

if ! tmux has-session -t "=$session" 2>/dev/null; then
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  output_dir="$project_dir/logs/performance/$stamp"
  mkdir -p "$output_dir"
  printf -v host_cmd '%q %q --view host --output %q' "$monitor_python" "$project_dir/scripts/monitor_resources.py" "$output_dir/host.jsonl"
  printf -v infra_cmd '%q %q --view containers --output %q' "$monitor_python" "$project_dir/scripts/monitor_resources.py" "$output_dir/infrastructure.jsonl"
  printf -v logs_cmd '%q %q --view logs' "$monitor_python" "$project_dir/scripts/monitor_resources.py"
  printf -v guide_cmd '%q %q --view guide; exec bash' "$monitor_python" "$project_dir/scripts/monitor_resources.py"
  first="$(tmux new-session -d -P -F '#{pane_id}' -s "$session" -n resources -c "$project_dir" -x 180 -y 50 "$host_cmd")"
  infra="$(tmux split-window -h -P -F '#{pane_id}' -t "$first" -c "$project_dir" "$infra_cmd")"
  tmux split-window -v -t "$first" -c "$project_dir" "$logs_cmd"
  tmux split-window -v -t "$infra" -c "$project_dir" "$guide_cmd"
  tmux select-layout -t "$session:resources" tiled >/dev/null
  tmux set-option -t "$session" pane-border-status top
  tmux set-option -t "$session" remain-on-exit on
  echo "Snapshots: $output_dir"
fi
if [[ "${1:-}" == --detach ]]; then
  echo "Attach: tmux attach-session -t $session"
elif [[ -n "${TMUX:-}" ]]; then
  tmux switch-client -t "$session"
else
  tmux attach-session -t "$session"
fi
