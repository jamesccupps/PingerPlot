# PingerPlot - notes for Claude Code

A continuous-traceroute network path monitor (MTR-style), Python standard library only: a Tkinter window
(`gui.py`), a headless runner for Task Scheduler (`headless.py`), and one engine under both (`monitor.py`). Shipped
for Windows as a per-user installer and a portable zip (PyInstaller onedir + Inno Setup), with signed in-app
updates. Every
round re-probes the whole path, so per-hop loss, latency, jitter and MOS accumulate over time and route changes are
seen live. ICMP needs no administrator rights on any platform (Windows: the IP Helper API; Linux/macOS: unprivileged
`SOCK_DGRAM` ICMP sockets); TCP/UDP traceroute needs Administrator on Windows (a raw `SIO_RCVALL` capture).

The repo is public on GitHub (`jamesccupps/PingerPlot`). It is a tool for mapping networks, so **no real addresses
in tracked files**: RFC 5737 (`192.0.2.x`, `198.51.100.x`, `203.0.113.x`) in docs and tests, enforced by
`tests/test_no_real_addresses.py`. Keep the README, CHANGELOG.md, `release-notes/`, ROADMAP.md and this file current
as work happens, and the repository's About text and topics too. Sibling projects with the conventions this one is
moving to: UniFi Stock Watcher (Python/Tk, the closest match), Slate (Rust), Protect Panes (Electron).

## Commands

```
python -m pytest                       # ~30 s; Windows, Linux (xvfb-run -a for the GUI tests) and macOS
python main.py                         # the app (real %APPDATA%\PingerPlot settings)
python -m pingerplot.headless cfg.json # headless; --init writes a starter config, --report N runs N rounds and exits
python -m pingerplot.selftest 8.8.8.8  # a quick trace in the console
python scripts/demo.py                 # the real app against a pretend network; --shots DIR takes the pictures
python -m pip install --require-hashes --only-binary=:all: -r packaging/requirements-build.txt
python packaging/build_windows.py      # dist\: PingerPlot\ (both exes), the zip, Setup.exe (Inno Setup 6), latest.json
                                       #   --program / --package [--sign]: the release's two halves (see Releasing)
pwsh packaging/test_portable.ps1       # unzip, --self-test, a headless loopback probe
pwsh packaging/test_update.ps1 -Kinds portable   # a copy updates itself to dist\ (installed: CI only, it replaces yours)
```

Run the suite after any change. On the development PC `python` is 3.14 (`C:\Program Files\Python314`, with user
site-packages enabled; `py -3.12` matches the release build). Linux needs
`sudo sysctl -w net.ipv4.ping_group_range="0 2147483647"` for the ICMP backend.

## Layout

- `pingerplot/monitor.py`: the engine. `Monitor` (one per target): `start()` clamps and records options, a worker
  thread traces then loops rounds; probes fan out over a pool sized to `max_hops`; reverse DNS on its own pool;
  alerts, events, webhook, probe CSV, session save/load. `start_options()` reproduces a run's options.
  `per_target_log_path()` derives `probe_<target>.csv`.
- `pingerplot/sharedhops.py`: `SharedHops` (`BROKER`, one per process): a hop several targets share is probed once
  a round. Key = probe settings + TTL + the routers up to it (`Monitor._share_plan`, from `RouteTracker.settled`);
  one leader per key, followers wait (never past their timeout + 0.25 s) or take a result fresh for 0.9 x their
  interval, never twice; `usable()` takes only that router's time-exceeded or a plain timeout. Own checks every
  `period()` = max(10, sharers) rounds, turns by join order (`turn()`), `due()` also fires once the period passed.
  ICMP only. `_gather_range(..., shared)` gets the extra argument only when there is something to share: many tests
  replace `_gather_range` with `(lo, hi, gen)` lambdas.
- `pingerplot/report_html.py`: the History range as one HTML file; `SvgCanvas` lets `gui_history.draw_chart` draw the
  chart as inline SVG, so report and page can't drift. Everything from the network or a user goes through
  `html.escape`; written to `<path>.part` via `settings.open_temp`, then `os.replace`.
- **History file versions**: meta `schema` stays 1 for additive changes (1.8 refuses to record into a file above 1,
  which would turn off an older headless runner sharing the file); meta `layout` counts additive changes (2 = the
  `hours` table). `hours` is rolled up from `minutes` at clean-up (`Recorder._roll_up`) behind meta `hours_until`,
  2 h behind, in one IMMEDIATE transaction so two programs never roll an hour twice; an older file is backfilled in
  batches with the cap and the minutes' age clean-up held meanwhile. Ranges of `HOURS_FROM_S` (25 days) or more read
  hours, then the minutes after the mark. `SELECT min(x), max(x)` in one statement scans; use two.
- `pingerplot/inet.py`: IPv4/IPv6 helpers. `family()`/`is_v6()` read the address text (a colon), never DNS;
  `show()` is the one written form (compressed, lower case, zone kept); `sockaddr()` builds the tuple with the scope
  id (Python takes the scope from the tuple, not the text); `typed_ipv6()` is shared by the Add box and headless.
- `pingerplot/model.py`: `Hop` (ring buffer of `Sample`s, statistics), `HopView` (immutable snapshot for the UI),
  `mos()`, `csv_safe()`, `hop_from_session()` (the one session-hop parser), `draw_version()`.
- `pingerplot/icmp.py`: the Windows backend (`IcmpSendEcho`, `IcmpSendEcho2Ex` for a source address) and the
  dispatcher: `ping()` calls `icmp_posix.ping()` off Windows. `PingResult` and the IP_STATUS vocabulary both
  backends speak.
- `pingerplot/icmp_posix.py`: Linux/macOS. `SOCK_DGRAM`/`IPPROTO_ICMP`; TTL-exceeded from the error queue
  (`IP_RECVERR`, Linux) or as a readable message (macOS); kernel receive timestamps (`SO_TIMESTAMPNS`, Linux);
  `reply_is_ours()` matches replies to probes; `next_seq()`.
- `pingerplot/tcpudp.py`: TCP/UDP probes. `probe()` (one), `probe_path()` (a round in parallel on one capture
  socket; every hop to the port set, each from its own socket, matched on its source port: no per-hop port walk),
  `_parse()`/`_match()` (ICMP errors), `source_problem()`, strict source binding.
- `pingerplot/gui.py`: `App`. Header (status, the ⋯ menu), Targets / Settings pages; target cards on the left; the
  detail on the right (MOS, the red alert banner, Hops / Timeline / Map / Events). `_start(target, options)`: a new
  target gets the Settings page's defaults (`_default_options()`), a stopped one its own options. A 700 ms refresh
  timer only reads snapshots. `_post()` queues work from other threads; `_drain_ui` runs it every 50 ms.
- `pingerplot/gui_settings.py` (`FIELDS`, `OptionVars`, the option form, `SettingsPage`, `EditTargetDialog`),
  `gui_widgets.py` (`ScrollFrame`, `Nav`, `TargetCard`, `setting_row`, `section`), `gui_charts.py` (drawing the
  graph, timeline and map onto canvases), `gui_updates.py` (`Updates`: checks, the bar, the Settings card).
- `pingerplot/theme.py` + `gfx.py`: the house look shared with UniFi Stock Watcher. Light/dark palettes, ttk elements
  drawn as signed-distance rasters into 9-slice `PhotoImage`s, Segoe Fluent icons with fallbacks. Every ttk style
  comes from `Theme`; `legacy_colours()` maps the palette to the keys the drawing code reads (`gui.COLORS`).
- `pingerplot/winplatform.py`: DPI awareness, the AppUserModelID, dark title bars, the Run key (Start with Windows,
  `--minimized`), `SingleInstance` (a named mutex; a second launch shows the first through the tray window).
  `tray.py`: the notification-area icon on its own thread (`Shell_NotifyIconW`). `tkthreads.py`: see below.
- `pingerplot/updater.py` + `ed25519.py` + `update_key.py`: signed updates (below). `selfcheck.py`: `--self-test`.
- `pingerplot/launch.py`: every way of starting the window (main.py, `-m pingerplot`, the `pingerplot` command)
  goes through it, so a Python without Tk gets the distro package to install. `xdg.py`: Linux's stand-ins for the
  tray and Run key: `notify-send` notifications, the applications-menu and autostart `.desktop` entries (Exec
  quoted per the Desktop Entry spec; `launch_args()` is main.py in a checkout, `-m pingerplot` for pip/pipx).
  `winplatform.system_prefers_dark()` reads the freedesktop settings portal through `gdbus` on Linux.
- `pingerplot/headless.py`: config → `Target`s, `supervise()` (restart with back-off), `print_events()`,
  `print_status()`, `run_report()`/`format_report()`, `print_comparison()`, `shutdown_all()`.
- `pingerplot/compare.py`: baseline diff (per TTL; a changed address is *rerouted*, never a latency delta).
- `pingerplot/geoip.py`: ipwho.is lookups (on by default while monitoring; off, only the Map asks; rate-limited,
  private addresses never sent). `places.py` reads a router's city from its name; `locating.py` decides what's
  shown: the name first, then the database, each unless round trips rule it out. Every location on screen comes
  from a `locating.Locator` (a test scans for `geo.get` anywhere else). Anchors (routers placed by name) come from
  every live target: the check is only valid for round trips measured from the same place at about the same time.
  `trouble.py`: "where the trouble is" (`rank()`, `verdict()`, `shared()`), for the Map and the alert text.
- `pingerplot/settings.py`, `appicon.py` (the icon, drawn), `worldmap.py` (Natural Earth coastlines as data),
  `selftest.py`.
- `launch.ps1` (+ `Setup.cmd`, `PingerPlot.vbs`): launch, elevate, shortcuts, the elevated logon task.
- `packaging/`: `pingerplot.spec` (onedir: `PingerPlot.exe` and `pingerplot-headless.exe` share `_internal`),
  `build_windows.py`, `PingerPlot.iss` (AppId `{64B8717F-...}` must never change), `signing.py` (the release key and
  `latest.json`), `authenticode.ps1` (code-signs one file through Azure Artifact Signing), `check_signatures.ps1`,
  `make_icon.py`, `headless_entry.py`, `requirements-build.txt` (hash-pinned), and the tests CI runs on the built
  files: `test_portable.ps1`, `test_installer.ps1` (both take `-Publisher` to check signatures),
  `test_update.ps1` (+ `update_test_helper.py`).
- `scripts/demo.py`: the real engine and window against simulated paths (RFC 5737 addresses); the README and site
  pictures come from `--shots site/images`. `scripts/make_social_preview.py` (Pillow, dev only). `site/`: the
  GitHub Pages page (`.github/workflows/pages.yml`); `site/privacy/index.html`, the privacy policy.
- Data (never in the repo): `%APPDATA%\PingerPlot\` (`settings.json`, `update.log`; XDG config dir elsewhere), or
  beside the exe for a portable copy (`portable.txt` there), or `PINGERPLOT_DATA_DIR`. Probe CSVs wherever the
  user puts them, a path that isn't absolute under `settings.log_dir()`; sessions wherever the user puts them.

## Design decisions and gotchas

- **Threads and Tk.** Monitor workers never touch Tk. The GUI polls `snapshot()`, `summary()`, `events_after()` and
  friends (all copy under the monitor's `RLock`) every 700 ms, and redraws a canvas only when `draw_version()`
  changes. `_refresh` re-arms in a `finally`: one exception in a redraw used to freeze every target's display.
- **Run generations.** `start()` bumps `_generation`; every write a worker makes checks it (`_alive(gen)`,
  `_apply_probe`, the trace trim, shrink/grow, status). `stop()` joins for timeout + 2 s and moves on, and DNS
  resolution can outlive that, so a superseded worker must never write into the new run.
- **Stopping many monitors**: `request_stop()` on all, then `stop()`/`shutdown()` each, or the waits add up
  (`_stop_all`, `_on_close`, `headless.shutdown_all`).
- **Statistics are per TTL across responders** (the MTR model), but the **alert window counts only samples since the
  current responder took the TTL** (`Hop.since_change`): after a reroute a router's rate-limited TTL-exceeded
  replies used to read as the destination's loss.
- **Jitter** is the mean absolute difference between consecutive received RTTs (lost probes skipped), not the
  standard deviation (changed in 1.3.3). It's the jitter term in `mos()`'s simplified E-model.
- **Alerts** judge the destination hop only, gated on it having answered (`Hop.answered`, a lifetime flag: the
  sample window holds no reply once an outage outlasts it) and on a full window; keys are `(ttl, kind)`; a route
  change retires the old destination's keys. An alert clears after `ALERT_CLEAR_WINDOWS` windows of clean rounds
  (`_alert_clean`); tests that want an immediate clear set that constant to 0.
- **A destination answers any TTL at or past its distance.** So a reply from past the end is not evidence it moved
  (`_grow_route` asks the old TTL in the same wave, and lengthens on a router's TTL-exceeded there or after
  `GROW_CONFIRM` searches in a row), and the first trace can overshoot (`_shrink_route` says so instead of "Route
  shortened" when no router ever answered in between). Searches for a missing destination back off
  (`_search_at`); one that never answered is looked for past the last router (`_first_contact`).
- **A reply with an address but no round trip is a router's "unreachable"**, not the hop's router: `Hop.record`
  doesn't adopt it, `PingResult.responded` is False for it, and `_note_unreachable` names it in Events.
- **This PC offline** (`icmp.failed_here`, `NOT_SENT`; for TCP/UDP, which can't tell a local failure from a
  timeout, the route table via `tcpudp.local_ip_for`): a round where nothing answered and every probe failed here is
  held: it goes to the probe CSV only, never to samples or the history, and alerts aren't evaluated. The hold ends
  when anything answers, or after `alert_window` rounds whose probes left the PC unanswered.
- **First trace** probes `TRACE_WAVE` (8) TTLs at a time and takes results in TTL order, stopping where a
  one-at-a-time trace would have.
- **Webhooks**: `WEBHOOK_FORMATS` (json, ntfy, slack, teams as an Adaptive Card, discord) through `send_webhook`;
  `_send_webhook(url, payload)` stays the generic JSON path that tests fake. Reminders go to the webhook only.
- **History retention** is published by the window in the file's `meta` table (`retention`); the headless runner
  follows it for keys its config doesn't set. The size cap trims the kind taking the most room and notes it in meta
  (`capped_<table>`). Age-based clean-up is held while the wall clock has run more than a day ahead of elapsed time.
- **`Monitor.auto_retry`** (the window sets it; headless uses `supervise()`) retries a failed start inside the
  worker (`_start_up`), `retrying` holding the reason. **DNS follow** waits for the old address to go quiet or an
  hour out of the answers (`DNS_FOLLOW_AFTER_S`). Beep, events and the webhook happen outside the
  lock. Event kinds: `route`, `alert`, `clear`, `info`, `warn` (`warn` never beeps or fires the webhook).
- **Webhooks never log or show the full URL** (`_webhook_host()`): Slack, Teams and ntfy put the secret in the path.
  A failed delivery is a `warn` event.
- **Source IP** is checked up front in every mode (`tcpudp.source_problem()`); TCP/UDP probes bind strictly when
  the user chose the address and report `ERROR_INVALID_NETNAME` (1214) per probe if it goes away, like the Windows
  ICMP API does. An auto-detected source falls back as before.
- **IPv6.** Windows: `Icmp6CreateFile`/`Icmp6SendEcho2`/`Icmp6ParseReplies`; `IPV6_ADDRESS_EX` is **packed** (address
  at offset 6, Status at 28, checked against Windows' raw reply bytes for ::1). POSIX: `SOCK_DGRAM`/`IPPROTO_ICMPV6`,
  `IPV6_RECVERR`, offender as a `sockaddr_in6` in the error queue. `ADMIN_PROHIBITED` = 11100 is ours (11019 is
  ipexport.h's `IP_ADDR_DELETED`). The family is chosen once per run (`ip_version`; Auto = the first
  `getaddrinfo(AF_UNSPEC)` result, no `AI_ADDRCONFIG`); a typed address ignores the setting. Full TCP/UDP traces
  refuse IPv6 (the capture is IPv4's). ICMP payload cap over IPv6 is 1452 (`size_note`). Never verified on a real
  multi-hop IPv6 path, so it ships experimental (`monitor.V6_EXPERIMENTAL`, once a run in Events): drop that once a
  real path has been traced.
- **One SYN per TCP probe** (`tcpudp._one_syn`): `SIO_TCP_INITIAL_RTO` (ctypes `WSAIoctl`, before `connect()`) with
  `MaxSynRetransmissions` = 0xFE (no resends) and `Rtt` = the probe timeout. Without it Windows resends the SYN at
  +1 s and retries a refusal twice (~2 s), so loss read as ~1,000 ms samples and a closed port took 2 s. With it a
  refusal is still `WSAECONNREFUSED`, at once (`TCP_MAXRT` turned it into a timeout). Linux can't send just one
  (`TCP_SYNCNT` >= 1): `_syn_resent` reads `TCP_INFO` `tcpi_total_retrans` and a handshake on a resend is lost. The
  3000 ms **TCP timeout floor** applies only where `monitor.tcp_refusal_is_slow()` (Windows without the option).
- **POSIX timing**: with `SO_TIMESTAMPNS` the RTT is the kernel's receive stamp minus `time.time_ns()` taken just
  before `sendto`; a stepped clock falls back to `perf_counter`. Python doesn't export the constant: 35
  (asm-generic) only on architectures known to use it. macOS and TCP/UDP time in user space.
- **macOS replies** are matched by sequence number (unique per probe, `next_seq()`) and, for router errors, the
  quoted echo header; Linux's ping sockets already deliver only a socket's own replies. Untested on a Mac.
- **Probe log**: one file per target (no target column; the CSV layout stays compatible), rolls over at 25 MB with
  one backup; a failed rollover (the file open in Excel) logs once, keeps appending and retries after 60 s.
  RTT to 3 decimals with zeros trimmed. The window resolves a path that isn't absolute against `settings.log_dir()`
  (`gui_settings.full_log_path()`, in `App._start`) before the engine sees it, and saves the resolved path: the
  engine opens what it's given, relative to wherever the program started. `log_dir()` is `Documents\PingerPlot`
  (`settings.documents_dir()`: Windows' known folder via `SHGetFolderPathW`, XDG `user-dirs.dirs`, `~/Documents`),
  or `config_dir()/logs` for a portable copy or `PINGERPLOT_DATA_DIR`. Headless still resolves beside its config.
- **Sessions and configs are untrusted input**: `hop_from_session()` type-checks every field; `load_dict()` parses
  everything before changing state; files people author are read as `utf-8-sig` (PowerShell 5.1 writes a BOM).
- **Settings** save per-target options (`target_options`, filtered to `START_OPTION_KEYS` on load; a 1.3.x file
  with names only still loads). A loaded session lives in `_monitors` as `"<name> (loaded)"` and is never saved as
  a target.
- **No writes through a link.** `settings.save()` and `GeoResolver.save()` open their `.tmp` with
  `settings.open_temp()`: a link or junction there (`history._is_link`, any reparse point) raises `LinkRefused`
  (logged once; the save returns False, the link is left), otherwise a leftover file is unlinked and the temp
  created `O_EXCL`, 0o600, so a link planted after the check is never followed. Run elevated, PingerPlot would
  otherwise write wherever a planted link points. A settings folder that is itself a link is still accepted.
- **Geo lookups**: only an answer with the service's `"success"` is cached (no usable position there is "no
  location", kept 30 days). Anything else raises `LookupFailed`: `replied` says an HTTP reply came back, and only
  those count toward `_DAILY_CAP`; `NotAnAnswer` (JSON without `"success"`: its limit message, a filter's page) is
  retried after `_UNSURE_RETRY_S`, other failures after `_RETRY_S`. `_FRUITLESS_LIMIT` failures in a row pause
  everything (`_paused_until`, `_RETRY_S` doubling to an hour; `paused` is the Map's reason). Each worker gets its
  own stop `Event` as an argument: `start()` after `stop()` starts a new worker at once while the old one finishes
  the lookup it's in (up to 6 s), so the day's count is taken under `_lock` and saves under `_save_lock`. With
  lookups off, `App._apply_lookups()` runs every refresh: the worker runs only while `_map_showing()`
  (`winfo_viewable`), and `forget_queued()` drops what's waiting when it stops or the setting goes off. Nothing
  else may call `geo.request()` with the setting off (hop Details, History's hops check `lookup_var`).
- **Locations are checked both ways.** `Locator.where()` runs `ruled_out()` on a name's place as well as the
  database's: ruled out, it's `Where.name_why` (Details shows it), the database's answer is used if it passes, and
  `anchors()` already drops a name that contradicts the rest. Two names that contradict only each other are both
  dropped as anchors, so both are still drawn. `Monitor._where()` (alert text) builds
  `Locator(None, anchors(...), path_of(views))`: names only, the same check.
- **Where the trouble is** (`trouble.py`) speaks only from evidence. `rank()` returns `Ranked` rows with `probes`
  (the fewest at any answering hop) and `onset`. Below `MIN_PROBES` (20) at every hop `verdict()` only says how
  many so far (`quiet=True`, for alerts, returns ""). `_onset()` calls loss only when the destination's carried
  loss is at least 1% and over `NOISE_SE` (2) standard errors from none (4 lost probes). It names the lossiest
  place at the hop where its loss begins if the step into that hop is beyond noise; otherwise the first hop beyond
  noise of none, "at" if the step into it is beyond noise too, else "at or before hop N". `shared()` uses the same
  onset. A hop with no place is a row of its own (`PlaceRow.router`: "at", not "in"). Pass `reached`
  (`Monitor.reached_target`): when the destination never answered, the hop list ends at the last router and its
  loss isn't the destination's. The rows (and the webhook's `where`) keep the plain figures.
- **Headless prints events** (`print_events`, through an encoder that can't raise on a cp437 console). A target that
  stops (DNS down at boot) is restarted with back-off from 30 s to 5 min; the event cursor resets with it.
- **Elevation.** The elevated logon task (`launch.ps1 -InstallAutostart`) is retired (1.4.3): an unelevated program
  could steer it through HKCU's py-launcher state or settings.json (the 2026-11-05 review, M1/M2). `-Elevated` and the
  shortcuts resolve the real interpreter unelevated and run it with `-E -s` (not `-I`: that drops the script's folder
  from `sys.path`). An elevated window (`winplatform.is_elevated()`, root on POSIX too) takes no `log_path` from
  settings.json, but keeps what the file held (`_kept_log_path`, `_kept_target_logs`) and `_save_settings` writes
  it back wherever the session set none, unopened: saving the blanks wiped every saved path. Open: an elevated and
  an unelevated copy can still run side by side (mutex error 5, UIPI; M3).
- **The history writer keeps runs in memory.** `_write_loop` holds each run in progress as a `_Run` (its row id,
  address, route, open segment, end) and `settle()`s the file to it inside every transaction, so a run started,
  rerouted or ended while the file couldn't be written, or before a damaged file was replaced (`new_file()`), is
  written once it can be. A batch whose `BEGIN IMMEDIATE` fails is `held` whole and retried after `_RETRY_S`; one
  that fails later loses its probe and event rows, but `remember()` keeps its run items and tallies its probes,
  and `resync`/`verify()` read each run's open segment back. Minutes leave memory only after COMMIT (`flushed`),
  at most `_KEEP_MINUTES` of them. IMMEDIATE, not deferred: a batch reads before it writes (`revive()`, the stored
  routes), and a deferred transaction that turns into a writer fails at once if the other program wrote between.
  Only `_is_damage()` (SQLITE_CORRUPT, SQLITE_NOTADB) and, at open, `_wrong_shape()` set a file aside; a locked,
  read-only or full file is left alone and reopened on `_Backoff(*_REOPEN_S)`. At open, `_close_abandoned()` ends
  this program's (`gui` or `headless`) open runs where their record stops; `revive()` lets a copy that is still
  running reopen the runs a second copy of the same program closed that way.
- **An open segment isn't "until now".** The History reader (`investigate.segment_end()`) ends a segment with no
  `end` at the run's next segment, else the run's end, else `Reader.recorded_until()` (the last probe, else the end
  of the last summarized minute); only a run that recorded something within `_live_grace()` (`LIVE_S`, 150 s, or
  twice the interval plus a minute if that's longer) is on its route until now. `Recorder.save_now()` (from
  `_session_ending`, Tk's `WM_SAVE_YOURSELF`) writes the minute in progress without closing.
- **Context menus** are bound with `gui_widgets.bind_context_menu(widget, at_pointer, at_keyboard)`: Button-3, plus
  Button-2 and Control-click on aqua (untested, no Mac), and Shift+F10, `<App>` (Windows) and `<Menu>` (X11), each
  bound in a `try` because Tk rejects a keysym its platform hasn't got. The hop table also opens its menu on Return.
- **The mouse wheel** inside a `ScrollFrame` never steps a `TSpinbox` or `TCombobox`: `gui_widgets.guard_wheel()`
  wraps those classes' wheel bindings (they run before the page's own) in a check. Outside one they work as Tk made
  them.
- **The Add box** goes through `gui.target_from(text)`, which returns `(host, "")` or `("", reason)`: the host out
  of a URL or `host:port`, lower-cased; IPv6 and non-hosts refused under the box (`_add_problem`), and the reason
  never repeats the text (a pasted URL can hold a password). `_start` then matches an existing target
  case-insensitively.
- **Notifications are gathered.** `_update_tray` keeps each target's latest alert or clear in `_notes` for
  `NOTIFY_GATHER_S` (3 s) from the first and sends one notification from `gathered_note()`; the click opens the
  first target alerting. `Shell_NotifyIcon` keeps one click action, the newest notification's. Tests that want
  one notification per event set `app.NOTIFY_GATHER_S = 0`.

- **Tk objects die on the main thread.** A `tk.Variable` or `PhotoImage` garbage-collected on a worker thread calls
  into Tcl from there, which waits for the main loop (68 s per App in the suite). `tkthreads.install()` (first thing
  in `App.__init__`) queues such finalisers; `drain()` runs them on the main thread.
- **One copy at a time**: `SingleInstance` before Tk. `--self-test` and `--version` run before it, so a running copy
  never stops a build being tested. `--finish-update` runs before anything else.
- **Signed updates** (UniFi Stock Watcher's scheme): each release has `latest.json`, an Ed25519-signed payload of the
  version and the installer's and zip's size and SHA-256. `updater.check()` trusts it only under `update_key.py`'s
  public key; `download()` fetches from the version's own tag and deletes anything that doesn't hash; `apply()` runs
  Setup `/VERYSILENT /relaunch=1` (installed: `unins000.exe` beside the exe) or starts the staged copy with
  `--finish-update <dir> <pid>`, which waits, swaps program files in (`<name>.old` first, rolled back on failure,
  `portable.txt` never added to a non-portable copy) and starts `--updated`. The asset names, the manifest shape and
  the `vX.Y.Z` tag can never change: every installed copy reads them. A bad release is fixed by a higher one.
  `--updated` resumes the saved targets even with resume off. `cleanup_after_update()` removes only
  `PingerPlot-update-X.Y.Z` folders: `Path.glob` is case-insensitive on Windows and once deleted the update test's
  own folder.
- **The signing key** is `%USERPROFILE%\.pingerplot\update-signing-key.pem` (PKCS#8, what OpenSSL reads) on the
  maintainer's PC and the `UPDATE_SIGNING_KEY` secret; never in the repo. `packaging/signing.py` signs with
  `ed25519.py` (standard library; checked against RFC 8032 and `cryptography`). Lose it and installed copies need
  one manual install of a build with a new public key.

## Testing

- `tests/conftest.py` puts `tests/` on `sys.path` and imports `gui_harness` (which imports tkinter optionally: a
  skip raised while loading conftest is a collection error). The `app` fixture redirects `%APPDATA%` first, cancels
  the refresh timer and geo worker, and reports the ICMP backend available (its dialog would hang under xvfb).
  Every test gets a throwaway Documents (`settings.documents_dir` patched), so a probe log can't land in the real
  one.
- `tests/sim_network.py` is a pretend path (`SimPath`: routers by TTL, silent hops, seeded loss, an outage, a
  destination that answers any TTL from its distance on) and `Sim` runs the worker's own round against it with no
  sockets, threads or clock. Anything about outages, lossy paths or route length belongs in
  `tests/test_sim_outages.py`: "an hour at 30% loss" is a one-line test there.
- `tests/mock_router.py` stands in for the `SIO_RCVALL` capture socket with a loopback socket fed router-shaped ICMP
  errors, so the TCP/UDP round loops run their real `select()`/`recvfrom()` code.
- Live probes go to loopback only, plus one TTL-1 probe that accepts any answer. `test_ci_coverage_gate.py` fails the
  CI Linux jobs if the live POSIX tests would skip, so a green run means they ran against a real kernel.
- `test_packaging.py` enforces the workflow rules: no `${{ }}` inside `run:`, actions pinned by SHA with a version
  comment, only the publish job can write, only the sign job reads the release key (and installs nothing), only the
  authenticode job can sign in to Azure (and runs nothing from PyPI, never the program), only `pypi.yml`'s publish job
  holds PyPI's token (and runs nothing but the publish action) and it needs `release-ready` (`actions: read`, no
  write, no `uses:`: it checks out and installs nothing), the downloads are tested
  after they're signed, a `-signtest` tag publishes nothing, checkouts without credentials, the build lock hashed,
  the updater and the build agree on asset names.
- GUI tests that need worker threads drain `app._ui_jobs` themselves (`tests/test_gui_updates.py`).
- CI's `package` job builds the installer and zip on every push and runs the three PowerShell tests against them.
  The `linux-app` job runs `main.py --self-test` under Xvfb, a headless probe, `pipx install .`,
  `desktop-file-validate` on the entries, and uploads the demo's Linux pictures (an artifact: viewing it needs a
  signed-in download, so ask first).
- Install kinds: `source` (main.py beside the package), `pip`, `installed`, `portable`, `folder`. Only `source`
  never checks for updates by itself.

## Releasing

1. Bump `__version__` in `pingerplot/__init__.py` and `version` in `pyproject.toml`; write the CHANGELOG entry and
   `release-notes/vX.Y.Z.md` (the release text).
2. `python -m pytest`, commit, push `main`, wait for CI (including the `package` job).
3. `git tag -a vX.Y.Z -m "PingerPlot X.Y.Z"` and `git push origin vX.Y.Z`.

`release.yml`, five jobs:
- `windows` (read-only, no secrets): checks the tag and the version, installs the hash-pinned build lock, runs the
  suite, freezes the program folder (`build_windows.py --program`), smoke-tests the GUI (`--version`) and uploads the
  folder.
- `authenticode`: code-signs both exes as James Cupps through Azure Artifact Signing (Slate's account `SlateAccount`,
  profile `Slate`; `packaging/authenticode.ps1`), then makes the zip and the installer around them
  (`build_windows.py --package --sign`; Inno Setup's SignTool signs the uninstaller and Setup.exe). It runs in the
  `release` environment (v* tags only) with `id-token: write`: `azure/login` trades GitHub's OIDC token for an Azure
  sign-in, so nothing secret is stored; the `AZURE_CLIENT_ID`/`AZURE_TENANT_ID`/`AZURE_SUBSCRIPTION_ID` secrets name
  the app registration ("Slate signing"), whose federated credential trusts
  `repo:jamesccupps/PingerPlot:environment:release` (this repo sends the classic subject format; checked 2026-11-09).
  Nothing from PyPI runs there and the program is never run. Four signatures a release.
- `verify` (read-only): `test_portable.ps1`, `test_installer.ps1` (both with `-Publisher 'CN=James Cupps, O=James
  Cupps'`: every exe, the installed uninstaller too, signed and timestamped) and `test_update.ps1`, on the signed files.
- `sign`: holds `UPDATE_SIGNING_KEY`, installs nothing, signs `latest.json` with the runner's `python3 -I` and verifies
  it against the app's public key. It runs in the `update-signing` environment (v* tags only), whose secret the key
  is; there's no repository-level copy (moved 2026-11-16). Not the `release` environment: only `authenticode` may
  hold Azure's trust.
- `publish` (the only one with `contents: write`, running only SHA-pinned actions and `gh`): creates the release from
  `release-notes/<tag>.md` and uploads the files, `latest.json` last.

A tag `vX.Y.Z-signtest.N` (X.Y.Z = the version in the source) runs the first three and publishes nothing: for trying
a signing change. Delete the tag afterwards (`git push origin :refs/tags/<tag>`). The signature check's results are
annotations (`::notice title=Signature::`), readable without signing in through the check-runs API.
`pypi.yml` publishes the package to PyPI as `pingerplot` for the same tag (not a `-signtest` one): Trusted Publishing
from the `pypi` environment, no token stored, the build tools hash-pinned in `packaging/requirements-pypi.txt`. It
refuses a tag that isn't the version in `pyproject.toml`. Its `release-ready` job waits for `release.yml`'s run for
the same tag (the Actions API, this run's read-only token; up to 10 minutes for the run to appear, about 85 for it to
finish) and fails unless it succeeded, so PyPI never gets a version the release page hasn't (1.7.1 did). PyPI never
takes the same version twice, so a bad upload is fixed with a new version. Dispatching it by hand with a tag
publishes that release, after the same check.
Dependabot proposes newer action pins and lock entries monthly; check each lock hash against PyPI's published
digests before taking it.

### Scoop and winget read the release files

`bucket/pingerplot.json` in [jamesccupps/scoop-bucket](https://github.com/jamesccupps/scoop-bucket) updates itself
from each GitHub release (checked every 4 hours), so a release needs no Scoop work as long as these hold:
- Tag releases `vX.Y.Z` and publish them as the latest release, not a pre-release (`publish` does; a `-signtest` tag
  publishes nothing).
- Keep the release file names and the zip's layout unchanged. The bucket downloads `PingerPlot-win64.zip`, takes its
  `PingerPlot\` folder, makes a shortcut to `PingerPlot\PingerPlot.exe`, shims `PingerPlot\pingerplot-headless.exe`
  and deletes `portable.txt` (so a Scoop copy is install kind `folder`, with its settings in `%APPDATA%`).
- Keep publishing `SHA256SUMS.txt` beside them: the bucket takes the zip's hash from it.
- Sign files before publishing (`authenticode` runs before `verify` and `publish`). Never replace a file on a release
  that's already out: Scoop and winget have recorded its hash. Fix a bad file with a new version. `publish` enforces
  it: a file already on the release with the same digest is skipped (re-running `publish` after a partial upload is
  safe), one with a different digest stops the job before anything is uploaded. A rebuild of a published tag always
  differs (new signature timestamps), so re-running the whole workflow for one fails there by design.
- If a file name or the zip layout must change, update `bucket/pingerplot.json` in jamesccupps/scoop-bucket in the
  same change.

## Working on this repo from Claude Code

- The repository's description, topics, the Pages source (GitHub Actions) and the social preview
  (`site/images/social-preview.png`) are set by hand in Settings.
- **`site/privacy/`** (2026-12-31) is the privacy policy, the `PrivacyUrl` in the winget manifest (a winget moderator
  asked for one, policy 1.5.1): never move it. It says what the app connects to and what each request carries, what a
  webhook alert carries and how its address is stored, each data file and how long it lasts, and the site's
  analytics. A change to any of those changes the page and its date in the same commit.
- `gh` isn't installed. Read GitHub through the public API (`curl https://api.github.com/repos/jamesccupps/PingerPlot/...`);
  Actions job logs need a signed-in browser, so make CI failures visible through test results instead.
- The repository's About text, topics and settings are edited in the built-in browser pane, where the user has signed
  in. Never enter credentials or secrets there.
- The Bash tool has collapsed `\\` to `\` inside heredocs: write files with backslashes through Write/Edit.
- `core.autocrlf` is on, so `.txt` files have CRLF in the working copy (`.py`/`.md`/`.yml` are LF by
  `.gitattributes`); scripts that edit them must keep the line endings they found.
