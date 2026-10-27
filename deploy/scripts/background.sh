#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
log_dir="${project_dir}/logs"
action="${1:-}"
job="${2:-}"
shift "$(( $# < 2 ? $# : 2 ))"

usage() {
  echo '사용법: background {start|status|logs|stop|restart} {pipeline|prepare-feed|schedule|manager|research|api|ui|all} [옵션]' >&2
  echo 'restart는 api/ui 전용이며 현재 실행 옵션을 유지합니다. stop은 --pid PID를 사용할 수 있습니다.' >&2
  exit 2
}

# Both CLI and direct shell entry points use the same owner-aware backend.
# Local/Windows-style jobs continue through the original implementation below.
if [[ "${PROGCONS_BACKGROUND_LEGACY_ONLY:-}" != 1 && -f "${project_dir}/src/progcons/background_bridge.py" ]]; then
  set +e
  "${PROGCONS_PYTHON:-python}" -m progcons.background_bridge "$action" "$job" "$@"
  bridge_code=$?
  set -e
  [[ "$bridge_code" == 64 ]] || exit "$bridge_code"
fi

case "$action" in start|status|logs|stop|restart) ;; *) usage ;; esac
if [[ "$job" == analyze-research ]]; then job=research; fi
case "$job" in pipeline|prepare-feed|schedule|manager|research|api|ui) ;; all) [[ "$action" == status ]] || usage ;; *) usage ;; esac
if [[ "$action" == restart && "$job" != api && "$job" != ui ]]; then
  echo '[restart] API와 UI만 재시작할 수 있습니다. 긴 작업은 status/stop 후 필요할 때 start 하세요.' >&2
  exit 2
fi

cli_job() {
  case "$1" in
    research) printf 'analyze-research\n' ;;
    manager) printf 'manager-run\n' ;;
    *) printf '%s\n' "$1" ;;
  esac
}

# PID 파일 외에 /proc을 조사한다. 다른 checkout에서 실행한 동일 이름의 작업은 제외한다.
running_pids() {
  local target proc cwd pid i
  target="$(cli_job "$1")"
  local -a words
  for proc in /proc/[0-9]*; do
    [[ -r "$proc/cmdline" ]] || continue
    cwd="$(readlink -f "$proc/cwd" 2>/dev/null)" || continue
    [[ "$cwd" == "$project_dir" ]] || continue
    words=()
    mapfile -d '' -t words < "$proc/cmdline" 2>/dev/null || continue
    for ((i=0; i+1<${#words[@]}; i++)); do
      if [[ "$target" == api && "${words[i]}" == -m && "${words[i+1]}" == uvicorn && "${words[i+2]:-}" == progcons.api:app ]] ||
           [[ "$target" == ui && "${words[i]}" == -m && "${words[i+1]}" == streamlit && "${words[i+2]:-}" == run && "${words[i+3]:-}" == streamlit_app.py ]] ||
           [[ "$target" != api && "$target" != ui && "${words[i]}" == -m && "${words[i+1]}" == progcons.cli && "${words[i+2]:-}" == "$target" ]]; then
        # /proc may expose host PIDs while the shell runs in a PID namespace.
        pid="$(awk '/^NSpid:/ {print $NF}' "$proc/status" 2>/dev/null)"
        [[ "$pid" =~ ^[0-9]+$ ]] || continue
        printf '%s\n' "$pid"
        break
      fi
    done
  done
}

# /proc 항목 이름이 host PID인 환경에서도 셸에서 kill 가능한 NSpid를 찾는다.
proc_path_for_pid() {
  local proc namespace_pid cwd
  for proc in /proc/[0-9]*; do
    [[ -r "$proc/status" && -r "$proc/cmdline" ]] || continue
    cwd="$(readlink -f "$proc/cwd" 2>/dev/null)" || continue
    [[ "$cwd" == "$project_dir" ]] || continue
    namespace_pid="$(awk '/^NSpid:/ {print $NF}' "$proc/status" 2>/dev/null)"
    if [[ "$namespace_pid" == "$1" ]]; then
      printf '%s\n' "$proc"
      return 0
    fi
  done
  return 1
}

show_status() {
  local target="$1" pid_file="${log_dir}/${1}.pid" pid
  local -a pids=()
  mapfile -t pids < <(running_pids "$target")
  if ((${#pids[@]})); then
    printf '[%s] 실행 중: %s\n' "$target" "${pids[*]}"
    for pid in "${pids[@]}"; do
      ps -p "$pid" -o pid,ppid,stat,etime,args 2>/dev/null || printf '  PID %s 실행 중\n' "$pid"
    done
  else
    printf '[%s] 실행 중인 프로세스 없음\n' "$target"
  fi
  if [[ -f "$pid_file" ]]; then
    read -r pid < "$pid_file" || true
    if [[ -n "${pid:-}" && ! " ${pids[*]} " == *" $pid "* ]]; then
      printf '  이전 PID 파일: %s (현재 실행 중인 %s 아님)\n' "$pid" "$target"
    fi
  fi
}

case "$action" in
  start)
    [[ "${1:-}" == -- ]] && shift
    mkdir -p "$log_dir"
    # 동시에 두 번 start해도 같은 작업의 로그/PID가 서로 덮이지 않게 한다.
    exec 9>"${log_dir}/${job}.lock"
    flock -n 9 || { echo "[$job] 다른 시작 요청이 진행 중입니다." >&2; exit 1; }
    mapfile -t pids < <(running_pids "$job")
    if ((${#pids[@]})); then
      echo "[$job] 이미 실행 중입니다: ${pids[*]}" >&2
      exit 1
    fi
    if [[ -s "${log_dir}/${job}.log" ]]; then
      mkdir -p "${log_dir}/archive"
      archive="${log_dir}/archive/${job}-$(date -u +%Y%m%dT%H%M%S)-$$.log"
      mv "${log_dir}/${job}.log" "$archive"
      printf '[%s] 이전 로그 보관: %s\n' "$job" "$archive"
    fi
    python="${PROGCONS_PYTHON:-python}"
    cd "$project_dir"
    case "$job" in
      api)
        # 단일 프로세스로 실행한다. --reload/--workers는 별도 자식 프로세스를 만들므로 제외한다.
        for arg in "$@"; do
          case "$arg" in --reload|--reload=*|--workers|--workers=*) echo '[api] --reload/--workers는 백그라운드 명령에서 지원하지 않습니다.' >&2; exit 2 ;; esac
        done
        args=()
        has_host=false has_port=false
        for arg in "$@"; do
          case "$arg" in --host|--host=*) has_host=true ;; --port|--port=*) has_port=true ;; esac
        done
        [[ "$has_host" == true ]] || args+=(--host 127.0.0.1)
        [[ "$has_port" == true ]] || args+=(--port 8000)
        nohup "$python" -u -m uvicorn progcons.api:app "${args[@]}" "$@" > "${log_dir}/${job}.log" 2>&1 < /dev/null 9>&- &
        ;;
      ui)
        args=()
        has_address=false has_port=false
        for arg in "$@"; do
          case "$arg" in --server.address|--server.address=*) has_address=true ;; --server.port|--server.port=*) has_port=true ;; esac
        done
        [[ "$has_address" == true ]] || args+=(--server.address=127.0.0.1)
        [[ "$has_port" == true ]] || args+=(--server.port=8501)
        nohup "$python" -u -m streamlit run streamlit_app.py "${args[@]}" "$@" > "${log_dir}/${job}.log" 2>&1 < /dev/null 9>&- &
        ;;
      manager|schedule)
        # Keep the Manager and its spawned agents in their own process group.
        nohup setsid "$python" -u -m progcons.cli "$(cli_job "$job")" "$@" > "${log_dir}/${job}.log" 2>&1 < /dev/null 9>&- &
        ;;
      *)
        nohup "$python" -u -m progcons.cli "$(cli_job "$job")" "$@" > "${log_dir}/${job}.log" 2>&1 < /dev/null 9>&- &
        ;;
    esac
    pid=$!
    printf '%s\n' "$pid" > "${log_dir}/${job}.pid"
    printf '[%s] 시작 PID=%s 로그=%s\n' "$job" "$pid" "${log_dir}/${job}.log"
    ;;
  status)
    (($# == 0)) || usage
    if [[ "$job" == all ]]; then
      for target in pipeline prepare-feed schedule manager research api ui; do show_status "$target"; done
    else
      show_status "$job"
    fi
    ;;
  logs)
    (($# == 0)) || usage
    [[ -f "${log_dir}/${job}.log" ]] || { echo "[$job] 로그 파일이 없습니다." >&2; exit 1; }
    tail -n 100 -F "${log_dir}/${job}.log"
    ;;
  stop)
    requested_pid=""
    if (($#)); then
      [[ "$#" == 2 && "$1" == --pid && "$2" =~ ^[0-9]+$ ]] || usage
      requested_pid="$2"
    fi
    mapfile -t pids < <(running_pids "$job")
    if ((${#pids[@]} == 0)); then
      echo "[$job] 실행 중인 프로세스가 없습니다."
      exit 0
    fi
    if [[ -z "$requested_pid" && ${#pids[@]} -ne 1 ]]; then
      echo "[$job] 여러 프로세스가 실행 중입니다: ${pids[*]}. --pid PID를 지정하세요." >&2
      exit 1
    fi
    pid="${requested_pid:-${pids[0]}}"
    [[ " ${pids[*]} " == *" $pid "* ]] || { echo "[$job] PID $pid는 현재 프로젝트의 해당 작업이 아닙니다." >&2; exit 1; }
    # /proc can be mounted from the host namespace; use the innermost NSsid.
    session_id=""
    if proc_path="$(proc_path_for_pid "$pid")"; then
      session_id="$(awk '/^NSsid:/ {print $NF}' "${proc_path}/status" 2>/dev/null)" || session_id=""
    fi
    if [[ -z "$session_id" ]]; then
      session_id="$(ps -p "$pid" -o sid= 2>/dev/null | tr -d '[:space:]')" || session_id=""
    fi
    if [[ ("$job" == manager || "$job" == schedule) && "$session_id" == "$pid" ]]; then
      kill -TERM -- "-$pid"
      printf '[%s] PID %s와 분야별 자식 프로세스 그룹에 TERM 전송\n' "$job" "$pid"
    else
      kill -TERM "$pid"
      printf '[%s] PID %s에 TERM 전송\n' "$job" "$pid"
    fi
    if [[ "$job" == manager || "$job" == schedule ]]; then
      for ((i=0; i<100; i++)); do
        mapfile -t current_pids < <(running_pids "$job")
        [[ ! " ${current_pids[*]} " == *" $pid "* ]] && break
        sleep 0.1
      done
      if [[ " ${current_pids[*]} " == *" $pid "* ]]; then
        echo "[$job] 아직 종료되지 않아 DB 상태 정리를 하지 않았습니다." >&2
        exit 1
      fi
      cd "$project_dir"
      "${PROGCONS_PYTHON:-python}" -m progcons.cli manager-mark-stopped --pid "$pid" --job "$job" || {
        echo "[$job] 프로세스 종료 후 DB 상태 정리 실패. manager-status에서 확인하세요." >&2
      }
    fi
    ;;
  restart)
    (($# == 0)) || usage
    mapfile -t pids < <(running_pids "$job")
    if ((${#pids[@]} != 1)); then
      printf '[%s] 재시작은 실행 중인 프로세스가 정확히 하나일 때만 가능합니다 (현재 %s개).\n' "$job" "${#pids[@]}" >&2
      exit 1
    fi
    pid="${pids[0]}"
    proc_path="$(proc_path_for_pid "$pid")" || {
      echo "[$job] 기존 프로세스 정보를 읽을 수 없어 재시작하지 않았습니다." >&2
      exit 1
    }
    words=()
    mapfile -d '' -t words < "${proc_path}/cmdline"
    restart_args=()
    found=false
    for ((i=0; i<${#words[@]}; i++)); do
      if [[ "$job" == api && "${words[i]}" == progcons.api:app ]] ||
         [[ "$job" == ui && "${words[i]}" == streamlit_app.py ]]; then
        restart_args=("${words[@]:i+1}")
        found=true
        break
      fi
    done
    if [[ "$found" != true ]]; then
      echo "[$job] 기존 실행 옵션을 읽을 수 없어 재시작하지 않았습니다." >&2
      exit 1
    fi
    bash "${BASH_SOURCE[0]}" stop "$job" --pid "$pid"
    # TERM은 비동기 신호이므로 이전 프로세스가 종료될 때까지 기다린 뒤 다시 시작한다.
    for ((i=0; i<100; i++)); do
      mapfile -t pids < <(running_pids "$job")
      ((${#pids[@]} == 0)) && break
      sleep 0.1
    done
    if ((${#pids[@]})); then
      echo "[$job] 이전 프로세스가 10초 안에 종료되지 않아 새 프로세스를 시작하지 않았습니다." >&2
      exit 1
    fi
    bash "${BASH_SOURCE[0]}" start "$job" "${restart_args[@]}"
    ;;
esac
