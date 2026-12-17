# Changelog

All notable changes to PingerPlot are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [1.9.0] — 2026-12-17

IPv6, experimental; hops your targets share probed once; a History report
to attach to a ticket, and History that loads a year in under a second; TCP
probes that tell loss from latency.

### Added

- **IPv6, experimental.** A target can be an IPv6 address, or a name probed
  over IPv6. ICMP traces every hop: on Windows through the IP Helper API's
  IPv6 calls, with no administrator rights; on Linux and macOS through
  unprivileged ICMPv6 sockets (the same `ping_group_range` setting). TCP
  checks the destination only. The Add box takes an IPv6 address bare, in
  brackets with a port, or in a web address. Tested live against `::1` only: a
  real multi-hop IPv6 path hasn't been checked yet, and each run over IPv6
  says so in Events.
- **IP version**, a per-target setting (Settings → Probing; `ip_version` in the
  headless config): Auto, IPv4 or IPv6. Auto probes the address this computer
  would try first for the name. An address typed as the target is probed as
  typed.
- **Hops your targets share are probed once.** Most targets go out through the
  same first routers (your gateway, your ISP's), and each target probed them
  itself every round. With 25 targets that is 25 probes a round to a gateway
  that may answer only a few a second, so hop 1 showed loss on every target
  that was only the gateway declining to answer. Now, within the window or one
  headless runner, a hop that targets reach the same way, with the same probe
  settings, is probed once a round for all of them. Each target still probes
  those hops itself, taking turns: once every 10 rounds, or once every 25 when
  25 targets share them, so the gateway gets about one such check a round in
  all. In a simulation of 25 targets with 4 routers in common, the gateway gets
  about 47 probes a minute instead of 600; a gateway answering 1 time-exceeded
  a second goes from 90% loss at hop 1 to about 26% (4% with the targets'
  rounds in step), 2 a second from 79% to about 1%, 4 a second to none. ICMP
  only. On by default; Settings → Probing → **Probe shared hops once**
  (`share_hops` in a headless config) turns it off. A hop's Details say when its
  probe is shared, and with how many targets.
- **A report on a History range**: Export… → "Report on this range (HTML)…"
  saves one self-contained HTML file to attach to a ticket. It has the target
  and range, a summary (probes sent and lost, average, best, worst, the
  destination's 95th percentile for ranges up to 6 hours that the probes still
  cover, how much of the range was monitored), where the trouble was, the
  chart, the routes and when each was in use, the hops and the events. Nothing
  in it is fetched from anywhere, and it prints on a light page.
- **Where the trouble was** for any History range, in the same words as the
  live Map.
- **A best-to-worst band** behind the History chart's latency line, so a spike
  inside a long bucket is no longer averaged away.
- **Time nothing was monitoring** is shaded on the History chart (between
  runs, before the first, after the last), and the line no longer joins across
  it.
- **Hourly summaries**: a new table rolled up from the minute summaries, kept
  10 years by default (Settings → Recording, "Keep hourly summaries for
  (days)"; `hour_days` in a headless config). A history from 1.8 or earlier is
  rolled up once, in the background, and a 1.8 copy sharing the file keeps
  recording into it.

### Fixed

- **A name with both kinds of address was measured over IPv4 while this
  computer used IPv6.** Names were looked up for IPv4 only, and Windows prefers
  IPv6 when it has it, so the traffic you were diagnosing could take a path
  PingerPlot never measured.
- **On Linux and macOS, "administratively prohibited" read as "host
  unreachable".** A firewall's refusal now says what it is.
- **In TCP mode, path loss read as latency.** Windows resends an unanswered
  SYN after about a second, and a handshake that completed on the resend was
  timed from the first: lost probes showed as samples of about 1,000 ms. On
  Windows each TCP probe is now one SYN, answered or not; on Linux, which
  can't be told to send only one, a handshake that needed a resent SYN counts
  as lost.
- **"Where the trouble was" named the old route's router** for loss that came
  with a reroute. A hop answered by several routers in different places is now
  "the 2 routers at hop N".
- **The History CSV export and Save session could be led through a planted
  link** in a copy running as administrator. Both are now written like the
  other files such a copy writes, refusing links and junctions.
- **The window and the headless runner starting together on a new history
  file** could leave one of them recording nothing for 20 seconds, and what it
  measured in that time was lost. It now waits for the other to finish setting
  the file up.
- **Closing the window while the headless runner was busy with the history
  could lose the last minutes recorded.** It now waits for them, up to 15
  seconds.

### Changed

- **Full TCP and UDP traces stay on IPv4.** Their capture is IPv4's. An IPv6
  target in those modes is refused with the reason; a name set to Auto that
  also has an IPv4 address is probed there, and Events says so.
- **Tables, reports and file names make room for IPv6 addresses**, up to 39
  characters; IPv4 output is unchanged.
- **TCP mode keeps the reply timeout you set.** It was raised to at least
  3000 ms because Windows took about 2 s to report a closed port, so a round
  with a silent hop took 3 s and "probe every 1 s" ran every 3 s. With one SYN
  per probe a closed port is reported when the refusal arrives (0.1 ms on
  loopback, from 2,053 ms). The 3 s minimum is kept only on a Windows where
  that isn't possible.
- **History ranges of 25 days or more are read from the hourly summaries.** On
  a synthetic year of 3 targets, "Last year" loads in 0.6 s instead of 37 s and
  "Last 30 days" in 0.05 s instead of 2.6 s. Their chart points are whole hours,
  and Routes credits each hour to the route in use at its middle.
- **The size limit no longer reads whole tables** to find what to trim: 1.5 s a
  table on a 2 GB file, now a lookup.

## [1.8.0] — 2026-12-16

What PingerPlot does when a destination stops answering, gets lossy or was
never answering. A review on 2026-12-16 ran the engine against simulated
outages, which the tests never had, and these are what it found. The same
review then went through where the trouble is, router locations and lookups,
the history file and the window, and the rest of this list comes from that.

### Added

- **Copy report**, first in the ⋯ menu: the selected target as plain text for
  a ticket to your ISP. When it was taken and what the numbers cover, the hop
  table, whether the destination answers, and where the trouble is, as the
  Map says it.
- **Webhook formats**: ntfy, Slack, Microsoft Teams and Discord as well as
  generic JSON, a **Send test** button that says whether it was delivered, and
  an optional "still alerting" reminder every so many minutes. Teams gets an
  Adaptive Card, which the newer Workflows webhooks need; it hasn't been tried
  against a real Teams.
- **When this computer loses its network** (sleep, a Wi-Fi drop), each target
  logs one "network is down" warning and holds its alerts until the path
  answers again, instead of reporting loss and alerting on every target.
  Those rounds are kept in the probe log but not in the statistics or the
  history.
- **Median and 95th percentile** for every hop, in the Hops table, the CSV
  export (as two new columns at the end of each row) and headless reports.
- **A target that doesn't answer pings offers TCP port 443** instead, in one
  click.
- **A label for a target** ("Front office router"), set in Edit settings and
  shown on its card above the address.
- **Alerting targets move to the top** of the target list until they clear
  (Settings → App, on by default).
- **Start all, and a Stop all that can be undone.** Nothing started targets
  together, so a slip onto Stop all with 25 targets meant 25 Starts, one card
  menu at a time. Start all, beside Stop all above the target list and in the
  tray menu, starts exactly what Stop all stopped, each with its own
  settings, the paused ones paused again; targets that were already stopped
  stay stopped. With nothing of Stop all's to put back, it starts every
  stopped target. Each button shows only while it has something to do, and
  each keeps its own place, so a double-click on Stop all can't start
  everything again.
- **An event in full, and Copy.** The Events list shows one line per event,
  cut off at the column's edge, and an alert's "where the trouble is" was
  the part cut off. The selected event is now shown whole under the list,
  with its date and time. Ctrl+C, or Copy in its menu (a right-click, the
  Menu key or Shift+F10), copies the selected events, a line each: date and
  time, type and text, tab-separated like the hop table's Copy row.
- **What time the live views cover.** A hop keeps its last 600 probes: once
  it has them, "Sent" stands still and loss, average and jitter cover only
  the most recent 25 minutes or so at the defaults, and nothing said so. The
  header now says "(the last 25 min)" after the probe count. The graph's axis
  gives the clock time at each end and the length between ("11:35",
  "25 min", "12:00"), with the day when it isn't today, where it read
  "← 1500s · now →" even for a stopped target or a saved session. The
  Timeline's caption reads "11:35 to 12:00 (25 min)", and an event from
  another day shows its day in Events.

### Fixed

- **History called the last router "the destination" for a host that never
  answered.** Its loss and latency were reported as the destination's, and
  the first trace's one-probe rows (out to hop 30, 100% lost) showed as extra
  hops. A hop is the destination now only where the target's own address
  answered; otherwise the page says "last hop that answers".
- **Clear history in the window fed the headless runner's measurements to a
  new target** when both ran on one PC: the new target reused the cleared
  run's number. Runs in progress now survive a Clear, from either program.
- **Each router's jitter in History is its own.** At a hop that takes turns
  between two routers, each showed the difference between the two.
- **A clock that jumped far ahead made the hourly clean-up delete the
  history**, all of it for a jump of a year. The clean-up by age now waits
  until the clock agrees with the time that has really passed.

- **The loss alert cleared itself during a long outage.** After 600 lost
  probes in a row (25 to 30 minutes at the defaults) PingerPlot logged
  "Cleared", sent the clear webhook and showed no alert, with the target
  still down. The MOS alert did the same.
- **A target that was down when it started was never seen to come back.** The
  rounds went only as far as the last router that answered the first trace.
  It is now looked for past that router, less and less often, and an
  information line says when it answers.
- **Lossy spells and recoveries were reported as route changes.** A probe from
  past the destination that got through "found" it farther away: "Route
  lengthened", the alert cleared as "route changed", a route written to the
  history, then "Route shortened" and the alert again. 28 times an hour at 30%
  loss on a route that never changed. The route is now lengthened only when a
  router answers where the destination did, or after three searches in a row
  agree.
- **A down target sent about 2.5 times the probes**, searching past the
  destination on every round. The searches now thin out: after 3 missed
  rounds, 6, 12, 24, 48, then every 48.
- **A router's "destination unreachable" was taken for the hop's router.** The
  destination's row took the router's address, "Route changed" was logged, and
  the loss alert waited for a whole new window (round 20, not round 4). A
  first trace through such a router listed it at every hop to the maximum. In
  TCP and UDP modes a firewall refusing to forward showed at every deeper hop
  with 0% loss. The reply is now a lost probe, and Events names the router
  that sent it.
- **In TCP mode a closed port read as "reached, 2,030 ms".** The 2 seconds are
  how long Windows takes to report a refused connection, and were recorded as
  a round trip: "the service is down, the box is fine" showed 0% loss, a
  2-second latency and a latency alert. A refusal is now a failed check from a
  host that answers: a lost probe, a line in Events when the port closes and
  when it opens again, and "port 443 is closed" in the loss alert. A port
  that is closed from the start alerts too.
- **TCP and UDP modes kept using an address the computer no longer had.** This
  computer's own address was read once, when a target started. After a laptop
  moved from Wi-Fi to a dock, or a VPN came up, every round took one reply
  timeout per hop instead of one in all, the routers read 100% loss, and
  nothing said why. The address is now asked for every round, and a change is
  a line in Events. An address you chose yourself is never replaced.
- **Routers' names went missing and were looked up over and over.** A hop
  that takes turns between two routers looked its name up again every round,
  and showed none most of the time; a lookup that failed once (DNS not up yet)
  was "no name" for good; targets sharing their first hops each looked them
  up separately. Names are now remembered for a day across all targets, and a
  failed lookup is asked again after ten minutes.
- **Probe times were up to a reply timeout late.** Every hop of a round was
  stamped when the round's results were all in, not when it was sent: 1
  second late in ICMP whenever a hop is silent, 3 in TCP, in the samples, the
  probe CSV and the history. They carry the send time now.
- **The headless runner could fail to start, or stop, without a trace.** Run
  by Task Scheduler, a typo in the config or a wrong path to it ended the run
  with nothing written anywhere, and targets skipped for a bad option were
  counted as started. Both go to `headless-error.log` now. One line of output
  that couldn't be written (a full disk, a closed pipe) ended every monitor;
  it is skipped instead. The README's Task Scheduler recipe now says to clear
  "Stop the task if it runs longer than 3 days".
- **A dead destination looked healthy in the window.** A target that never
  answers got a green card and "Destination: 0% loss", both taken from the
  last router that did answer. It now has a gray ring, "No reply from the
  destination", and a line naming the last hop that answers.
- **The window never retried a target that couldn't start.** Started by
  Windows before the network was up, every target stopped ("Cannot resolve",
  "No route", "No reply") and stayed stopped. Each now tries again after 30
  seconds, doubling to 5 minutes, and its card says why it is waiting.
- **The graph, timeline and map ran one round behind the hop table**, and
  stayed a sample short for as long as a target was paused.
- **Where the trouble is was named from a handful of probes.** Three rounds
  in, one lost probe read "Loss reaching the destination starts in Chicago
  (hop 3, 33%)", and with 3% really lost from hop 3 on, 100 probes a hop
  named a later hop more than half the time. The same sentence goes into
  alert events and webhooks. Nothing is said now until every hop that
  answers has 20 probes ("Where the trouble is shows after 20 probes at
  every hop (3 so far)"; an alert leaves the sentence out). Loss is called
  only when the destination's is at least 1% and more than chance would give
  (from none, that takes four lost probes). When the probes can't pin the
  hop down, the verdict says how far they go: "Loss reaching the destination
  (7%) starts at or before hop 6 (Dallas)". The hop named is the one where
  the place's loss begins, no longer the place's first hop, and "the same
  router is where loss starts for N of your targets" waits for the same
  evidence. The table and the webhook's `where` list keep the plain figures.
  The cost: a real 3% loss is named after about 150 probes, and a hop newly
  added to the path quiets the verdict for 20 rounds.
- **Loss starting at your own router read as "Nothing on the path stands
  out."** Routers with no place, the ones nearest you (your router, the
  ISP's first hop, on private or carrier-NAT addresses), were left out of the
  Map's table. Each is now a row of its own, under its name or address, and
  the verdict names it: "Loss reaching the destination starts at
  192.168.1.1 (hop 1, 8%)". Delay added on the way into one is reported too.
  A router is "at" and a place "in", in the alert text as well.
- **A destination that never answers got a loss verdict.** The last router
  that answered stood in for it, so that router's rate-limited replies read
  as the destination's loss: "Loss reaching the destination starts in
  Dallas, US (hop 11, 40%)". The verdict now reads "The destination doesn't
  answer, so where loss starts can't be told", with no loss in the table and
  none counted toward loss that several targets share.
- **A router's name could put it where it can't be.** Only the IP database's
  answer was checked against the round trips. A router answering in 1 ms,
  named `sto1.dc.example.net`, on a path that goes on through Boston and New
  York, was drawn in Stockholm, and the verdict blamed Stockholm; `den`,
  `mad`, `sea`, `pit`, `hel` and `mil` turn up in names the same way. A place
  read from a name now gets the same check: ruled out, it's left off the map
  and the tables, Details says why under "Where, from its name", and the
  database's answer is used if it passes. Alert text, which read places from
  names with no check, is checked against its own path the same way.
- **Router lookups used up the day without an answer, or stopped for good.**
  Offline, or with ipwho.is blocked, every failed lookup was tried again a
  minute later and counted toward the 500 a day: a 15-hop target used the
  day up in 33 minutes, and the Map said "500 lookups today" with none
  answered. A reply that wasn't the service's answer (a message about its
  allowance, a web filter's block page) was kept as "no location" for 30
  days. And switching **Look up where routers are** off and on, or opening
  the Map, within 6 seconds of a lookup stopped lookups until PingerPlot was
  restarted. Now only a request that got a reply counts toward the day. After
  five failed lookups in a row everything waits a minute, doubling to an
  hour, until one is answered, and the Map says why ("lookups paused: can't
  reach the lookup service; trying again in 4 min"). A reply that isn't an
  answer is kept as nothing, and its address is asked again after an hour; a
  wrong "no location" kept by an older version ages out within 30 days. The
  cost: a request that timed out may have reached the service and isn't
  counted, so 500 a day is 500 replies, not 500 requests sent.
- **With "Look up where routers are" off, routers were still looked up.**
  From the first look at the Map, lookups ran in every view and in the tray,
  hop Details queued every router seen at its hop, and addresses queued
  while the setting was on went out at the next Map visit. With the setting
  off, lookups now run only while the Map is on screen (not with the window
  minimized or in the tray), what's still waiting when it isn't is dropped,
  switching the setting off drops what was waiting, and Details asks about
  nothing. A lookup already sent when you leave the Map still completes.
- **`settings.json` and `lookups.json` could be written through a link.**
  Each is written to a temp file and renamed into place, and the temp file
  was opened by name, following a link that any program running as you can
  put there: PingerPlot run as administrator then wrote the settings
  wherever it pointed, and the rename left `settings.json` itself a link. A
  link or junction there is now refused (nothing is written, and `error.log`
  says so once), and the temp file is made new each time.
  `lookups.json.tmp` is now readable by its owner only, as
  `settings.json.tmp` was. A settings folder that is itself a link is still
  accepted.
- **A run that nothing ended stayed "on its route until now".** After a
  Windows restart with PingerPlot in the tray, a crash, or Task Scheduler
  ending the headless runner, the History page credited the old route with
  time and loss it never had (a route unused for five hours showed as 50% of
  the last four, with the new route's latency and loss), until Clear
  history. A failed write did the same to a run still going. A route now
  ends where its run's record stops, only a run that recorded something in
  the last few minutes is on its route until now, and each program ends the
  runs it left open the next time it starts. When Windows ends the session,
  the window also writes the minute in progress.
- **A history file that couldn't be written was taken for a damaged one.**
  Read-only, a healthy history was renamed `history.sqlite3.damaged-…` and an
  empty one started, so the History page showed nothing of what had been
  recorded. Locked by the other program for over 10 seconds, the rename
  failed, the message still said a new one was started, and recording
  stayed off until the next start. Only a file SQLite calls malformed or not
  a database is set aside now. A read-only or locked file, a full disk or a
  disk error leaves the file as it is and says which; PingerPlot tries again
  after 20 seconds, then less often up to every 5 minutes, and says "History
  recording is on again".
- **A failed history write lost runs, route changes and minutes.** With the
  file locked for over 10 seconds or the disk full, the whole batch was
  dropped: a target that started in it lost its run and every later probe of
  it, a run that ended in it stayed open, a route change in it was never
  recorded, and a minute's summary was gone. After a damaged file was
  replaced, running targets weren't recorded in the new one at all. Now a
  write that can't start is kept whole and tried again a second later, and
  one that fails partway loses only its probes' and events' rows: its runs,
  route changes, ends, router names and minute summaries (up to an hour of
  them) are written once writing works. Targets running when the file
  opens, or when a damaged one is replaced, are recorded from then.
- **The History chart drew time with nothing recorded.** For a target
  monitored two half-hours of a 24-hour range, 3 minutes of loss drew as a
  bar 71 minutes wide and the latency line ran straight across the 18 hours
  between. A loss bar is now as wide as its own time, the line breaks where
  nothing was recorded, and a lone point is a dot.
- **The mouse wheel changed settings.** Scrolling down Settings or Edit
  settings with the pointer passing over a number box or drop-down stepped
  it: "Probe every" from 2.5 to 2.0, "Probe type" from ICMP to TCP, the
  theme, each saved a second later. There the wheel now only scrolls the
  page.
- **A stopped or paused target kept its last status line.** After Stop, the
  line under its name still read "Monitoring example.net [192.0.2.1] via
  ICMP"; a target stopped while paused kept "Paused" and a grayed Resume
  button; for up to an interval after Pause or Resume the line said the
  opposite. It now says "Stopped", or "Paused · ICMP · every 2.5 s · 12
  hops", at once; a target that stopped itself still says why. With every
  running target paused, the header says "Paused" and the tray tip ends
  "paused", not "Stopped" and "not monitoring".
- **Saved probe-log paths were blanked by a session as administrator.** An
  elevated window takes no log path from `settings.json`, but its next save
  wrote those blanks over the file: after one Restart as administrator, no
  target logged again until each path was typed back in. The elevated window
  now writes back the paths the file held, without opening them; a path set
  in that session is the one saved. The cost: from an elevated window,
  logging can't be turned off for good; an empty box there means "not used
  this session".
- **The Add box started a target named whatever it held.** A pasted
  `https://example.net/` or `example.net:443` became a card that said "Cannot
  resolve", `Example.net` beside `example.net` probed the same host twice, an
  empty box opened a message box, and each typo stayed in History's target
  list for up to a year. The host is now taken out of what's typed: out of a
  URL, without a port, path or spaces, in lower case. A name already in the
  list selects its card and says so (and starts it, if it was stopped). An
  empty box, text that can't be a host and an IPv6 address are refused in
  red under the box, with the reason; the reason never repeats the text, as
  a pasted URL can hold a password.
- **A hop's Details… and Copy had no keyboard path**, and on a Mac with Tk
  8.6 no path at all (the right button there is Button-2). Return, the Menu
  key and Shift+F10 now open the selected hop's menu under its row, and on a
  Mac the right button and Control-click do too (untested on a Mac).
- **The Timeline's newest values sat on the slowest hops' lines.** Every
  strip shares one scale, so the slowest hops' lines run along the top of
  their strips, through the value in the corner: the values being read were
  the ones that couldn't be. Each now sits to the right of its strip.
- A route that got shorter only because the first trace had overshot (a probe
  to the destination was lost while its distance was measured) is an
  information line now, not a "Route shortened" event.

### Changed

- **A new target starts monitoring much sooner when hops don't answer**: the
  first trace probes eight hops at a time. A target that filters pings took
  20 to 30 seconds to start, up to 90 in TCP mode.
- **The History page keeps your place.** Its tables update in place every 30
  seconds instead of being rebuilt, so the selection, scroll position and
  collapsed hops stay; a slow load is never thrown away by the next one; it
  stops refreshing while PingerPlot is in the tray; and it says when it's
  loading. Routes for a long range where the path flips back and forth load
  in a fraction of a second, where 30 days took 9.
- **The headless runner keeps history as long as the window's Settings say**,
  for anything its own config's `recording` object doesn't set. Each used to
  apply its own, so a runner with no `recording` deleted probes the window was
  set to keep for 90 days.
- **The size limit trims the oldest of whichever kind takes the most room**,
  and says so: once a session in Events, and in Settings → Recording, which
  now shows how far back probes and summaries really go. Probes went first
  until none were left (at 25 targets, a hundredth of a day of them after
  three weeks, while summaries filled the space).
- **The same words in every table**: Address, Hostname and Location, as in the
  Hops table, in History, hop Details and the Map's list. Edit settings says a
  restart starts the live view over while History keeps what was recorded, and
  changing only a target's label no longer restarts it.
- **An alert clears once the path has stayed healthy**, not at the first good
  window: two alert windows' worth of rounds on the good side (at most 60).
  Until then the banner shows the live value marked "(recovering)". A path
  sitting at its threshold was an alert every minute or so, each with its
  sound, notification and webhook: 48 an hour at a true 20% loss against a
  20% threshold, about 3 now. The cost is a later "recovered": about 2
  minutes 20 seconds after the path is clean at the defaults, where it took
  about 45 seconds.
- **A name that moves is followed when its address stops answering**, or when
  it has been missing from every lookup for an hour, not at the first lookup
  without it. Big services answer with a few addresses out of a larger pool,
  a different few each time, and each "move" started the target over: every
  6 to 9 minutes for names like `outlook.office365.com` and `github.com`.
  Events says once that the name now resolves elsewhere. A service that moves
  by DNS while its old address still answers pings is followed an hour later
  than it was.
- **Alerts that come together share one notification.** Each alert and
  all-clear was a notification of its own: an ISP fault with 25 targets was
  25, and since the tray keeps only the newest one's click, a click on any of
  them opened the 25th target. They are now held for three seconds from the
  first and sent as one. One target reads as before; several are counted and
  named, as many as fit ("25 targets alerting"; "3 alerting, 2 back to
  normal"), and a click opens the first target alerting. The cost: every
  alert notification arrives up to three seconds later. Two notifications
  minutes apart still share the tray's one click (a Windows limit).
- **Remove asks first.** A slip onto Remove in a card's menu dropped the
  target and its own settings at once. **Remove…** now asks; what the target
  recorded stays in History. Closing a saved session's card doesn't ask.
- **A probe log named without a folder goes in `Documents\PingerPlot`.** It
  was opened as typed, so `probe.csv` landed wherever PingerPlot was started
  from: the install folder from the Start menu, another folder when Windows
  started it at sign-in. A name or relative path now goes in `PingerPlot` in
  your Documents folder (wherever Windows has moved it; the XDG documents
  folder on Linux), made on first use. A portable copy, and a
  `PINGERPLOT_DATA_DIR` run, use `logs` beside their settings. A full path is
  used as typed, and a relative path saved by an older version is resolved
  the same way. The full path of each target's file shows under the box.
  The costs: logs already written beside the program stay there, and new
  rows go to the new file; and Documents is often synced by OneDrive, which
  then uploads a file that grows all day (a full path elsewhere avoids
  that). The headless runner still puts relative paths beside its config.
- **PyPI gets a version only once its Windows release has succeeded.** The
  PyPI and release workflows ran side by side, so 1.7.1 went to PyPI while
  its Windows build failed its update test. The PyPI workflow now waits for
  the release workflow's run for the same tag and publishes only if it
  succeeded.

## [1.7.2] — 2026-12-01

The Windows release of 1.7.1's fixes, and an update fix for copies started
through a junction, as Scoop starts them.

### Fixed

- **A copy started through a junction refused its own update**, saying
  PingerPlot.exe was running from its folder and couldn't be replaced. Scoop
  starts PingerPlot through its `current` junction, and an 8.3 short name or a
  subst drive differ the same way. The check added in 1.7.0 compared this
  copy's path unresolved with the program folder resolved, so the copy found
  its own exe running. Copies on 1.7.0 still run the old check: a Scoop copy
  updates with `scoop update pingerplot`.

## [1.7.1] — 2026-12-01

Two start-up messages that blamed the wrong thing. Published to PyPI only:
the Windows build stopped at the release's update test, whose harness ran the
1.7.0 updater in a way the app never does (not a fault in the app), so 1.7.2
is the first Windows release with these fixes.

### Fixed

- A target started while the computer had no route to it (cable out, Wi-Fi
  down, or signed in before the network was up) now stops saying there is no
  route. A TCP or UDP target said it needed Administrator, and offered to
  restart elevated, even in a copy already running as administrator; an ICMP
  target said the destination might block ICMP.
- A source address of `0.0.0.0` is refused at start, with a note to leave the
  field blank instead. It stands for any address, so it pinned no interface,
  and a TCP or UDP target given it said it needed Administrator. In ICMP mode
  it had worked as if the field were blank.

## [1.7.0] — 2026-11-20

An error log, alerts that say where the trouble is, trouble several targets
share, keyboard access, a TCP/UDP capture that leaves the network card out of
promiscuous mode, one copy at a time on Linux, and releases on PyPI.

### Added

- Releases go to PyPI as `pingerplot` (`pipx install pingerplot`), published by
  `.github/workflows/pypi.yml` through Trusted Publishing. `pyproject.toml` now
  gives the license as an SPDX expression (`MIT`), the form setuptools requires
  from February 2027.
- **An error log.** The installed app has no console, so an error in the
  window or a background thread, and the warnings from updates, the tray icon
  and Start with Windows, went nowhere: a copy that quit early or stopped
  recording left no trace. They now go to `error.log` in the settings folder
  (the headless runner's to `headless-error.log`), with when PingerPlot
  started, resumed its targets and quit, and why. It stays under 512 KB, cuts
  every web address to its host (a webhook's secret is its path), and, run as
  administrator, won't write through a link.
- **Alerts say where the trouble is.** An alert's Events entry, and the
  webhook, carry the Map's verdict ("Loss reaching the destination starts in
  Chicago, US (hop 7, 12%)"), and the webhook payload has the places as data
  in a new `where` list. Routers are placed by name, so the headless runner
  says it too.
- **Trouble several targets share.** When loss reaching the destination
  starts at the same router on more than one target's path, the Map's
  verdict says so ("The same router (hop 2, …) is where loss starts for 3 of
  your 8 targets"): it's that router or something before it, often your own
  side, not the destinations. Loss only; several paths gaining delay at one
  router is usually an ocean.
- **The keyboard reaches everything.** The tabs (Targets, History, Settings;
  Hops, Timeline, Map, Events; and the History page's) take the focus, Return
  or Space chooses one, and Left and Right move along. The target list works
  like a list box: Tab reaches the selected target, Up and Down change it, and
  the Menu key opens its menu. Ctrl+1 to Ctrl+4 open the four views and
  Ctrl+, opens Settings. Buttons, checkboxes, switches and tabs show a focus
  ring (the custom layouts had dropped it), and the update bar's buttons are
  reachable.

### Fixed

- **On Linux, a second launch started a second PingerPlot**: started at
  sign-in and then from the menu, it probed every target twice and both
  copies wrote the same settings. Linux and macOS now hold a lock in the
  settings folder, as Windows always has, and a second launch shows the
  first copy's window and quits.
- **An update while the headless runner ran from PingerPlot's folder** (a
  Task Scheduler task) couldn't replace its files, which Windows locks while
  a program runs: the installer failed after the window had already quit,
  and nothing was left running. The window now checks first and, if a
  PingerPlot program is running from its folder, whatever account or
  elevation it runs with, says to stop it and keeps running.
- **Light corners on disabled buttons** (Pause, Stop and Edit settings with
  no target selected), and on any button hovered or pressed: the theme
  showed clam's grey behind the buttons' rounded corners in those states.

### Changed

- **Full TCP/UDP traceroute no longer puts the network card in promiscuous
  mode.** Its capture socket used the full receive-all mode, which switches
  the card in and out of promiscuous mode every round, about 30 times a
  trace, something security software can flag. It now uses the IP-level
  mode, which sees only what's addressed to this computer, and an ICMP error
  counts only if it was addressed to the address the probes leave from. A
  Windows that refuses the IP-level mode gets the old one, and the error log
  says so.

## [1.6.0] — 2026-11-17

Where routers are, and where the trouble is, checked against real paths: the
IP database's impossible answers are left out, and the "where the trouble
is" verdicts no longer blame places for delay or loss that never reach the
destination.

### Fixed

- **Router names it couldn't read** left the IP database to place them, which
  often puts a carrier's routers at its registered address. Names that write
  the whole CLLI code (`ae1-chcgilcpj91`: Chicago) and the metro codes YMQ
  (Montreal), YQB (Quebec City), YTO (Toronto), DSM (Des Moines) and CYS
  (Cheyenne) are now read.
- **The IP database's impossible answers were shown as fact**: an anycast
  1.1.1.1 answering in 3 ms "in Brisbane", a public resolver in San Jose and
  a Microsoft front end in Redmond (their registered addresses), a carrier
  router in Denver one hop after New York at the same round trip. A reply
  can't come from farther away than light in fiber travels in half its round
  trip, so an answer farther from a router placed by its name than the two
  round trips allow is now left out of the hop table, the map, the CSV and
  "where the trouble is", and Details says why. It's never replaced by a
  guess. Each hop's own router's best round trip is used, not the best of
  every router that has answered there.
- **The database's "Washington" for routers that plainly aren't there**: a
  hop between Boston and Quebec City at 16 ms, a root server one link past
  London at the same round trip. Near this computer physics can't rule much
  out, so a router that answers within 2 ms of a hop at most two links away,
  placed by its name, yet is put more than 500 km from it is left out too.
  Not inside MPLS tunnels, where every router reports the far end's round
  trip: the named hop must be about the quickest seen for its city, and no
  later hop may answer faster.
- **"The most delay is added in…" blamed delay that never reached the
  destination**: a router slow to answer its own pings (over 120 ms, with 62 on
  either side) was credited with the difference, and 1.1.1.1 answering in
  4 ms got "+15 ms in Boston". Delay now counts only as far as it carries,
  the way loss already did, so the places' delays add up to the
  destination's.
- **"Loss reaching the destination starts in…" for a destination that never
  answers**: the loss came from the last router that did, which was only
  rate-limiting its replies. No loss is placed then, and the verdict says the
  destination doesn't answer.
- **The Network column named the address block's customer, not the network**:
  a carrier's routers read as the foundation or trading firm the carrier
  had assigned that block to. It now shows the network that runs the
  address; Details adds "Block assigned to" when that's someone else.
- **One city under two labels**: a router placed by its name read "Boston,
  US" and one placed by the IP database "Boston, United States", so the
  table looked inconsistent and "where the trouble is" split one city's
  delay and loss across two rows. Both now read "Boston, US". And one
  metro named two ways ("New York" from a router's name, "New York City"
  from the database, Newark across the river) is one row there.
- **Details said the name and the database "disagree" for one metro**: New
  York and New York City, Ashburn and Washington. They're now compared by
  distance (more than 150 km apart).

## [1.5.2] — 2026-11-16

Fixes from an outside review of 1.5.1.

### Changed

- **UDP: every probe goes to the port you set.** The first trace did, but
  every round after it sent hop N to the port plus N−1, so a firewall that
  passes only that port let the trace through and then dropped the rounds.
  Each hop's probe now leaves from its own socket and its reply is matched on
  that socket's source port, as in TCP mode, which also makes a forged reply
  much harder to pass off.
- **Running as administrator, PingerPlot doesn't install updates in place.**
  It still says a new version is out, and asks you to start PingerPlot
  normally to install it: the download waits in your own temp folder, where
  any program running as you could swap it before it ran elevated.
  SECURITY.md now says what an elevated copy trusts.

### Fixed

- **Exporting every probe froze the window**, for many seconds with a week of
  history, and used gigabytes of memory. The export now runs in the
  background and writes as it reads, counting rows on the button; a failed
  one leaves no half-written file. Events exports are no longer cut off at
  100,000 rows.
- **Opening Details could hold the window for up to 2 seconds** while the
  history writer was busy.
- **A hand-edited settings.json with a number where text belongs** (a source
  address, webhook or log path) stopped the window opening at all. That
  target now falls back to the defaults, and a non-text log path no longer
  becomes a file name.
- **A session file with impossible times or round trips** (NaN, Infinity,
  a time like 1e300) broke the Events view of its tab on every refresh. Such
  samples and events are dropped on load, and a session's settings are held
  to the same limits as the app's own.
- **The history writer could stop without saying so**, after an edited or
  damaged file, while every probe still queued in memory. Any error is now
  reported and recording carries on; a writer that falls far behind drops
  probes with a warning instead of growing without end.
- **A busy network could stretch a TCP/UDP round past its timeout** while
  the capture socket was read dry.
- **On Linux and macOS, another host's echo reply could count as the target
  answering.** Only the target's own reply does now.
- **Lookups with odd types** from ipwho.is or a damaged `lookups.json` (a
  number or a list where a city belongs) raised inside the refresh. They're
  cleaned on the way in.
- **Router names with control characters** (from a PTR record or a session
  file) reached the console, CSVs and sessions as they were; they're stripped.
- **Headless: `"final_hop_only": "false"` switched it on**, and a
  `status_interval` that isn't a number ended the runner with a traceback.
  Both are now refused with the reason.
- **The privacy text said only routers' addresses go to ipwho.is**; the
  destination's own address does too, and the README, the project page and
  Settings now say so.

## [1.5.1] — 2026-11-13

Restart as administrator from inside PingerPlot, for full TCP and UDP traceroute.

### Added

- **Restart as administrator, from inside PingerPlot**, for full TCP and UDP
  traceroute: **⋯ → Restart as administrator**, the same in the tray menu and
  Settings, and a button on a target stopped because it needs it. Windows
  asks first (naming the publisher); the elevated copy resumes the same
  targets. The window's title says "(Administrator)" while it is. For the
  installed, portable and Scoop copies; from source, `launch.ps1 -Elevated`.

### Fixed

- **With a copy running as administrator, an ordinary launch started a
  second PingerPlot** that probed everything again: the elevated copy's lock
  couldn't be opened, and "access denied" was taken for "not running". It
  now counts as running.
- **The Start menu shortcut did nothing visible while an elevated copy ran**:
  Windows dropped the "show your window" message from the ordinary process.
  The elevated copy now lets that one message through.
- **On a first run, the History page could say "The history couldn't be
  read: no such table"** if it opened in the moment before the history file
  had its tables. It now reads as empty until they're there.

## [1.5.0] — 2026-11-13

Everything PingerPlot measures is recorded, a History page to look back through it,
reroutes and DNS moves tracked, where each router is and whose network it's on,
and where on the path the trouble is.

### Added

- **History recording**, on by default: every run, every probe and the router
  that answered it, per-minute summaries for each hop, and every event go into
  one database in the settings folder (`history\history.sqlite3`), for the
  window and the headless runner alike. Probes are kept 7 days, summaries and
  events a year, 1 GB at most. Trouble with the file (damaged, a full disk, a
  folder that can't be written) shows in the target's Events; it never stops
  the monitoring. A webhook URL is never written to it. A name that stops
  resolving is now an event too, so it's in the history.
- **Settings → Recording**: turn the history off, choose how long each part
  is kept and the size limit, pick what's recorded (**What to record**), open
  its folder or clear it. Changes apply at once, to running targets too. The
  headless runner takes the same options as a `recording` object in its
  config.
- **Route history.** Each distinct route to a target is recorded, with when it
  was in use; a route that comes back is recognized as the same one.
- **A History page**: a target's latency and loss over the last hour to the
  last year (stepped back and forth), with the route in use as a color band
  and reroutes and alerts marked; every route taken and how the destination
  did on each; every router seen at each hop; events filtered and searched;
  and CSV export of the range's events, minute summaries or probes. A
  target's right-click menu has **Show history**.
- **Following a name that moves.** A target given by name is looked up again
  every 5 minutes. If the address being probed is no longer among its
  answers (a service sending you to another front end, say), the move is an
  event, and PingerPlot follows it: a fresh trace to the new address, and a
  new run in the history. Round-robin DNS that merely rotates isn't a move.
- **Where each router is, and whose network.** The hop table gains Location
  and Network columns, and a hop's right-click menu **Details…**: where the
  router is by its name and by the IP database (each labeled, and said when
  they disagree), its network (AS number and owner), and every router seen at
  that hop in the last day. The History page's Hops tab shows the same for
  every router it lists. Router names are recorded in the history for this.
- **A router's city from its name**, offline: carriers name routers after
  where they stand (CLLI codes like `chcgil`, airport codes like `dfw01`,
  `Dallas1`), and for the backbone that's usually right where IP geolocation
  isn't.
- **Where the trouble is**, under the map: each place on the path, the delay
  it adds and the loss that starts there, worst first, with a one-line
  verdict ("Loss reaching the destination starts in Denver (hop 5, 12%); the
  most delay is added in Chicago (+30 ms)."). Loss counts only as far as it
  carries toward the destination, so a router that merely ignores pings
  isn't blamed.
- **A better map**: routers are placed by the city in their name when there
  is one, which for the backbone beats IP geolocation, and the caption says
  how many were placed which way; the target's other routes from the last
  day are drawn dashed underneath, so a reroute shows on the map.

### Changed

- **Router lookups run while monitoring**, not only while the Map is open, so
  the tables and the history can say where routers are. Only public router
  addresses go to ipwho.is, each about once a month (answers are kept in
  `lookups.json`), at most 500 a day, with an hour's pause if the service says
  to slow down. **Settings → Look up where routers are** turns it off, and the
  Map then asks only while it's open, as before.
- **The window opens wider** (1280 instead of 1180, never wider than the
  screen), and a table's text columns shorten before any number column is
  pushed out of view; if a narrow window still can't fit them all, a
  horizontal scrollbar appears. The hop graph's axis shows round numbers.
- **Reroutes are reported once, and load balancing isn't reported as one.**
  A hop that alternates between routers used to log "path changed" every
  round or two. A new router now has to hold the hop for 3 rounds to count as
  a reroute (hops that move together are one event); one that takes turns
  with the old router is noted once as load balancing.

## [1.4.6] — 2026-11-13

TCP mode sends each probe once, and a too-short interval is explained.

### Fixed

- **TCP mode sent most probes two or three times.** Each hop's socket stayed
  open until the whole round ended, and Windows kept resending its SYN (at
  +1 s and +3 s) after the router had already answered; one silent hop holds a
  TCP round open for 3 s. A capture of three TCP targets counted 26 SYNs a
  second where 12 would do. A hop's socket now closes as soon as it answers.
- **A probe interval shorter than the reply timeout did nothing, silently.**
  A round waits for every hop, so a silent one holds it to the timeout; in TCP
  mode that's at least 3 s, so "every 1 s" ran every 3 s. The Events tab now
  says so when a target starts.

### Documentation

- The README says which mode to leave running: ICMP. A TCP trace sends each
  hop from its own port, so on load-balanced links it can join two paths, and
  its SYNs can look like a SYN flood to intrusion detection.

## [1.4.5] — 2026-11-10

PingerPlot is in a Scoop bucket, and Start with Windows works with it.

### Added

- **Install with Scoop**: `scoop bucket add jamesccupps
  https://github.com/jamesccupps/scoop-bucket`, then `scoop install
  jamesccupps/pingerplot` (in the README and on the website). The bucket
  follows each release by itself.

### Fixed

- **Start with Windows on a Scoop install** named the version folder
  (`apps\pingerplot\1.4.4`), not Scoop's `current` link: after `scoop update`
  sign-in started the old version, and after `scoop cleanup` nothing. It now
  names `current`, and a copy turned on in 1.4.4 moves to it the first time the
  fixed version starts.
- The release job could replace files on a published release (it uploaded with
  `--clobber`), and a rebuild's new signatures would then break the hash Scoop
  and winget recorded. It now skips a file that's already there unchanged and
  stops, uploading nothing, if one differs.

## [1.4.4] — 2026-11-09

Signed downloads. No other changes from 1.4.3.

### Security

- **The Windows downloads are code-signed by James Cupps** (Azure Artifact
  Signing, timestamped): `PingerPlot.exe` and `pingerplot-headless.exe` in both
  downloads, the installer and the uninstaller. The release workflow signs in a
  job of its own that runs nothing from PyPI and never runs the program, then
  tests the signed files (every signature checked, the installed uninstaller's
  too) before the update manifest is signed and anything is published.

## [1.4.3] — 2026-11-06

Fixes from an external review (2026-11-05), each checked against the code
first, and the elevated logon task retired.

### Security

- **The elevated logon task is retired.** `launch.ps1 -InstallAutostart`
  started PingerPlot as administrator at every sign-in with no UAC prompt, and
  a program running unelevated as you could steer it: register a Python under
  HKCU for the `py` launcher to pick (it ran elevated while the task was set
  up), or edit `settings.json` so the elevated app wrote and renamed files
  where it chose. It now only explains that it's retired; `-UninstallAutostart`
  removes an old task. The "(Admin)" shortcuts are gone, and `-Elevated` and the
  shortcuts run the real Python, found unelevated, so the UAC prompt names it.
- An elevated copy (administrator, or root on Linux and macOS) takes no log
  path from `settings.json`.
- **Map lookups send only globally routable addresses.** Carrier-grade NAT
  (100.64.0.0/10, also Tailscale's range) is neither private nor global and went
  to ipwho.is, against the README's promise; so did IPv6 site-local, mapped,
  6to4, Teredo and scoped addresses.
- The CSV export header can't carry a formula: a loaded session's target with
  a newline and `=WEBSERVICE(...)` in it used to.
- A webhook URL with a space or control character no longer puts its path (the
  secret, for Slack, Teams and ntfy) into the error shown in Events.
- On Linux and macOS, `settings.json` (which can hold a webhook secret) is
  readable by its owner only.

### Fixed

- **The headless runner under `pythonw.exe`**, the README's Task Scheduler line,
  stopped at its first status line or event (there is no stdout there to
  flush). A redirected console also stopped it on a character it couldn't
  encode.
- **Targets and settings are saved a second after a change**, and when Windows
  ends the session, not only on hiding or quitting: a Windows Update restart or a
  crash lost every target added or edited with the window open.
- **A portable update that fails part way rolls back fully**, or says it
  couldn't. A half-copied `_internal` used to stay, and the cleanup then deleted
  the good `_internal.old` (and any `.old` file of yours in the folder). The
  update also checks for free space first.
- The mouse wheel scrolls on Linux (Tk sends Button-4/5 there), and a precision
  touchpad scrolls on Windows (its small deltas rounded to no movement).
- A reply timeout over 10 s, and an alert window longer than the 600 samples a
  hop keeps (which silently turned every alert off), are capped.
- Start with Windows for a pip install ran a `main.py` that doesn't exist.
- The Events view keeps 1,000 rows, as the monitor does: an ECMP hop added one
  per round, forever.
- `Infinity` or `1e999` in `settings.json` stopped the app opening; typed into
  Settings, the button did nothing.
- The CSV export header now records DSCP and the source address, as the README
  said it did.
- Linux menu and autostart entries escape `$`, `"` and backslashes the way the
  Desktop Entry spec reads them.
- SECURITY.md and THIRD-PARTY-NOTICES pointed at a menu and a README section that
  no longer exist.
- CI's update test retries a download GitHub answers with a 5xx, and fails
  (instead of quietly testing a self-update) when it can't ask GitHub which
  release came before.

## [1.4.2] — 2026-11-04

Linux, properly: installed with one `pipx` command, and the parts of the
window that only worked on Windows now have Linux equivalents. CI starts the
app on Ubuntu on every push.

### Added

- **Linux install with pipx** (`pipx install git+https://github.com/jamesccupps/PingerPlot`),
  and a README section for it. A pip or pipx copy checks for updates daily
  and says to run `pipx reinstall pingerplot`; a git checkout is left alone.
- **Linux: Show in the applications menu** and **Start when you sign in**
  (Settings), as freedesktop `.desktop` entries with the app's icon. Signing in
  opens it minimized, resuming your targets.
- **Linux: alert notifications** through `notify-send`, and Tk's bell for an
  alert on a target with sound on. (Windows notifies from the tray and beeps.)
- **Linux: Match the system** follows the desktop's light or dark setting,
  through the freedesktop settings portal (GNOME, KDE Plasma and others).
- Without Tk, starting the window names the package to install for Debian,
  Fedora, Arch and openSUSE, instead of a ModuleNotFoundError traceback.
- CI's Linux job: `python main.py --self-test` under Xvfb, a headless probe of
  loopback, the pipx install, `desktop-file-validate` on both entries, and the
  demo's pictures.

### Fixed

- Two messages named 1.3 controls: a bad source address said "Fix it in Engine
  options", and a refused TCP/UDP traceroute said "use TCP with 'Final hop
  only'". They name the target's settings and Destination only. Off Windows the
  refusal no longer says to re-run elevated: the capture it needs is
  Windows-only at any privilege.
- Turning alert notifications on no longer replays the alerts that happened
  while they were off.
- Timeline hop names were cut at 30 characters, which fitted Segoe UI; in a
  wider font (DejaVu Sans on Linux), or for a long router name anywhere, they
  ran into the loss column. They're measured and shortened with "…" to fit.

## [1.4.1] — 2026-11-04

The Map, zoomed to the path. The first release the in-app updater delivers:
1.4.0 copies offer it by themselves.

### Changed

- **The Map zooms to the path.** It fits the located hops with some room around
  them, at least 16 degrees across (the bundled coastlines are too coarse for
  closer), without stretching: a degree of longitude is drawn cos(latitude) as
  wide. A path within one region used to sit in a clump of a few pixels on a
  world map. With nothing located yet it's still the whole world.
- Map labels step off the path's line where they can, and stay on the map;
  one that has to cross the line sits on a plate in the map's colour.

## [1.4.0] — 2026-11-04

PingerPlot as a proper Windows app, to the standard of its sibling projects
(UniFi Stock Watcher, Slate): an installer and a portable zip, signed in-app
updates, a notification-area icon, and a new window. The engine, the numbers it
reports and the headless runner are unchanged; settings and saved sessions from
1.3 load as they are.

### Added

- **An installer and a portable zip** instead of two bare executables.
  `PingerPlot-Setup.exe` installs for your Windows user with no admin prompt into
  `%LOCALAPPDATA%\Programs\PingerPlot`, adds a Start menu shortcut, upgrades in
  place and uninstalls from Settings → Apps. `PingerPlot-win64.zip` is the same
  program with `portable.txt`, so it keeps its settings beside the exe. Both hold
  `PingerPlot.exe` and `pingerplot-headless.exe` over one shared folder, which also
  means no unpacking to `%TEMP%` on every start, the thing antivirus engines
  dislike most about single-file builds. The exes carry a version resource.
- **Signed in-app updates.** Installed and portable copies check GitHub once a
  day (Settings → Updates, or ⋯ → Check for updates) and install a new version
  with one click. Each release carries `latest.json`, an Ed25519-signed list of
  the downloads' sizes and SHA-256s; the app installs a download only if the
  signature verifies against the key built into it and the file matches. An
  installed copy runs the new installer silently and restarts; a portable copy
  swaps its program files in place, puts everything back if that fails, and
  restarts. Your targets resume afterwards either way.
- **Runs in the background.** A notification-area icon, grey when nothing is
  monitored and badged red while a target alerts. Closing the window keeps every
  target monitored (Settings can turn that off); Quit is in the icon's menu and
  the ⋯ menu. A notification when an alert starts or ends opens that target.
- **Start with Windows** (Settings or the tray menu): unelevated, straight to the
  notification area, resuming your targets. The entry follows the program if it
  moves, and uninstalling removes it.
- **One copy at a time.** Starting PingerPlot again shows the running window.
- **Match Windows**: the light or dark theme follows Windows while the app runs.
  It's the default for a new install; 1.3 users keep the dark theme they had.
- `PingerPlot.exe --self-test`: builds the window, round-trips the settings file,
  probes loopback and makes the tray icons, writing `self-test.txt`. What CI runs
  against the installed and portable copies. `PINGERPLOT_DATA_DIR` points the
  settings folder anywhere.
- `pingerplot-headless --version`.
- A project page, <https://jamesccupps.github.io/PingerPlot/>, with pictures from
  `scripts/demo.py`, which runs the real app against simulated paths
  (documentation addresses only).

### Changed

- **The window**, rebuilt in the sibling apps' design. A header shows the state at
  a glance ("1 alerting · monitoring 4"; the title bar says it too) and a ⋯ menu
  replaces the menu bar (export, sessions, comparison, updates, Report a
  problem). Targets and Settings pages: each target is a card (state, hops, loss,
  latency, MOS; ⋯ or right-click for Edit settings, Pause, Stop, Remove), and the
  selected one shows its MOS, the destination's numbers, the alert banner, and
  Hops (was Overview), Timeline, Map and Events.
- **Settings is a page**, with every option described, instead of the toolbar,
  the alert row and the Engine dialog. It holds the defaults for new targets; a
  running target's own settings open in the same form (Edit settings) and apply by
  restarting it.
- Windows 11-style controls and fonts throughout, a dark title bar in the dark
  theme, sharp at any display scale.
- The Map gives hops at one place a single label ("5–6. Denver"), and moves or
  leaves off a label that would cover another label or a hop's dot. One label
  per hop piled up into a smear whenever a path stayed in one region.

### Fixed

- A tkinter variable or image garbage-collected on a worker thread called into
  Tcl from that thread, which waits for the main loop: a closed dialog's fields
  could stall a probe round for seconds (68 s per window in the test suite).
  They're now finalised on the main thread.

### Security

- Updates are verified before anything runs: the manifest's Ed25519 signature
  (RFC 8032, checked against the RFC's vectors and the `cryptography` package),
  then each file's size and SHA-256. The manifest names bare files, which are
  fetched from the version's own release tag, and never an older version.
- The release workflow signs in a job of its own that installs nothing and is
  the only one to see the signing key; the build job, which runs PyInstaller and
  pytest from PyPI, has no secrets; only a job that runs nothing but `gh` can
  publish. Before a release is published, CI updates the previous release (or,
  until there is one, the build itself) to it, portable and installed. Tests
  enforce all of it.

## [1.3.3] — 2026-10-07

A second audit pass, combining an external review (which built a Linux
network-namespace lab to reproduce its findings) with a fresh read of the code.
Five fixes change numbers the app reports, and one definition changes; most of
the rest are more places where something failed **silently**, the theme of
1.3.2.

### Changed

- **Jitter is now the mean change between consecutive replies**, not the
  standard deviation of RTT. This is what the MOS E-model's jitter term expects
  (and what PingPlotter reports). Standard deviation scored a clean latency
  step — a reroute from a steady 20 ms to a steady 60 ms — as ~20 ms of jitter
  for as long as the step sat in the window, which MOS then charged at double
  weight; and it under-scored alternating latency (10/30/10/30 ms: 10 ms by
  stddev, 20 ms packet to packet). The Jitter column, CSV export, reports and
  MOS all change with it. Saved sessions store raw samples, so older ones are
  recomputed the new way when loaded.

### Fixed — what the app reports

- **A reroute could raise a false loss alert on a healthy destination.** Stats
  are kept per TTL, and after a reroute the destination's alert window could
  hold samples from a router that briefly held that TTL — rate-limited
  "TTL exceeded" replies that read as loss. Reproduced on the lab: a 4 → 5 → 4
  hop reroute raised "30% packet loss" (and fired the webhook) against a
  destination answering every probe. The alert window now counts only samples
  since the destination took its hop number. The hop table is unchanged.
- **On Linux, a busy Python thread showed up as network latency.** The POSIX
  backend timed replies with the user-space clock after `recv` returned, which
  includes waiting for the GIL — a 0.17 ms path read ~12 ms average with one
  busy thread on the lab, and a Timeline redraw holds the GIL for ~56 ms.
  Replies are now timed by the kernel (`SO_TIMESTAMPNS`, on the echo reply and
  the error-queue message alike). macOS and TCP/UDP modes are unchanged.
- **All GUI targets wrote into one probe CSV,** which has no target column, so
  their rows could not be told apart and one monitor's rollover renamed the file
  from under the others. Each target now writes `probe_<target>.csv`; headless
  splits a path only when several targets share it.
- **Per-target settings were lost on relaunch.** Only target names were saved,
  so every restored target got the toolbar's values — those of whichever target
  was edited last. Each target's options are now saved and restored. 1.3.x
  settings files still load.
- **macOS: parallel probes could take each other's replies.** The backend relied
  on a Linux guarantee (a ping socket only sees its own replies) that macOS does
  not give. Replies are now matched by sequence number — unique per probe; it
  used to be the millisecond clock, shared by most of a round — and a router's
  error by the echo header it quotes. Untested on a Mac.
- The probe CSV kept whole milliseconds only, so sub-millisecond POSIX and
  TCP/UDP timings logged as 0 or 1. Now microsecond precision; whole-millisecond
  values are written exactly as before.

### Fixed — silent failures

- **A source IP the machine does not hold was ignored in TCP/UDP modes.** TCP
  fell back to the default route (verified: a probe "from" 192.0.2.77 reported
  the destination reached) and UDP never bound its sockets. Elevated, the user
  was told TCP/UDP "needs Administrator"; in ICMP mode the status blamed the
  target. Now refused up front, in every mode, with a message that says why;
  an address that disappears mid-run reports `ERROR_INVALID_NETNAME` per probe.
- **A failed probe-log rollover was silent, and could thrash.** With the CSV
  open in Excel the rename fails while the append reopen succeeds (verified on
  Windows), so every probe closed and reopened the file and the size cap was
  never enforced. A failed reopen stopped logging with no event. Both are now
  warn events; a failed rollover keeps appending and retries after 60 s, and no
  longer deletes the existing backup before the rename has worked.
- **Webhook failures were never reported.** A mistyped URL was discovered when
  the alert did not arrive. Now a warn event naming the host only (Slack, Teams
  and ntfy put their secret in the URL path).
- **Headless printed no events at all** — no alerts, clears, route changes or
  warnings, including the "probe logging DISABLED" note 1.3.2 moved into an
  event so it would stop vanishing. Events are now printed as they happen, in
  run and report mode, through an encoder that cannot crash on a cp437 console.
- **Map lookups that failed were cached as "no location"** and never retried,
  so opening the Map tab offline left those hops blank until restart, with the
  error counter at 0. Network errors, timeouts, HTTP errors and non-JSON bodies
  are now counted and retried after a back-off.
- **Pressing Add / Start during a slow DNS lookup could wipe the new run.** The
  superseded worker, outliving `stop()`'s join, overwrote `target_ip` and its
  aborted trace deleted the new run's hops. Every write the old worker made is
  now checked against the run generation.
- **One exception in a redraw froze the whole window**, because the refresh
  timer only re-armed after a successful pass.
- **Malformed session files crashed the loader** (`"config": null`, a hop that
  is not an object, a non-numeric value — the last after half the state had
  been replaced), left an empty "(loaded)" row in the GUI, and killed
  `--baseline` with a traceback. Every field is now type-checked and skipped if
  unusable, and the load is applied in one step.

### Security

- **The auto-start task's admin-only check did not cover what ran elevated.**
  It checked `pyw.exe` in `C:\Windows`, but the launcher picks the interpreter
  from per-user registry keys and `py.ini`; and an elevated Python still runs
  `.pth` files from the user site-packages and honours a per-user
  `PYTHONPATH`. The task now registers the resolved interpreter, checks it and
  its stdlib, and every elevated launch runs with `-E -s`.
- **The release job installed unpinned build tools while holding a write
  token.** The build job is now read-only and a separate publish job, running
  only SHA-pinned actions and `gh`, holds `contents: write`. Build tooling is
  installed from `packaging/requirements-build.txt` with `--require-hashes`;
  checkouts no longer persist the token in `.git/config`. CI resolves the lock
  on every push, and Dependabot watches it. `actions/checkout` is now v7.0.1
  and `actions/setup-python` v7.0.0.

### Fixed — responsiveness

- **"Stop all", closing the window and Ctrl-C in headless stopped targets one
  at a time.** Each waits for its round in flight — up to a reply timeout — so
  the waits added up (five targets taking 0.4 s each to wind down: 2.05 s).
  Every monitor is now signalled before any is waited on (0.41 s).

### Tests

- The suite loads on a Python without Tk (a skip raised while importing
  `conftest` was a collection error), the GUI tests no longer hang on the
  "ICMP unavailable" dialog, and live-ICMP tests skip with a reason instead of
  failing where there is no backend. 424 → 526 passing on Windows.
- On the CI Linux legs, a live POSIX test that would skip is now a failure:
  if `ping_group_range` ever stops taking effect, the backend would otherwise
  go untested behind a green tick. With that gate in place, the kernel
  receive-timestamp path is verified on a real Linux kernel on every push.

## [1.3.2] — 2026-08-21

Acts on an independent third-party audit of 1.3.1. All fifteen findings are
addressed. No new features and no behaviour changes you would notice on a
healthy path — the theme is that several ways the app could stop doing its job
did so **silently**, and now say so.

### Fixed

- **One malformed reply ended geolocation for the whole session.** `_lookup`
  wrapped the request and `json.loads` in a `try`, but the first use of the
  parsed value sat outside it — and `json.loads` returns whatever the body
  held. A captive portal, proxy error page or CDN interstitial serving a JSON
  *array* raised `AttributeError`, which propagated out of the worker and
  killed the thread. That thread is started once and never restarted, so the
  Map tab silently stopped resolving with no error, no retry and no
  explanation. The body is now checked by shape, the worker survives anything
  that still escapes, and the Map header reports the failure count.
- **A probe log that could not be opened was disabled silently.** The error was
  reported by assigning `status`, which `_run` overwrites with
  `Resolving <target>...` milliseconds later, and no Event was logged. The run
  then looked entirely normal while writing nothing — the exact failure
  `supervise()`'s docstring rails against. Now a timestamped `warn` Event that
  stays. Headless also creates the directory for an **absolute** `log_path`,
  which was one of the ways to hit this.
- **Headless never checked whether the ICMP backend works.** The GUI does; the
  headless runner, which is the mode most likely to land on a Linux box, did
  not. Every probe raised, `_gather_range` swallowed it, and the operator got a
  clean-looking report saying the destination never answered — pointing them at
  the network instead of at a one-line `sysctl`. Now warned on stderr, naming
  the affected targets, and only when a target actually uses ICMP.
- **`--baseline` could crash a scheduled job after printing its report.**
  `print_comparison` read the monitor's private hop list with no lock while the
  probe thread was still running (`run_report` stops waiting, not probing).
  Iterating a hop's sample deque mid-append raises `RuntimeError`, which
  `main()`'s `except OSError` did not catch — so the process died with a
  traceback *after* the tables were printed and never wrote `--report-csv`.
- **A source IP the machine does not hold behaved differently on POSIX.** The
  README promises such an address is rejected by name rather than falling back
  to the default route. The Windows backend does; the POSIX one raised
  `OSError(EADDRNOTAVAIL)` out of `ping()` — which aborted the trace with a
  bare errno, or, inside a monitoring round, was swallowed into a timeout, so a
  pinned interface disappearing mid-run reported **100% loss on a path that was
  fine**.
- **Loading a session left a permanently dead row in the Targets grid.** The
  loaded session was persisted as a target under the key `"<name> (loaded)"`,
  which the next launch tried to resolve. Self-perpetuating: every save rewrote
  it.
- **The UDP port walk could wrap to zero.** With `port=65535` — reachable from
  the Engine dialog's spinbox — hop 1 computed port 0, `sendto` failed with
  `EINVAL`, and the error was discarded, so that hop vanished from the round.
- **`socket.SIO_RCVALL` is Windows-only** and every caller guards
  `_open_capture` with `except OSError`, which does not catch the resulting
  `AttributeError`. Unreachable on Linux; unverified on macOS, which has had an
  ICMP backend since 1.3.0.
- Alert *clearing* logged inside the monitor's lock, contradicting the rule
  `_retire_alerts` states in its own docstring — so an outbound webhook POST
  was started from inside the critical section the UI reads every 700 ms.
- The geo response body is read with a 64 KB bound. A location object is a few
  hundred bytes, and `urlopen`'s timeout covers socket inactivity rather than
  total transfer.

### Changed

- **The release workflow no longer interpolates `${{ }}` into a shell script.**
  The runner substitutes those into the script *text* before bash sees it, so a
  dispatch input containing shell metacharacters would execute — in a job
  holding `contents: write` and a token that can publish releases. Values now
  arrive via `env:`. The tag is validated by character set *and* shape: a glob's
  `*` matches a newline, so a tag containing one would otherwise pass the
  version check and inject an extra step output.
- **Actions are pinned by commit SHA**, with Dependabot added to keep the pins
  from going stale silently.
- `_gather_range` aborts on the run generation like every other loop in the
  worker, rather than on `running`, which a superseded worker sees flip back to
  `True`.
- The Engine dialog now says that UDP traceroute mode walks the destination
  port upward from *Port*, one per hop. It is the literal port probed only for
  TCP and for final-hop-only, and nothing said so.

### Notes

- Test suite: 370 → 424. Three of them exist because the fix they cover could
  otherwise be undone invisibly: no workflow may interpolate into a shell
  script, the hop list may not be read without the lock, and the tag guard is
  extracted from the workflow and actually executed.
- **`gui.py` is now under test.** 1,470 lines at ~10% coverage, skipped on the
  grounds that it imports `tkinter` at module level. It needs no
  infrastructure: a withdrawn root on Windows, `python3-tk` and `xvfb-run` on
  the ubuntu legs, which CI now installs.
- **One test depended on the LAN.** It assumed `192.0.2.1` black-holes traffic;
  the audit ran in a container whose own gateway *was* `192.0.2.1` and refused
  the port, so correct code failed. Replaced with a deterministic stand-in that
  sends no packets at all.
- Every fix in this release was verified by reverting it and watching its test
  go red. Two tests that could not fail were found and rewritten that way — one
  had spent 30 seconds proving nothing.

## [1.3.1] — 2026-08-21

Adds downloadable Windows executables, and fixes a config-file bug found while
building them.

### Added

- **Windows executables**, attached to each release and built by CI from the
  tagged commit: `PingerPlot.exe` (GUI, ~13.5 MB) and `pingerplot-headless.exe`
  (console, ~10.1 MB), with `SHA256SUMS.txt`. Neither needs Python installed.
  Both are smoke-tested before they are attached — the GUI binary's import
  graph is verified through a new `--version` flag (which returns before Tk is
  created, so it works on a machine with no display), and the headless binary
  runs a real ICMP probe. They are **unsigned**; the README says plainly what
  SmartScreen and antivirus heuristics will make of that, and why this binary
  is a worse-than-average case for the latter.
- `main.py --version` / `pingerplot --version`.

### Fixed

- **A byte-order mark made a config unreadable.** Writing `monitor.json` with
  PowerShell's `Set-Content -Encoding utf8` — the shell that ships with Windows
  — produced a file the app refused outright with `Unexpected UTF-8 BOM`, exit
  1. Files a person may have authored are now read as `utf-8-sig`, which
  tolerates a BOM and is otherwise identical: the headless config, a baseline
  session, a loaded session, and `settings.json`. The settings case was the
  quietest — `load()` swallows the decode error and returns `{}`, so a BOM
  there silently reset the theme, engine options, alert thresholds and target
  list to defaults with no message at all. Writes remain BOM-free.

### Changed

- CI opens `net.ipv4.ping_group_range` on the Linux runners. Without it the
  POSIX backend's live tests skipped on every ubuntu leg — so the backend
  shipped in 1.3.0 having never executed a single socket operation anywhere.
  They now run against real sockets on real Linux. A real multi-hop path is
  still untested; the README caveat stands.

## [1.3.0] — 2026-08-21

A full audit pass plus four features. Two of the fixes change results you may
have relied on — see **Changed** before comparing old exports with new ones.

### Added

- **Baseline comparison.** *File → Compare with saved session…* in the GUI, or
  `--baseline` alongside `--report` in headless mode, diffs the current path
  against one saved earlier. A hop whose responding address changed is reported
  as *rerouted* with no latency delta, because subtracting one router's latency
  from another's is a meaningless number. Thresholds are relative *and*
  absolute together, so 1.0 → 1.3 ms is not a 30% regression and 6 ms on a
  300 ms satellite path is not news.
- **DSCP marking** (Engine… → *DSCP*). Probe as the traffic class you care
  about rather than always as best-effort, so a QoS-marked path can be measured
  as itself. The ECN bits are never touched. ICMP mode marks via the IP Helper
  API; on TCP/UDP Windows may silently ignore it — see the README.
- **Source-interface binding** (Engine… → *Source IP*), via `IcmpSendEcho2Ex`.
  Pins the outgoing NIC on a multi-homed box. An address the machine does not
  hold is rejected outright rather than quietly falling back to the default
  route.
- **MOS alerting.** A threshold on the score itself, not just loss and latency
  separately — the E-model folds latency, jitter and loss together, so a path
  can sit under every individual threshold and still be unusable for voice.
  Off by default; fires at or *below* the threshold, since lower MOS is worse.
- **One-shot report mode.** `--report N` collects N rounds, prints an MTR-style
  table per target and exits; `--report-csv` writes the same data to a file.
  The exit status is 0 only if every target reached its destination, so a
  scheduled job can branch on it.
- **Linux and macOS ICMP backend** (`icmp_posix.py`), using unprivileged
  `SOCK_DGRAM`/`IPPROTO_ICMP` plus `IP_RECVERR`/`MSG_ERRQUEUE` — the `mtr`
  technique — with a separate path for macOS, which has neither. Unit-tested on
  every platform in CI; **not yet field-tested on real hardware.**
- **Automatic restart of a stopped target** in headless mode, with backoff from
  30 s to 5 minutes. A target whose name did not resolve at boot used to stay
  dead for the life of the service.
- A **mock router** test fixture (`tests/mock_router.py`) that stands in for the
  `SIO_RCVALL` capture socket, so the TCP/UDP round loops run against real
  sockets and real `select()` calls.

### Fixed

- **A route longer than 16 hops took two or more reply timeouts per round.**
  The probe pool was fixed at 16 workers while `max_hops` defaults to 30 and
  may reach 64, so a round silently split into waves — 2× at 30 hops, 4× at 64.
  With a 2 s timeout, a 30-hop round overran the 2.5 s interval entirely and the
  configured interval was quietly replaced by the round duration. The pool is
  now sized to `max_hops`; measured 1.0× at every length.
- **An alert never cleared once a reroute changed the path length.** Alerts are
  keyed by TTL and only the current destination's TTL was evaluated, so the old
  key was orphaned: the banner, the active-alert count and the summary row
  stayed wrong for the rest of the run — reporting loss on a hop that no longer
  existed while the real destination was healthy.
- **A closed TCP port read as an unreachable host.** Windows does not surface
  the RST until it has finished retransmitting the SYN (~2 s measured), and the
  default reply timeout was 1000 ms. TCP mode now raises the timeout to at least
  3000 ms and logs that it did.
- **`settings.save()` could raise**, despite promising not to: it caught
  `OSError` only, while `json.dump` raises `TypeError`/`ValueError`. Called from
  the window-close handler, so it would have thrown on the way out. A failed
  write is now a genuine no-op instead of leaving a stale temp file.
- **Writing to the probe log during shutdown raised `ValueError`**, not
  `OSError`, so it escaped the handler and surfaced as "Monitor error",
  aborting the round.
- **The Map tab never repainted when geo lookups came back.** On a live monitor
  the next round hid it; on a loaded session the map stayed empty until the
  window was resized.
- **The comparison table crashed on a legacy Windows console** — its header used
  a delta sign, which is in neither cp1252 nor cp437. Console output is now
  ASCII-only, with tests pinning it.
- **A router's identity could be discarded** when an ICMP error and the probe
  socket's error became ready in the same `select()` wakeup: the socket error
  was read first and the captured packet — the only thing naming the responder —
  was thrown away.

### Changed

- **Latency alone can now colour a hop row red.** `BAD_MS` (250 ms) was tested
  one branch too late and could never change the outcome, so a 900 ms hop with
  no loss looked exactly as alarming as a 130 ms one. Only packet loss produced
  red before.
- **TCP-mode reply timeouts below 3000 ms are raised**, with a note in the
  Events tab. A genuinely unreachable TCP destination now costs 3 s a round
  rather than 1 s — the trade for being able to tell "service down, host fine"
  from "host unreachable".
- `Hop.recent_stats(k)` returns loss, average and jitter in one pass, replacing
  repeated scans of the sample deque.
- CI runs `pytest -rs` and reports ICMP backend availability on each leg, so a
  matrix leg that silently skips a test group is visible in the log. Actions
  bumped to `checkout@v5` / `setup-python@v6`.

### Notes

- Test suite: 95 → 340 tests. Engine coverage 62% → 76%; `tcpudp.py`, which had
  no coverage of either round loop, went 25% → 78%.
- That the DSCP byte reaches the wire has **not** been verified — every code
  point is accepted without error, which is a weaker claim. Confirm with a
  capture before relying on a QoS result.

## [1.2.0] — 2026-05

- Headless / service mode (no GUI), driven from a JSON config.
- Atomic session save, load caps, `csv_safe` whitespace handling.
- Fixed `probe_path` dropping a hop's result on a non-clean TCP error.
- Coverage for geoip and route grow/shrink/trace.

## [1.1.1] — 2026-05

- Optimised the refresh hot path (~10× less per-tick CPU) via a single-pass
  `Hop.compute()`.

## [1.1.0] — 2026-05

- Persisted settings, per-target settings editing, pause/resume and
  copy-to-clipboard, webhook alert notifications, capped and rotating probe log.

## [1.0.0] — 2026-05

- Initial public release.

[1.9.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.9.0
[1.8.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.8.0
[1.7.2]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.7.2
[1.7.1]: https://pypi.org/project/pingerplot/1.7.1/
[1.7.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.7.0
[1.6.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.6.0
[1.5.2]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.5.2
[1.5.1]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.5.1
[1.5.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.5.0
[1.4.6]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.6
[1.4.5]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.5
[1.4.4]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.4
[1.4.3]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.3
[1.4.2]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.2
[1.4.1]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.1
[1.4.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.4.0
[1.3.3]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.3.3
[1.3.2]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.3.2
[1.3.1]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.3.1
[1.3.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.3.0
[1.2.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.2.0
[1.1.1]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.1.1
[1.1.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.1.0
[1.0.0]: https://github.com/jamesccupps/PingerPlot/releases/tag/v1.0.0
