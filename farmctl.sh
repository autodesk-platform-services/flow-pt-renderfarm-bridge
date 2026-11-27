#!/bin/bash
# Start / stop / inspect the local render daemons: the Tractor engine + blade,
# the Deadline 10 Worker, and the Flow PT render poller.
#
#   ./farmctl.sh start     bring up tractor-engine, tractor-blade, deadlineworker,
#                          and the render poller
#   ./farmctl.sh stop      shut all four down
#   ./farmctl.sh restart   stop, then start
#   ./farmctl.sh status    processes, reachability, blades/workers, jobs
#   ./farmctl.sh logs      tail engine/blade/worker/poller logs
#   ./farmctl.sh render-config   generate the Tractor config without starting anything
#
# The render poller (sample-project/fpt_render_poller.py) is not a farm -- it watches
# Flow PT for Versions with "Submit Render" checked and submits them. Wiring
# it in here just means one restart command instead of hunting for its PID by
# hand, which is exactly the step that got skipped the last time its code
# changed underneath a still-running process. launchd does NOT restart it on
# a crash and does NOT survive a reboot -- launchctl submit only detaches it
# from this shell, it isn't a real LaunchAgent plist with KeepAlive.
#
# The blade and the Deadline Worker both run under launchd, NOT plain `nohup
# ... &`. A process backgrounded from a shell survives, but any child it later
# spawns (a render) is killed the moment that shell's process group tears
# down -- a task starts, gets one frame in, and then sits forever with no
# renderer process alive and nothing in the log to explain why. launchd
# parents the process instead, so its children survive independently of
# whatever started this script. Cost real debugging time on both farms before
# the pattern was recognized.
#
# The Tractor engine runs against a generated copy of your own Tractor install's
# default config ($TRACTOR_ROOT/config), written to the work directory on start.
# Nothing of Pixar's is stored in this repo. Two settings are changed in the copy:
#   tractor.config  TractorDataDirectory -> <work dir>/tractor-data
#   blade.config    MaxSlots             -> $BLADE_MAX_SLOTS (default 4)
#
# Note: blades download blade.config *from the engine*, so after changing
# BLADE_MAX_SLOTS you must restart the ENGINE, not just the blade.
#
# The Deadline Repository and its MongoDB are NOT managed here -- they are
# long-lived system state set up once by the installer (mongod runs as its own
# root process, independent of any Worker). Only the Worker is a per-session
# daemon this script starts and stops.

set -u

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TRACTOR_ROOT="${TRACTOR_ROOT:-/Applications/pixar/Tractor-2.4}"
DEADLINE_LOCAL_ROOT="${DEADLINE_LOCAL_ROOT:-/Applications/Thinkbox/Deadline10}"
WORK_DIR="${FPT_FARMS_WORK_DIR:-$HOME/fpt-render-farms-work}"
FARMS_PYTHON="${FARMS_PYTHON:-$HOME/venvs/farms/bin/python}"

CONFIG_DIR="$WORK_DIR/tractor-config"
DATA_DIR="$WORK_DIR/tractor-data"
DEADLINE_DATA_DIR="$WORK_DIR/deadline-data"
PIDFILE="$DATA_DIR/engine.pid"
POLLER_LOG="$WORK_DIR/render-poller.log"

ENGINE_HOST="${ENGINE_HOST:-localhost}"
ENGINE_PORT="${ENGINE_PORT:-8080}"
BLADE_MAX_SLOTS="${BLADE_MAX_SLOTS:-4}"    # frames a blade renders in parallel

TRACTOR_BLADE_LABEL="com.fptfarms.tractorblade"
DEADLINE_WORKER_LABEL="com.fptfarms.deadlineworker"
RENDER_POLLER_LABEL="com.fptfarms.renderpoller"
DEADLINE_COMMAND="$DEADLINE_LOCAL_ROOT/Resources/deadlinecommand"
DEADLINE_WORKER_BIN="$DEADLINE_LOCAL_ROOT/Resources/deadlineworker"

mkdir -p "$DATA_DIR" "$CONFIG_DIR" "$DEADLINE_DATA_DIR"

# --------------------------------------------------------------- launchd --- #
# Small helpers so the blade and the Worker are managed identically.

launchd_pid() {
    launchctl list "$1" 2>/dev/null | grep '"PID"' | grep -oE '[0-9]+'
}

launchd_start() {
    local label="$1"; local logfile="$2"; shift 2
    local pid; pid="$(launchd_pid "$label")"
    if [ -n "$pid" ]; then
        echo "$label already running (pid $pid)"; return
    fi
    launchctl remove "$label" 2>/dev/null   # clear a stale/loaded-but-dead entry
    sleep 1
    if [ -n "$logfile" ]; then
        launchctl submit -l "$label" -o "$logfile" -e "$logfile" -- "$@"
    else
        launchctl submit -l "$label" -- "$@"
    fi
}

launchd_stop() {
    local label="$1"
    local pid; pid="$(launchd_pid "$label")"
    [ -n "$pid" ] && kill "$pid" 2>/dev/null
    launchctl remove "$label" 2>/dev/null
}

# ---------------------------------------------------------------- tractor --- #
render_config() {
    local src="$TRACTOR_ROOT/config"
    if [ ! -f "$src/tractor.config" ]; then
        echo "no Tractor default config in $src -- set TRACTOR_ROOT to your Tractor install" >&2
        return 1
    fi
    cp "$src"/* "$CONFIG_DIR"/
    chmod u+w "$CONFIG_DIR"/*
    # Point the engine's data directory at the work directory, and let each blade
    # render several frames at once. Fail loudly if a different Tractor version
    # words these settings differently, rather than silently running defaults.
    /usr/bin/sed -E -i '' "s|(\"TractorDataDirectory\":)[[:space:]]*\"[^\"]*\"|\1 \"$DATA_DIR\"|" \
        "$CONFIG_DIR/tractor.config"
    /usr/bin/sed -E -i '' "s|(\"MaxSlots\":)[[:space:]]*[0-9]+|\1 $BLADE_MAX_SLOTS|" \
        "$CONFIG_DIR/blade.config"
    if ! grep -q "\"TractorDataDirectory\": \"$DATA_DIR\"" "$CONFIG_DIR/tractor.config" ||
       ! grep -q "\"MaxSlots\": $BLADE_MAX_SLOTS" "$CONFIG_DIR/blade.config"; then
        echo "could not apply settings to the Tractor config in $src (different version?)" >&2
        return 1
    fi
}

start_engine() {
    if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then
        echo "engine already running (pid $(cat "$PIDFILE"))"; return
    fi
    render_config || return 1
    echo "starting tractor-engine on ${ENGINE_HOST}:${ENGINE_PORT} ..."
    "$TRACTOR_ROOT/bin/tractor-engine" \
        --configdir="$CONFIG_DIR" --port="$ENGINE_PORT" \
        --daemon --pidfile="$PIDFILE"
    for _ in $(seq 1 30); do
        sleep 1
        if curl -s -m 2 -o /dev/null "http://${ENGINE_HOST}:${ENGINE_PORT}/tractor/"; then
            echo "engine up (pid $(cat "$PIDFILE" 2>/dev/null))"
            # No licence => zero dispatch capacity, and the symptom is silent:
            # tasks sit in READY while blades look healthy. Surface it now.
            if ! grep -q "concurrent dispatched tasks" "$DATA_DIR/engine.log" 2>/dev/null; then
                echo "WARNING: engine reported no dispatch capacity -- it has no" >&2
                echo "         Tractor licence. Jobs will sit in READY forever." >&2
                grep -i "feature\|licen" "$DATA_DIR/engine.log" 2>/dev/null | tail -3 >&2
            fi
            return
        fi
    done
    echo "engine did not answer on port ${ENGINE_PORT}; see $DATA_DIR/engine.log" >&2
    return 1
}

stop_engine() {
    if [ -f "$PIDFILE" ]; then
        local epid; epid="$(cat "$PIDFILE" 2>/dev/null)"
        if [ -n "$epid" ] && kill -0 "$epid" 2>/dev/null; then
            echo "stopping engine (pid $epid) ..."
            kill "$epid" 2>/dev/null
            # The engine shuts postgres down on the way out and removes the
            # pidfile itself -- so poll the pid, not the file.
            for _ in $(seq 1 20); do
                kill -0 "$epid" 2>/dev/null || break
                sleep 1
            done
        fi
    fi
    rm -f "$PIDFILE"
}

start_blade() {
    echo "starting tractor-blade -> ${ENGINE_HOST}:${ENGINE_PORT} ..."
    launchd_start "$TRACTOR_BLADE_LABEL" "" \
        "$TRACTOR_ROOT/bin/tractor-blade" \
        --engine="${ENGINE_HOST}:${ENGINE_PORT}" --no-auto-update \
        --log="$DATA_DIR/blade.log" -v
    sleep 6
    echo "blade up (pid $(launchd_pid "$TRACTOR_BLADE_LABEL"))"
}

stop_blade() {
    launchd_stop "$TRACTOR_BLADE_LABEL"
    # The launcher re-execs as 'rmanpy -m tractor.apps.blade', so the process
    # to match on cleanup is that module name, NOT 'tractor-blade'.
    pkill -f "tractor.apps.blade" 2>/dev/null
}

# --------------------------------------------------------------- deadline --- #
start_deadline_worker() {
    if [ ! -x "$DEADLINE_WORKER_BIN" ]; then
        echo "deadlineworker not found at $DEADLINE_WORKER_BIN -- skipping" >&2
        return
    fi
    echo "starting Deadline Worker ..."
    launchd_start "$DEADLINE_WORKER_LABEL" "" "$DEADLINE_WORKER_BIN" -nogui
    sleep 5
    echo "worker up (pid $(launchd_pid "$DEADLINE_WORKER_LABEL"))"
}

stop_deadline_worker() {
    launchd_stop "$DEADLINE_WORKER_LABEL"
    # Deadline re-execs under a product name, not the launcher script's own
    # name, so 'pgrep -f deadlineworker' matches nothing even when it's up.
    pkill -f "DeadlineWorker10" 2>/dev/null
}

# ------------------------------------------------------------------ poller --- #
start_render_poller() {
    if [ ! -x "$FARMS_PYTHON" ]; then
        echo "FARMS_PYTHON not found at $FARMS_PYTHON -- skipping render poller" >&2
        return
    fi
    echo "starting render poller ..."
    launchd_start "$RENDER_POLLER_LABEL" "$POLLER_LOG" \
        "$FARMS_PYTHON" "$BASE_DIR/sample-project/fpt_render_poller.py"
    sleep 2
    echo "poller up (pid $(launchd_pid "$RENDER_POLLER_LABEL")), logging to $POLLER_LOG"
}

stop_render_poller() {
    launchd_stop "$RENDER_POLLER_LABEL"
    pkill -f "fpt_render_poller.py" 2>/dev/null
}

# ------------------------------------------------------------------------- #
case "${1:-status}" in
    start)
        start_engine && start_blade
        start_deadline_worker
        start_render_poller
        ;;
    stop)
        stop_blade
        stop_engine
        stop_deadline_worker
        stop_render_poller
        echo "farm stopped"
        ;;
    restart)
        stop_blade; stop_engine; stop_deadline_worker; stop_render_poller
        sleep 2
        start_engine && start_blade
        start_deadline_worker
        start_render_poller
        ;;
    status)
        echo "--- processes ---"
        ps aux | grep -E "tractor-engine|tractor.apps.blade|DeadlineWorker10|fpt_render_poller|[p]ostgres: " \
            | grep -v grep | awk '{printf "  %-7s %s\n", $2, $11}' | head -10
        echo "--- tractor engine ---"
        curl -s -m 3 -o /dev/null \
            -w "  http://${ENGINE_HOST}:${ENGINE_PORT}/tractor/ -> %{http_code}\n" \
            "http://${ENGINE_HOST}:${ENGINE_PORT}/tractor/" || echo "  not answering"
        echo "--- tractor dispatch capacity ---"
        grep "concurrent dispatched tasks" "$DATA_DIR/engine.log" 2>/dev/null | tail -1 \
            || echo "  NONE -- engine has no Tractor licence; jobs will stay READY"
        echo "--- tractor blades ---"
        "$TRACTOR_ROOT/bin/tq" --engine="${ENGINE_HOST}:${ENGINE_PORT}" --nocolor blades 2>&1 | head -5
        echo "--- tractor jobs ---"
        "$TRACTOR_ROOT/bin/tq" --engine="${ENGINE_HOST}:${ENGINE_PORT}" --nocolor jobs 2>&1 | tail -5
        echo "--- deadline workers ---"
        if [ -x "$DEADLINE_COMMAND" ]; then
            "$DEADLINE_COMMAND" -GetSlaveNames 2>/dev/null | sed 's/^/  /'
        else
            echo "  deadlinecommand not found"
        fi
        echo "--- render poller ---"
        pid="$(launchd_pid "$RENDER_POLLER_LABEL")"
        if [ -n "$pid" ]; then
            echo "  running (pid $pid)"
            tail -3 "$POLLER_LOG" 2>/dev/null | sed 's/^/  /'
        else
            echo "  not running"
        fi
        ;;
    render-config)
        render_config && echo "Tractor config written to $CONFIG_DIR"
        ;;
    logs)
        echo "=== engine.log ==="; tail -20 "$DATA_DIR/engine.log" 2>/dev/null
        echo "=== blade.log ===";  tail -20 "$DATA_DIR/blade.log"  2>/dev/null
        echo "=== deadlineworker (launchd, no persisted log by default) ==="
        echo "  use: deadlinecommand -GetJobErrorReports <jobid>"
        echo "=== render-poller.log ==="; tail -20 "$POLLER_LOG" 2>/dev/null
        ;;
    *) sed -n '2,40p' "${BASH_SOURCE[0]}"; exit 1 ;;
esac
