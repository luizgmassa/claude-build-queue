# Claude Build Queue

**English** · [Português](README.pt-BR.md)

Machine-wide FIFO queue for the heavy builds of the Claude agents (Gradle/JVM, Xcode, Node/JS, C/C++, .NET,
Swift, Rust, Go, Maven, sbt), with a memory monitor, process cleanup and a page at http://127.0.0.1:8787.
Runs on macOS, Linux and Windows.

![Queue page: slots, memory, running and waiting builds, agents](docs/queue-en.png)

![Agent dialog: session, every process with its memory share, tickets](docs/agent-dialog-en.png)

The page speaks English (EN-US) and Portuguese (PT-BR): it starts in the browser language and keeps the choice
made in its selector. Command lines and agent names are masked in these screenshots.

## Rules

The numbers below are the defaults; every one of them is a setting (see [Settings](#settings)).

- **2 slots**, shared by agents, GitHub self-hosted runners, builds outside an agent, and emulators. A runner job
  takes no slot by itself: each heavy step waits in line with `gq run` (see [GitHub runners](#github-runners)). A
  heavy step written without `gq` starts at once, but it takes a slot, reserves the memory of its type and shows as
  `NO SLOT` on the page. `gq status` shows `runner=<jobs>` or `idle`.
- **Emulators and simulators**: each Android emulator or iOS simulator running outside a ticket takes one slot, so an
  open one leaves one base slot free. One that a ticket's build started, or names in a command line, counts only as
  that ticket.
- **Strict FIFO**: only the head of the queue may start.
- **No fixed ceiling**: the first 2 slots enter freely. Every build above them enters one at a time, and
  only if: memory pressure is not critical; swap did not grow by 0.5 GB or more in the last 60 s; 30 s have
  passed since the last extra entry; and the system's available memory, minus the peak reserve of the running
  builds, minus the item's estimate, leaves ≥ 6 GB of headroom. A running build's peak reserve is its
  estimate minus its current memory (never below 0): a build that just started still counts the memory it is
  about to take. A build that ran before (same repo, worktrees together, and same build: the build commands it runs,
  without wrappers such as `perl -e 'alarm N; exec @ARGV'`, `timeout` or `env`, quiet flags or redirections; a
  shell script counts as the builds written in it plus its arguments; with no run of that build, the last runs
  of the same repo and command type) reserves,
  instead of its estimate, the mean of the most memory each of its last 3 runs still used from that second on,
  minus its current memory: once past the last peak, the reserve drops and the queue moves. A run already over
  at that second counts 0. Tickets that exit 0 and builds without a ticket keep their curve, when measured from
  their start. Queued builds and builds without a ticket (of an
  agent, of a runner step, outside both, by their command type) all reserve; an emulator reserves nothing. When a signal turns bad,
  nothing is killed: extra entries stop until it clears. `gq config max N` caps the slots at N (at least the base slots);
  `gq config max off`, the default, removes the cap.
- **Estimate per command type** (`gradle-check`, `gradle-backend`, `gradle-ios`, `gradle-test`,
  `gradle-lint`, `gradle`, `xcodebuild`, `java`, `pod`, `uv`, `node`, `cc`, `bazel`, `dotnet`, `msbuild`,
  `swift`, `cargo`, `go`, `maven`, `sbt`): the largest peak of the last 5 released runs
  of the same type; before that, the starting estimate of the type, in the settings. The peak adds up the `gq` tree, the
  Gradle daemon serving the client, its workers and the Kotlin daemon attached to it.
- **Memory**: only critical pressure blocks (nobody enters, extra slot included). macOS: the kernel's `critical`
  level (`warn` does not block). Linux: PSI `full avg10` ≥ 10% in `/proc/pressure/memory`. Windows: the
  kernel's low-memory notice (`LowMemoryResourceNotification`). Without that signal: under 5% of RAM available.
- These count as a run: `./gradlew`, `xcodebuild`, `pod install`, direct `java`/`kotlinc`, `uv run`.
- These also go through the queue (the hook demands `gq run`), with their own command type:
  - Node/JS: `npm`/`pnpm`/`yarn`/`bun` install, test and scripts named like build/test/compile/typecheck/e2e
    (not dev/watch/serve/start), `npx`/`exec`/`dlx` of the tools below, `tsc`, `next build`, `vite build`,
    `jest`, `vitest` (not in watch mode), `nx`/`turbo` build/test tasks, `webpack` (not `serve`/watch);
    `--filter`/`--workspace`/`--cwd` values are understood (`pnpm --filter web build`);
  - C/C++: `cmake --build`, `make`, `ninja`, `msbuild`, direct `clang`/`gcc`/`g++`/`cc` with an input file,
    `bazel build|test|coverage`;
  - .NET: `dotnet build|test|publish|restore|pack|msbuild`;
  - others: `swift build|test`, `cargo build|test|bench|check|clippy`, `go build|test|install`, `mvn`/`mvnw`, `sbt`.

  Version and help queries (`--version`, `--help`, `/version`) and cheap subcommands (`npm run dev`,
  `go vet`, `dotnet run`, `cmake -S . -B build`) stay outside.
- A build without a slot is never killed, Gradle included: the hook is the only enforcement. It still takes a
  slot, so the queue waits for it.
- Builds outside an agent (your terminal, Android Studio) take a slot, but are never killed.
- Never touched: the runner (`GITHUB_ACTIONS`, or a command line containing a runner marker, `/actions-runner/`
  by default), a process whose command line contains a protected path (none by default; a local backend, for
  example), `claude` processes, the server itself.

## Settings

The ⚙ button on the page opens the settings. The simple part has the base slots, the cap, a memory profile
(Careful, Balanced, Bold: headroom, swap limit and gap between extra builds together), the cleanup and the start
with the system. **Advanced** has every setting, each with its default: queue and memory thresholds, cleanup
timers, protected paths and runner markers (one per line), the starting estimate of each command type, the port
and the scan interval.

**Save & Apply** validates every value (nothing is saved while one is wrong), writes `config.json` and restarts
the server; running builds keep running and `gq` reconnects. A new port moves the page to it; `gq` and the hook
read the port from `config.json` too, but a `gq` already running keeps the old one, so change it with no build
waiting. `BQ_PORT` in the server's environment wins over the setting. The start with the system is the service
manager's own switch (launchd, `systemctl --user`, the logon trigger of the Windows task); reinstalling turns it
back on. The page accepts these changes only from itself: a JSON request whose `Host` and `Origin` are
`127.0.0.1` or `localhost` on the server's port.

## Use by the agents

```
cd ../worktree && gq run -- ./gradlew :shared:check      # Bash with run_in_background: true
gq status
gq config max 6        # optional cap on slots; off by default
```

`gq` takes a ticket, waits for a slot without spending tokens, runs the command and frees the slot on exit
(crashes included: the server reaps the ticket when the `gq` PID dies). `gq` inside a `gq` reuses the slot.

The global `PreToolUse` hook (`bq/hook.py`) denies every Bash call that runs these commands outside
`gq run`, and every `gq run` without `run_in_background`.

`gq status` prints the slots, memory, why the queue is stopped, and the open tickets; `(ended)` marks a ticket
whose agent has died. `gq`, the hook and the server log speak English; only the page is translated.

## GitHub runners

On the runner's machine, prefix every heavy step with `gq run --`: it waits its turn, may go to the build machine and
frees the slot at its end. The hook does not see workflows, so nothing forces the prefix on a new step.

A step that cannot take the prefix (an action that boots an emulator) uses a held slot:

```yaml
- run: gq hold >> "$GITHUB_ENV"   # waits for a slot; the job's next `gq run` calls use the same one
- uses: reactivecircus/android-emulator-runner@v2
- if: always()
  run: gq release
```

The ticket belongs to the `Runner.Worker`: without `gq release`, the slot is freed when the job ends or dies.
`gq release` frees only a slot of `gq hold`, never the one of a `gq run`. It works only in a runner job, on macOS or
Linux.

## Remote builds (`remote` in `config.json`)

Off by default. With a `remote` key, the server of this queue is the only scheduler of two places: this machine and
a build machine. The Mac is the default. When the head of the line cannot enter here (base slots full and the extra
slot refused for memory, swap or the configured max, or memory pressure at or above `block_pressure`, critical by default), the eligible tickets waiting,
in order, take the build machine's free slots (`slots`). A refusal only for the gap between extras (`extra_gap_s`)
does not count: nobody goes remote for it. The destination is written once, when the ticket is granted, and never
changes; a ticket that cannot run remotely keeps its place for the next local slot. The build machine needs only
`ssh`, `rsync` and whatever the build reads from `local.properties` (the Android SDK through `ANDROID_HOME`, for
example), because ignored files are not copied; it needs no `gq`. Edit `config.json` by hand; the page does not show
this key and keeps it on Save & Apply.

```json
{"remote": {"host": "me@build-vm", "root": "~/remote-builds",
  "ssh_options": ["-i", "~/.ssh/google_compute_engine"],
  "instance": "build-vm", "zone": "us-central1-a", "project": "my-project"}}
```

- `host` (required): the `ssh` target. `root` (required): where the checkouts live there; `~/x` is relative to
  the remote home.
- `ssh_options` (optional): extra `ssh` arguments, also used by `rsync`.
- `instance`, `zone`, `project` (optional, all three or none): `gcloud compute instances start` before each
  remote run, so a stopped Compute Engine VM comes up. A `describe` then checks that it is on its way up: a start
  sent while the VM is still stopping (its idle shutdown) ends DONE without starting it, so `gq` waits the stop
  out and starts it again, for up to 180 s. Then `gq` waits up to 180 s for `ssh … true`. Each `gcloud` call has
  120 s to answer: one that hangs is killed and counts as a failed start (`start: timed out after 120s`), so
  the ticket goes back to the queue instead of holding the build machine's slot.
- `slots` (optional, whole number from 1, default 2): how many builds the build machine runs at once. The server
  counts them; a ticket holds one from its grant until its release (or until its `gq` dies). A checkout has one
  build there at a time: the copy of a second one would rewrite the sources under the first, so a ticket whose
  checkout already has a build on the build machine waits, for a local slot or for that build to end.
- `cap_metadata_key` (optional, needs `instance`, `zone` and `project`): before starting the machine, `gq` reads
  its metadata (`gcloud compute instances describe`); a value `true` under this key (a budget function sets it) makes
  the machine unavailable (`budget exceeded`).
- `fetch_back` (optional, list of `rsync` patterns): copied back from the build machine in addition to the reports,
  test results and outputs (`build/reports`, `build/test-results`, `build/outputs`), for example
  `build/generated/openapi/***`. Default: none. Before each command the build machine deletes what comes back
  (these patterns and the three above), so a report of an earlier run never reaches this machine; the Gradle build
  cache restores the outputs of tasks that did not change.
- `local_tasks` (optional): a task containing one of these, case-insensitive, runs locally. Default:
  `ktlintFormat` (it rewrites the sources here), `ios`, `generateDummyFramework`, `installDebug`, `connected`,
  and `dependencyCheck`, `applyMigrations`, `assemble`, `bundle`: they read keys, a database or a signing file
  that exist only here (`~/.config`, the environment). `gq` sends no environment variable and no file outside
  the checkout, so no secret leaves this machine.

Eligible: `./gradlew …` or `perl -e '<code>' ./gradlew …` (passed whole, so the `alarm` applies remotely), run
inside a git checkout, with no local task and no `-p`/`--project-dir` outside the checkout. Values of `-x`,
`--tests`, `-p`, `-I`, `-c` and `--console` are not tasks. Everything else (`xcodebuild`, `pod`, `uv`, `node`,
a script, a nested `gq`) stays local.

The client only tells the server, when it enqueues, whether the command is eligible. When the ticket is granted for
the build machine, `gq`:

1. starts the machine and copies the checkout to `<root>/<main repository>/<worktree>` with `rsync --delete`,
   leaving out `/.git` and every file `.gitignore` ignores (`local.properties` included); the remote `build/`,
   `.gradle/` and `.kotlin/` survive, so the remote build stays incremental. The ticket stays granted, on the
   build machine's slot, from here to the end;
2. adds `--no-daemon` and `-Pkotlin.compiler.execution.strategy=in-process` after `./gradlew`, prints
   `[gq] remote <host>: <cmd>` and runs `ssh -tt <host> 'cd … && exec env BQ_TICKET=<id> <cmd>'` (no `gq` there);
3. copies `build/reports/`, `build/test-results/` and `build/outputs/` of every project back, even when the
   build fails, and exits with the remote exit code.

No daemon outlives a remote build: the build machine has no `gq` to end an idle Gradle or Kotlin daemon, so every
remote build runs without them. The price is a cold JVM each time: Gradle starts, loads the build and compiles with
no warm daemon behind it, and the Kotlin compiler runs inside the Gradle JVM, on the heap of `org.gradle.jvmargs`
instead of `kotlin.daemon.jvmargs`. When `org.gradle.jvmargs` asks for a JVM other than the client's, Gradle still
forks a single-use daemon, which ends with the build. What is on disk still counts: `build/`, `.gradle/` (the
configuration cache) and the Gradle build cache. A local build keeps its daemons; the cleanup below ends them.

If the budget is spent, the VM does not start, `ssh` does not answer or the first copy fails, `gq` prints
`[gq] remote unavailable (<step>: <error>)`, hands the ticket back to the queue (same id, so the same place) and the
build machine leaves the choice for 300 s. The build runs nowhere until the next grant. Once the remote build has
started it never runs locally: a dropped connection exits 255 with `[gq] remote connection lost`. SIGTERM,
SIGINT, SIGHUP or SIGALRM on the local `gq` stop `ssh`; the pseudo-TTY makes sshd send SIGHUP to the remote build,
and the ticket's release frees the build machine's slot. A `gq` killed outright (SIGKILL, out of memory) stops
nothing: the server reaps its ticket and, with `gq enforce on`, ends the `ssh` it left, found by the
`BQ_TICKET=<id>` of its command line, so the remote build does not go on in a slot already free. A client that does not report `remote` (an old `gq`) never
gets the build machine. An invalid key prints `[gq] remote config ignored (<field>)` and changes nothing. Not on
Windows (no `flock`, no native `rsync`).

### The general queue view

With the `remote` key, `gq status` and the page list every ticket once, Mac and build machine together. Each ticket
has a destination: `mac`, `vm` (`vm (starting)` while the machine boots) or empty while it waits. `gq status` adds a
line `vm <used>/<slots> in use  state=<state>` after the slots line, and the page adds a card and a destination
column. Without the key none of this appears and the output is unchanged. A remote ticket stays listed until its
`release`.

`state` is the first that applies: `no_budget` (the metadata `cap_metadata_key` is `true`, or the last start failed
with `budget exceeded`); `unavailable (<reason>)` (a recent failure, for 300 s); `starting` or `on` (a ticket on the
machine is starting or running); otherwise what Compute Engine says: `RUNNING` is `on`, `STAGING` and `PROVISIONING`
are `starting`, anything else is `off`, and `unknown` before the first answer or when `gcloud` fails. A server thread
runs `gcloud compute instances describe` every 60 s (the tick never waits for it; it looks in `PATH`,
`/opt/homebrew/bin` and `/usr/local/bin`). Without `instance`, `zone` and `project` nothing is asked and an idle
machine counts as `on`.

## Cleanup (`gq enforce on|off`)

In `off` (dry run) the page only lists what it would kill. In `on`:

- agent process whose `claude` session has already died: SIGTERM on the tree, SIGKILL after 10 s (Windows has
  no graceful stop: it dies at once);
- `ssh` of a remote build whose ticket was reaped because its `gq` is gone;
- agent Gradle daemon idle for 20 s (no client connected) and no grant in the last 20 s;
- agent Kotlin daemon idle for 60 s, even with builds running (KGP falls back to the compiler inside Gradle);
- Gradle worker whose parent daemon died (its parent is no longer a Gradle process: init, a Linux subreaper,
  or a reused Windows pid);
- toolchain run (`npm`, `make`, `cargo`, ...) and build server whose agent died: MSBuild reuse nodes
  (`MSBuild.dll /nodemode:`), `VBCSCompiler`, the Razor server (`rzc.dll server`), the bazel server,
  `tsc --watch`, `eslint_d`. IDE language servers and caches (`tsserver`, `rust-analyzer`, `clangd`,
  `sourcekit-lsp`, `sccache`) are never touched;
- compiler (`clang`, `gcc`, `cc1plus`, `swift-frontend`, `rustc`) whose driver died (init or a subreaper
  adopted it). A compiler under a live parent (IDE, `pip install`) is left alone.

The owner of each process comes from the `CLAUDE_PID`, `CLAUDE_CODE_SESSION_ID` and `RALPHY_STATUS_FILE`
variables, which every process an agent creates inherits, detached daemons included.

## Installation

Needs Python 3.10+. The server runs in a venv with [psutil](https://github.com/giampaolo/psutil), which reads
processes, environment, connections and memory on all three systems; `gq` and the hook use only the standard
library.

| System | Install | `com.massa.build-queue` service | Log |
|---|---|---|---|
| macOS | `./install.sh` | launchd agent | `~/Library/Logs/build-queue.log` |
| Linux | `./install.sh` | `systemctl --user` | `journalctl --user -u com.massa.build-queue` |
| Windows | `powershell -ExecutionPolicy Bypass -File install.ps1` | Task Scheduler task, at logon | `~/.local/share/build-queue/server.log` |

On Linux the user service stops at logout; to keep it running: `loginctl enable-linger $USER`.
On Windows the installer puts `gq` (for Git Bash, where Claude Code runs Bash) and `gq.cmd` in `~/.local/bin`;
that folder must be on PATH.

Tests, the same ones GitHub Actions runs on macOS, Linux and Windows (on Windows the venv Python is
`Scripts\python.exe`):

```
~/.local/share/build-queue/venv/bin/python -m unittest discover -s tests -p "test_*.py"
~/.local/share/build-queue/venv/bin/python tests/live_check.py   # real queue, isolated on port 8788
```

Hook in `~/.claude/settings.json`, `hooks.PreToolUse`:

```json
{"matcher": "Bash", "hooks": [{"type": "command",
  "command": "python3 $HOME/Projects/claude-build-queue/bq/hook.py"}]}
```

On Windows, `python` instead of `python3`. State: `~/.local/share/build-queue/` (`queue.db`, `config.json`).
