#!/usr/bin/env bash
# Start floorplan-service and its Streamlit UI on this host, set up first if needed.
#
#   deploy/run_local.sh --input <dir> --output <dir> [--service-port N] [--ui-port N]
#
#   --input   FLOORPLAN_INPUT_ROOT: uploads are stored here, POST /jobs reads from here
#   --output  FLOORPLAN_RUNS_ROOT:  one subdirectory per job is written here
#
# Both directories are created if missing. The service log goes to <output>/service.log.
# Ctrl+C stops the UI and the service together.
#
# Locations below default to the workspace layout this checkout sits in (the
# directory above floorPlanVisionAI/). Override any of them through the environment:
#   FLOORPLAN_WORKSPACE      directory holding vlm/, preprocessing_annotations/, trained_adapters/
#   FLOORPLAN_PYTHON         interpreter the service runs under; it also runs the pipeline,
#                            so it must be the pipeline's environment (README "Setup")
#   FLOORPLAN_PIPELINE_ROOT  pipeline checkout; the pinned preprocessing/ submodule predates
#                            the room-combine step, so the default is the working checkout
#   FLOORPLAN_ADAPTER_ROOT   directory containing the adapter directory named in release.json
#   FLOORPLAN_SVC_DEPS       --target directory for the service packages the interpreter lacks
#   FLOORPLAN_UI_VENV        the UI's own virtualenv (ui/requirements.txt), created if missing
#
# Exit codes: 0 stopped normally, 1 startup failed, 2 bad usage.

set -euo pipefail

readonly BIND_HOST=127.0.0.1          # the service has no authentication: loopback only
readonly HEALTH_TIMEOUT_S=60
readonly RELEASE_TIMEOUT_S=300        # /release digests the adapter and the xmarva weights

readonly REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly WORKSPACE="${FLOORPLAN_WORKSPACE:-$(dirname "$REPO_DIR")}"
readonly PYTHON="${FLOORPLAN_PYTHON:-$WORKSPACE/vlm/bin/python}"
readonly PIPELINE_ROOT="${FLOORPLAN_PIPELINE_ROOT:-$WORKSPACE/preprocessing_annotations}"
readonly ADAPTER_ROOT="${FLOORPLAN_ADAPTER_ROOT:-$WORKSPACE/trained_adapters}"
readonly SVC_DEPS="${FLOORPLAN_SVC_DEPS:-$WORKSPACE/third_party/svc_deps}"
readonly UI_VENV="${FLOORPLAN_UI_VENV:-$WORKSPACE/third_party/ui_venv}"
readonly UI_REQUIREMENTS="$REPO_DIR/ui/requirements.txt"

INPUT_DIR=""
OUTPUT_DIR=""
SERVICE_PORT=8000   # the UI's default FLOORPLAN_SERVICE_URL port (ui/app.py)
UI_PORT=8501        # Streamlit's default port
SERVICE_PID=""
UI_PID=""

log()  { printf '[run_local] %s\n' "$*" >&2; }
die()  { log "ERROR: $*"; exit 1; }

usage() {
    sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

parse_args() {
    while (($#)); do
        case "$1" in
            --input)        need_value "$@"; INPUT_DIR="$2"; shift 2 ;;
            --output)       need_value "$@"; OUTPUT_DIR="$2"; shift 2 ;;
            --service-port) need_value "$@"; SERVICE_PORT="$2"; shift 2 ;;
            --ui-port)      need_value "$@"; UI_PORT="$2"; shift 2 ;;
            -h|--help)      usage ;;
            *)              log "unknown argument: $1"; usage ;;
        esac
    done
    [[ -n "$INPUT_DIR" && -n "$OUTPUT_DIR" ]] || { log "--input and --output are required"; usage; }
    valid_port "$SERVICE_PORT" || { log "--service-port: not a port: $SERVICE_PORT"; usage; }
    valid_port "$UI_PORT"      || { log "--ui-port: not a port: $UI_PORT"; usage; }
    [[ "$SERVICE_PORT" != "$UI_PORT" ]] || { log "--service-port and --ui-port must differ"; usage; }
}

need_value() { [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || { log "$1 needs a value"; usage; }; }

valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && (( $1 >= 1 && $1 <= 65535 )); }

port_in_use() { (exec 3<>"/dev/tcp/$BIND_HOST/$1") 2>/dev/null; }

# A directory the service will write into: create it, refuse anything else.
prepare_dir() {
    local label="$1" path="$2"
    [[ -e "$path" && ! -d "$path" ]] && die "$label $path exists and is not a directory"
    mkdir -p "$path" || die "cannot create $label $path"
    [[ -w "$path" ]] || die "$label $path is not writable"
    (cd "$path" && pwd)
}

check_prerequisites() {
    [[ -x "$PYTHON" ]] || die "service interpreter not found: $PYTHON (set FLOORPLAN_PYTHON)"
    [[ -f "$PIPELINE_ROOT/deploy/release.py" ]] \
        || die "no deploy/release.py under $PIPELINE_ROOT (set FLOORPLAN_PIPELINE_ROOT)"
    [[ -d "$ADAPTER_ROOT" ]] || die "adapter root not found: $ADAPTER_ROOT (set FLOORPLAN_ADAPTER_ROOT)"
    [[ -f "$UI_REQUIREMENTS" ]] || die "missing $UI_REQUIREMENTS"
    command -v curl >/dev/null || die "curl is required"
    port_in_use "$SERVICE_PORT" && die "port $SERVICE_PORT is in use (pick another with --service-port)"
    port_in_use "$UI_PORT" && die "port $UI_PORT is in use (pick another with --ui-port)"
    return 0
}

# python-multipart is the one service package the pipeline environment lacks
# (pyproject.toml: without it the app does not start). Its pin is read from
# pyproject.toml and installed beside, not into, the pipeline environment.
ensure_service_deps() {
    local pin
    pin="$(grep -o '"python-multipart==[^"]*"' "$REPO_DIR/pyproject.toml" | tr -d '"')" \
        || die "no python-multipart pin in $REPO_DIR/pyproject.toml"
    if [[ -d "$SVC_DEPS" ]] && "$PYTHON" -m pip freeze --path "$SVC_DEPS" 2>/dev/null | grep -qixF "$pin"; then
        log "service packages: $pin present in $SVC_DEPS"
    else
        log "service packages: installing $pin into $SVC_DEPS"
        mkdir -p "$SVC_DEPS"
        "$PYTHON" -m pip install --quiet --upgrade --target "$SVC_DEPS" "$pin" \
            || die "pip could not install $pin into $SVC_DEPS"
    fi
    PYTHONPATH="$REPO_DIR/src:$SVC_DEPS" "$PYTHON" -c "import floorplan_service.api.app" \
        || die "the service does not import under $PYTHON"
}

ui_requirements_met() {
    local installed line
    installed="$("$UI_VENV/bin/python" -m pip freeze 2>/dev/null)" || return 1
    while IFS= read -r line; do
        line="${line%%#*}"; line="${line//[[:space:]]/}"
        [[ -z "$line" ]] && continue
        grep -qixF "$line" <<<"$installed" || return 1
    done <"$UI_REQUIREMENTS"
}

ensure_ui_venv() {
    if [[ ! -x "$UI_VENV/bin/python" ]]; then
        command -v python3.12 >/dev/null || die "python3.12 is needed to create $UI_VENV"
        log "UI: creating virtualenv $UI_VENV"
        python3.12 -m venv "$UI_VENV" || die "could not create $UI_VENV"
    fi
    if ui_requirements_met; then
        log "UI: requirements present in $UI_VENV"
    else
        log "UI: installing $UI_REQUIREMENTS into $UI_VENV"
        "$UI_VENV/bin/python" -m pip install --quiet -r "$UI_REQUIREMENTS" \
            || die "pip could not install $UI_REQUIREMENTS"
    fi
}

# Background children of a non-interactive shell ignore Ctrl+C, so each is stopped here.
stop_process() {
    local name="$1" pid="$2"
    [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null || return 0
    log "stopping $name (pid $pid)"
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}

stop_all() {
    stop_process UI "$UI_PID"
    stop_process service "$SERVICE_PID"
}

start_service() {
    local service_log="$1"
    log "service: starting on http://$BIND_HOST:$SERVICE_PORT (log: $service_log)"
    FLOORPLAN_ADAPTER_ROOT="$ADAPTER_ROOT" \
    FLOORPLAN_INPUT_ROOT="$INPUT_DIR" \
    FLOORPLAN_RUNS_ROOT="$OUTPUT_DIR" \
    FLOORPLAN_PIPELINE_ROOT="$PIPELINE_ROOT" \
    PYTHONPATH="$REPO_DIR/src:$SVC_DEPS" \
        "$PYTHON" -m uvicorn --factory floorplan_service.api.app:build_app \
            --host "$BIND_HOST" --port "$SERVICE_PORT" >>"$service_log" 2>&1 &
    SERVICE_PID=$!
}

wait_for_health() {
    local service_log="$1" deadline=$((SECONDS + HEALTH_TIMEOUT_S))
    until curl -fsS "http://$BIND_HOST:$SERVICE_PORT/health" >/dev/null 2>&1; do
        if ! kill -0 "$SERVICE_PID" 2>/dev/null; then
            tail -n 20 "$service_log" >&2
            die "service exited during startup (full log: $service_log)"
        fi
        (( SECONDS < deadline )) || die "service not healthy after ${HEALTH_TIMEOUT_S}s (log: $service_log)"
        sleep 1
    done
    log "service: /health ok"
}

# The release's own preflight (code fingerprint, adapter digest, detectors,
# room_combine). A job against a failing release would fail at preflight, so stop here.
check_release() {
    local body status
    log "service: checking /release (digests the weights, may take ~30 s)"
    body="$(mktemp)"
    status="$(curl -sS -o "$body" -w '%{http_code}' --max-time "$RELEASE_TIMEOUT_S" \
        "http://$BIND_HOST:$SERVICE_PORT/release")" || { rm -f "$body"; die "/release did not answer"; }
    if [[ "$status" != 200 ]]; then
        cat "$body" >&2; echo >&2; rm -f "$body"
        die "/release returned HTTP $status: the release is not runnable"
    fi
    rm -f "$body"
    log "service: /release ok"
}

run_ui() {
    log "UI: http://$BIND_HOST:$UI_PORT  (from another machine, forward port $UI_PORT; Ctrl+C stops both)"
    log "note: a job runs the pipeline on the GPU; stopping the service does not stop a job already running"
    cd "$REPO_DIR"
    FLOORPLAN_SERVICE_URL="http://$BIND_HOST:$SERVICE_PORT" \
        "$UI_VENV/bin/streamlit" run ui/app.py \
            --server.address "$BIND_HOST" --server.port "$UI_PORT" --server.headless true &
    UI_PID=$!
    wait "$UI_PID" || true
}

main() {
    parse_args "$@"
    INPUT_DIR="$(prepare_dir "input directory" "$INPUT_DIR")"
    OUTPUT_DIR="$(prepare_dir "output directory" "$OUTPUT_DIR")"
    check_prerequisites
    ensure_service_deps
    ensure_ui_venv

    trap stop_all EXIT
    trap 'exit 0' INT TERM
    local service_log="$OUTPUT_DIR/service.log"
    start_service "$service_log"
    wait_for_health "$service_log"
    check_release
    run_ui
}

main "$@"
