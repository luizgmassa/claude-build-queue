#!/usr/bin/env python3
"""gq: run a Gradle/JVM command only while holding a machine-wide build slot.

  gq run -- ./gradlew :shared:check     wait in FIFO order, run, release the slot on exit
  gq hold >> "$GITHUB_ENV"              GitHub runner job only: wait for a slot and keep it over the next steps
  gq release                            free the slot `gq hold` took (the end of the job frees it too)
  gq status                             show slots and queue
  gq enforce on|off                     turn the automatic cleanup kills on or off
  gq config max N|off                   cap the slots at N (at least 2), or no cap (default)
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # ~/.local/bin/gq is a symlink to this file
from bq import remote, settings  # noqa: E402  (standard library only, like gq itself)

SETTINGS = settings.load()
URL = os.environ.get("BQ_URL", f"http://127.0.0.1:{SETTINGS['port']}")
CONFIG = settings.CONFIG
HOLD = "gq hold"  # same text as core.HOLD
UNREACHABLE_LIMIT_S = SETTINGS["unreachable_limit_s"]
EX_TEMPFAIL = 75
BASE_SLOTS = SETTINGS["base_slots"]
# SIGALRM: a timeout wrapper outside gq (perl -e 'alarm N; exec @ARGV' gq run -- ...) would kill gq by default
# and leave the build running without a slot; it stops the child with SIGTERM instead
SIGNALS = [getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK", "SIGALRM") if hasattr(signal, n)]


def say(msg):
    print(f"[gq] {msg}", file=sys.stderr, flush=True)


def call(path, body=None, timeout=40):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def call_retrying(path, body=None, timeout=40):
    first_failure = None
    while True:
        try:
            return call(path, body, timeout)
        except (urllib.error.URLError, OSError, ValueError) as e:
            first_failure = first_failure or time.time()
            if time.time() - first_failure > UNREACHABLE_LIMIT_S:
                say(f"build-queue server unreachable at {URL} for {UNREACHABLE_LIMIT_S}s ({e}); "
                    "report this to the user, do not run the build outside the queue")
                sys.exit(EX_TEMPFAIL)
            time.sleep(3)


def agent_identity():
    ralphy = re.search(r"/sessions/(\d+)\.agent-status", os.environ.get("RALPHY_STATUS_FILE", ""))
    cp = os.environ.get("CLAUDE_PID", "")
    return {"claude_pid": int(cp) if cp.isdigit() else None, "ralphy": ralphy.group(1) if ralphy else None,
            "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID")}


def windows_program(cmd):
    """CreateProcess runs neither the `gradlew` shell script nor a `.bat` it has to find on PATH."""
    name = cmd[0]
    if not os.path.splitext(name)[1]:
        name = next((name + e for e in (".bat", ".cmd", ".exe") if os.path.isfile(name + e)), name)
    return [shutil.which(name) or name] + cmd[1:]


def parent_ticket():
    """The granted ticket this process runs under, with its id; None without one."""
    parent = os.environ.get("BQ_TICKET", "")
    if not parent.isdigit():
        return None
    try:
        st = call(f"/api/ticket?id={parent}", timeout=5)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return {**st, "id": int(parent)} if st.get("state") == "granted" else None


def run_nested(cmd):
    """A call inside a granted run takes the same slot, with no new ticket; returns only when the parent is not granted."""
    if not parent_ticket():
        return
    if os.name == "nt":  # Windows exec spawns and exits at once, so the caller would stop waiting
        sys.exit(subprocess.call(cmd))
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        say(f"cannot start {cmd[0]}: {e}")
        sys.exit(127)


def run_on_vm(j, tid, release, arm):
    """Carries out a grant for the build machine: exits with the remote code once the build ran there; returns when it
    could not start, after handing the ticket back to the queue (the server keeps its place)."""
    reason = remote.start(j, say)
    if reason is None:
        call_retrying("/api/remote", {"id": tid, "phase": "running"})
        code = remote.execute(j, say, SIGNALS, tid)
        if code is not None:
            release(code)
            sys.exit(code)
        reason = "ssh"
    arm()  # execute left the default actions in place when ssh did not start
    call_retrying("/api/remote", {"id": tid, "phase": "failed", "reason": reason})


def wait_grant(tid, started):
    """Waits in line, saying each change of place; returns the ticket's status once granted."""
    last = None
    while True:
        st = call_retrying(f"/api/wait?id={tid}&timeout=25")
        if st["state"] == "granted":
            return st
        if st["state"] != "waiting":
            say(f"ticket #{tid} ended before getting a slot: {st.get('reason')}")
            sys.exit(EX_TEMPFAIL)
        msg = f"ticket #{tid}: position {st['position']} of {st['waiting']} waiting; {st.get('blocked') or 'next'}"
        if msg != last:
            say(msg + f" ({int(time.time() - started)}s)")
            last = msg


def job_worker():
    """Pid of the Runner.Worker whose GitHub job runs this process, or None outside a job."""
    pid = os.getppid()
    while pid > 1:
        row = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True).stdout.split(None, 1)
        if len(row) < 2:
            return None
        if "Runner.Worker" in row[1]:
            return pid
        pid = int(row[0])
    return None


def hold():
    """Takes a ticket owned by the runner job, not by this process: it survives this step and dies with the job."""
    parent = parent_ticket()
    if parent:
        return print(f"BQ_TICKET={parent['id']}")
    worker = None if os.name == "nt" else job_worker()
    if worker is None:
        sys.exit("gq hold works only in a step of a GitHub runner job, on macOS or Linux")
    tid = call_retrying("/api/enqueue", {"pid": worker, "cwd": os.getcwd(), "cmd": HOLD, **agent_identity()})["id"]

    def abort(signum, _frame):  # the job outlives a cancelled step, so nothing would reap this ticket before its end
        try:
            call("/api/release", {"id": tid, "exit_code": 128 + signum}, timeout=5)
        except (urllib.error.URLError, OSError, ValueError):
            pass
        sys.exit(128 + signum)

    for s in SIGNALS:
        signal.signal(s, abort)
    started = time.time()
    wait_grant(tid, started)
    say(f"ticket #{tid}: slot held after {int(time.time() - started)}s, until `gq release` or the end of the job")
    print(f"BQ_TICKET={tid}")


def release_hold():
    """Frees only a `gq hold` ticket: inside a `gq run` it would hand over the slot of a build still running."""
    parent = parent_ticket()
    if not parent or parent.get("cmd") != HOLD:
        return say("no slot held by `gq hold` here")
    call_retrying("/api/release", {"id": parent["id"], "exit_code": 0})
    say(f"ticket #{parent['id']}: slot released")


def run(cmd):
    if os.name == "nt":
        cmd = windows_program(cmd)
    run_nested(cmd)
    job = remote.plan(cmd, say)
    tid = call_retrying("/api/enqueue", {"pid": os.getpid(), "cwd": os.getcwd(), "cmd": " ".join(cmd),
                                         "remote": job is not None, "checkout": job.dest if job else None,
                                         **agent_identity()})["id"]
    released = False

    def release(code):
        nonlocal released
        if not released:
            released = True
            try:
                call("/api/release", {"id": tid, "exit_code": code}, timeout=5)
            except (urllib.error.URLError, OSError, ValueError):
                pass  # the server reaps the ticket once this pid is gone

    def abort(signum, _frame):
        release(128 + signum)
        sys.exit(128 + signum)

    def arm():
        for s in SIGNALS:
            signal.signal(s, abort)

    arm()
    started = time.time()
    while True:
        st = wait_grant(tid, started)
        if st.get("dest") == "vm" and job is not None:
            say(f"ticket #{tid}: slot granted on the build machine after {int(time.time() - started)}s")
            run_on_vm(job, tid, release, arm)
            continue  # back to waiting, in the same place
        break
    say(f"ticket #{tid}: slot granted after {int(time.time() - started)}s; running")

    try:
        child = subprocess.Popen(cmd, env={**os.environ, "BQ_TICKET": str(tid)})
    except OSError as e:
        say(f"cannot start {cmd[0]}: {e}")
        release(127)
        sys.exit(127)

    def forward(signum, _frame):
        if os.name == "nt" and signum != signal.SIGTERM:
            return  # Ctrl+C and Ctrl+Break already reach the child through the shared console
        try:
            child.send_signal(signal.SIGTERM if signum == getattr(signal, "SIGALRM", None) else signum)
        except (ProcessLookupError, OSError):
            pass

    for s in SIGNALS:
        signal.signal(s, forward)
    code = child.wait()
    code = code if code >= 0 else 128 - code
    release(code)
    sys.exit(code)


def status():
    for _ in range(20):  # the view is empty until the server's first tick
        v = call("/api/state", timeout=5)
        if v:
            break
        time.sleep(0.5)
    else:
        sys.exit("build-queue server is up but has not finished its first scan yet")
    print("\n".join(status_lines(v)))


def destination(t):
    """`mac`, `vm`, `vm (starting)` while the machine boots, empty for a ticket still waiting."""
    if t.get("dest") == "vm" and t.get("phase") == "starting":
        return "vm (starting)"
    return t.get("dest") or ""


def status_lines(v):
    """The text of `gq status`. Without the `vm` block (no `remote` key) it is the plain queue, as ever."""
    m, vm = v["memory"], v.get("vm")
    lines = [f"slots {v['used']} in use (base {v.get('base_slots')}, max {v.get('max_slots') or 'off'}, "
             f"avail {v.get('avail_gb')} GB, reserved {v.get('reserve_gb')} GB, "
             f"swap +{v.get('swap_growth_gb')} GB/{v.get('swap_window_s')}s)  runner={v['counts'].get('runner') or 'idle'}  "
             f"enforce={'on' if v['enforce'] else 'off'}  pressure={m['pressure']}  free={m['free_pct']}%  "
             f"swap={m['swap_used_gb']}/{m['swap_total_gb']} GB"]
    if vm:
        why = f" ({vm['reason']})" if vm.get("reason") else ""
        lines.append(f"vm {vm['used']}/{vm['slots']} in use  state={vm['state']}{why}")
    if v["blocked"]:
        lines.append(f"blocked: {v['blocked']}")
    for t in v["tickets"]:
        if t["state"] != "done":
            ended = " (ended)" if t.get("agent_alive") is False else ""
            where = f"{destination(t):14} " if vm else ""
            lines.append(f"#{t['id']} {t['state']:8} {where}{t['agent']}{ended}  {t['cmd'][:90]}")
    return lines


def set_config(key, value):
    """Changes one key of config.json, keeping the others, and wakes the server to apply it."""
    try:
        cfg = json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        cfg = {}
    cfg = cfg if isinstance(cfg, dict) else {}
    if value is None:
        cfg.pop(key, None)
    else:
        cfg[key] = value
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=1))
    try:
        call("/api/wake", timeout=5)
    except (urllib.error.URLError, OSError, ValueError):
        pass


def enforce(flag):
    set_config("enforce", flag == "on")
    print(f"enforce {flag}")


def config_max(value):
    if value == "off":
        set_config("max", None)
        return print("max off")
    _n, err = settings.check("max", int(value) if value.isdigit() else value, BASE_SLOTS)
    if err:
        high = settings.SPEC["max"][4]
        sys.exit(f"max must be off or a whole number from {BASE_SLOTS} to {high}")
    set_config("max", int(value))
    print(f"max {int(value)}")


def main(argv):
    if argv[:1] == ["run"]:
        cmd = argv[1:]
        if cmd[:1] == ["--"]:
            cmd = cmd[1:]
        if cmd:
            return run(cmd)
    elif argv == ["hold"]:
        return hold()
    elif argv == ["release"]:
        return release_hold()
    elif argv[:1] == ["status"]:
        return status()
    elif argv[:1] == ["enforce"] and argv[1:2] in (["on"], ["off"]):
        return enforce(argv[1])
    elif argv[:2] == ["config", "max"] and len(argv) == 3:
        return config_max(argv[2])
    print(__doc__, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
