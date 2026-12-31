# PingerPlot

[![Latest release](https://img.shields.io/github/v/release/jamesccupps/PingerPlot?label=release)](https://github.com/jamesccupps/PingerPlot/releases/latest)
[![CI](https://github.com/jamesccupps/PingerPlot/actions/workflows/ci.yml/badge.svg)](https://github.com/jamesccupps/PingerPlot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Shows you *where* along a network path a connection goes wrong. Like `mtr` or WinMTR, PingerPlot finds every
router between you and a target and then keeps probing all of them, so loss, latency, jitter and a voice-quality
score build up per hop over minutes or days. A problem that starts at your gateway, your ISP's first hop, a peering
point or the destination shows up at that hop and every hop after it. It runs in the notification area, alerts you
when the destination degrades, and needs no administrator rights for ICMP.

**[⬇ Download for Windows](https://github.com/jamesccupps/PingerPlot/releases/latest/download/PingerPlot-Setup.exe)**
(`PingerPlot-Setup.exe`, Windows 10 or 11, 64-bit) ·
[Portable zip](https://github.com/jamesccupps/PingerPlot/releases/latest/download/PingerPlot-win64.zip) ·
[All releases](https://github.com/jamesccupps/PingerPlot/releases) ·
[Linux](#linux) ·
[Website](https://jamesccupps.github.io/PingerPlot/)

![PingerPlot in the dark theme: four targets on the left; the selected one is alerting, with its MOS, a red banner for loss and latency at the destination, a hop table where trouble starts at hop 4, and the destination's latency graph](site/images/hops-dark.png)

<sub>Demo mode: simulated paths with documentation addresses.</sub>

- **Every hop, all the time.** Each round is a full traceroute, so every hop gets current, average, median, 95th-percentile,
  best and worst latency, jitter and loss over time, not a single snapshot.
- **The path over time.** The Timeline draws every hop on one time axis: a latency step shows up as the row where
  the bars get tall, and stays tall for every hop after it.
- **Alerts that mean something.** Sustained loss, latency or a poor MOS at the *destination*, over a window you
  choose, never a router in the middle that just deprioritizes ICMP. A banner, a sound, a Windows notification and
  an optional webhook (Slack, Teams, ntfy, Home Assistant…).
- **Route changes, live.** A hop whose router changes, or a path that grows or shrinks, goes into the Events list.
- **Many targets at once,** each with its own settings, each a card with its hop count, loss, latency and MOS.
- **MOS**, the ITU-T E-model's 1 to 5 voice-quality score, for the destination: one number for "is this path good
  enough for a call".
- **ICMP, TCP and UDP probes**, DSCP marking (measure the path as voice or video traffic) and a fixed source address
  on a multi-homed PC.
- **Runs in the background.** Closing the window keeps every target monitored from the notification area; *Start
  with Windows* puts it there when you sign in.
- **Keeps a record.** Every probe to a size-capped CSV per target, sessions you can save, reopen and compare with
  a later run, and a CSV export of the hop table.
- **Signed downloads and updates.** The installer and the programs are code-signed by James Cupps. It checks
  GitHub once a day and installs a new version with one click, only if the download carries the release signature
  built into the app.
- **A headless runner** for a server or Task Scheduler, with a one-shot report mode for tickets.
- **Looks at home on Windows 11**, light or dark, following Windows, sharp at any display scale. Pure Python
  standard library, no third-party dependencies.

## Install

**Installer (recommended):** download
[`PingerPlot-Setup.exe`](https://github.com/jamesccupps/PingerPlot/releases/latest/download/PingerPlot-Setup.exe)
and run it.

- It installs for your Windows user only, with no admin prompt, into `%LOCALAPPDATA%\Programs\PingerPlot`.
- It adds a Start menu shortcut (and a desktop one if you tick it) and appears in **Settings → Apps** for
  uninstalling.
- The installer and the app are code-signed by **James Cupps**. If SmartScreen warns about a new release,
  **More info** shows that publisher. Each release lists the SHA-256 of every file in `SHA256SUMS.txt`.

**Portable:** download
[`PingerPlot-win64.zip`](https://github.com/jamesccupps/PingerPlot/releases/latest/download/PingerPlot-win64.zip)
and unzip it somewhere of your own, e.g. a USB stick or `%LOCALAPPDATA%\Programs`. It keeps its settings in its own
folder (that's what the `portable.txt` beside it does), and updates itself in place. Avoid `C:\Program Files`,
which it can't write to.

**Install with Scoop:** if you use [Scoop](https://scoop.sh) (its site has the one-line install if you don't):

```powershell
scoop bucket add jamesccupps https://github.com/jamesccupps/scoop-bucket
scoop install jamesccupps/pingerplot
```

It installs the portable zip with a Start menu shortcut, keeps its settings in `%APPDATA%\PingerPlot`, and puts
`pingerplot-headless` on your PATH. `scoop update pingerplot` updates it.

**Linux:** see [Linux](#linux) below: one `pipx` command.

**From source** (Windows, Linux, macOS): Python 3.10 or newer, nothing to `pip install`.
`git clone https://github.com/jamesccupps/PingerPlot`, then `python main.py`, or on Windows double-click
`PingerPlot.vbs` (no console window). See [Running from source](#running-from-source) for shortcuts and an elevated
logon task.

> **About antivirus warnings.** Some antivirus engines flag PyInstaller programs heuristically, and this one is a
> worse-than-average case: it calls into `iphlpapi` through `ctypes`, can open raw capture sockets and maps network
> paths, which is a fair description of both a diagnostic tool and something you wouldn't want running unasked. The
> files are built by CI from the tagged commit, signed, and tested before they're published. If you'd rather not
> run a downloaded program at all, run it from source: it's the same program.

### Linux

PingerPlot runs on Linux from Python, with nothing to compile and no dependencies beyond Tk. It needs Python 3.10
or newer and Tk, which most distributions package separately:

| Distribution | Tk |
|---|---|
| Debian, Ubuntu, Mint | `sudo apt install python3-tk` |
| Fedora, RHEL | `sudo dnf install python3-tkinter` |
| Arch, Manjaro | `sudo pacman -S tk` |
| openSUSE | `sudo zypper install python3-tk` |

Then, with [pipx](https://pipx.pypa.io/) (`sudo apt install pipx` on Debian and Ubuntu, `sudo dnf install pipx` on
Fedora, `sudo pacman -S python-pipx` on Arch), install it from [PyPI](https://pypi.org/project/pingerplot/) for your
user and start it:

```bash
pipx install pingerplot
pingerplot
```

In **Settings**, turn on **Show in the applications menu** to add it, with its icon, to your desktop's menu and
search, and **Start when you sign in** if you want it monitoring from sign-in. To update: `pipx reinstall
pingerplot` (the app checks once a day and says when there's a new version). To remove it, see
[Uninstalling](#uninstalling). Or skip pipx: `git clone` and `python3 main.py` works the same.

ICMP needs no root: it uses the kernel's unprivileged ICMP sockets, which most systemd-based distributions allow
by default. If PingerPlot says the ICMP backend is unavailable, it names the one `sysctl` to run.

What's different from Windows:

- There's no notification-area icon (Tk has no way to make one without extra packages), so closing the window
  quits. *Start when you sign in* opens it minimized instead.
- Alerts notify through `notify-send` (libnotify, on nearly every desktop) and ring Tk's bell (the desktop's
  alert sound, where it has one). Clicking a notification doesn't open the target.
- *Match the system* follows the desktop's light or dark setting (GNOME, KDE Plasma and others, through the
  freedesktop settings portal).
- Full TCP and UDP traceroute is Windows-only for now: it relies on a Windows raw-capture feature. ICMP, and TCP to
  the destination (*Destination only*), work everywhere.
- The headless runner is `pingerplot-headless`.

CI starts the app on Ubuntu on every push: the window's self-test, a probe of loopback, the pipx install, and
`desktop-file-validate` on its menu and autostart entries.

## Use

1. Type a host name or IP address in the box at the top left (your gateway, `8.8.8.8`, a server you care about)
   and press **Add**. Add as many as you like; each gets a card. A pasted web address or `example.net:443` is
   cut down to the host, in lower case. An IPv6 address works too ([experimental](#ipv6-experimental)): bare, in
   brackets with a port (`[2001:db8::1]:443`) or in a web address. Text that can't be a host is refused in red under the box, with the
   reason. A name already in the list selects its card.
2. Click a card to see that target: its status and MOS, then four views.
   - **Hops**: the table (address, hostname, location, network, loss, sent, last, average, median, 95th
     percentile, best, worst, jitter),
     rows amber or red on loss or high latency, over a latency graph whose axis gives the clock time at each end.
     Click a row to graph that hop; until you do, it follows the destination. Right-click a hop (or select it and
     press Return) for **Details…**: where it is by its name and by the IP database (each says which), whose
     network it's on, and every router seen at that hop in the last day.
   - **Timeline**: every hop stacked on one time axis, each with its newest value beside it. The caption gives
     the times it covers ("11:35 to 12:00 (25 min)").
   - **Map**: the path on a map, zoomed to fit, each router placed by its name when that names a city and by
     the IP database otherwise (see [privacy](#updates-and-privacy)), unless its round trip shows the place is
     wrong: a reply can't come from farther away than light in fiber travels in the time, so 1.1.1.1 answering
     in 3 ms isn't in Brisbane, and a router named `sto1.dc.example.net` answering in 1 ms, on a path that goes
     on through Boston, isn't in Stockholm. A router answering as fast as the one beside it, placed by its name,
     but put hundreds of kilometers from it by the database is doubted too. A place ruled out is left off, and
     Details says why; when it was the name's, the database's answer is used if it passes. The target's other
     routes from the last day are dashed underneath. Below it, **where the trouble is**: each place on the path, the
     delay it adds and the loss that starts there and carries to the destination (loss that stops at a router is
     that router ignoring pings, and isn't counted), with a one-line verdict. A router with no place (your own,
     often your ISP's first hop) is a row of its own, under its name or address. How the verdict decides is under
     [Reading the results](#reading-the-results).
   - **Events**: route changes, alerts raised and cleared, warnings. Click one to read it in full under the list,
     with its date. Ctrl+C, or **Copy** in its right-click menu, copies the selected events, a line each: date and
     time, type and text, separated by tabs. An event from another day shows its day in the Time column.
3. **Pause**, **Stop** and **Edit settings** are at the top right. Editing a target's settings restarts it with
   them, its live view starting over (what it recorded stays in History); changing only its label doesn't.
   **Label** in Edit settings gives a target a name of your own ("Front office router"), shown on its card above
   the address. The address is still what's probed and what History lists.
4. A target whose destination doesn't answer pings offers to check it with **TCP port 443** instead, in one
   click (Destination only: the trace of each hop needs ICMP, or administrator rights for TCP). **Not now** hides
   the offer until PingerPlot closes.

- **⋯** on a card, or a right-click, has *Edit settings…*, *Show history*, *Pause*/*Resume*, *Stop*/*Start* and
  *Remove…*, which asks first: the target's own settings are forgotten, and what it recorded stays in History.
  Right-click a hop for its details, or to copy its address, hostname or row. Ctrl+N goes back to the box.
- **Stop all**, above the target list, stops every target. **Start all** then starts exactly those again, each
  with its own settings and the paused ones paused, and leaves stopped the ones that already were; with nothing of
  Stop all's to put back, it starts every stopped target. Each shows only while there's something for it to do.
- **From the keyboard**: Tab moves through everything, with the focus outlined; Return or Space chooses a tab, and
  Left and Right move between tabs. In the target list, Up and Down change the target and the Menu key (or
  Shift+F10) opens its menu. In the hop table, Return, the Menu key or Shift+F10 opens the selected hop's menu;
  in Events, Ctrl+C copies the selected events and the Menu key or Shift+F10 opens the Copy menu. Ctrl+1 to
  Ctrl+4 open Hops, Timeline, Map and Events, and Ctrl+, opens Settings.
- **Settings** holds the defaults for new targets (probing, alerts, logging and webhooks) and the app's own
  options: theme, resuming your targets at start, Start with Windows, the notification area, notifications,
  alerting targets first in the list (on unless you turn it off) and updates. The mouse wheel scrolls the page there; it never changes a number box or drop-down.
- **⋯** at the top right: **Copy report** (the selected target as text for a ticket to your ISP: when, what the
  numbers cover, the hop table, whether the destination answers and where the trouble is), export the hop table
  as CSV, save a session, open one, compare with a saved one, check for updates, report a problem.
- The tray icon is gray when nothing is monitored and gets a red badge while a target is alerting. Click it to open
  the window; right-click for *Start all*, *Stop all*, *Start with Windows* and *Quit*.

## Reading the results

- **A router that says the destination can't be reached** ("destination unreachable") is named in Events, and
  the probe counts as lost. It isn't shown as a hop: it answers that for every probe that gets as far as it.
- **Loss at a hop in the middle while the destination stays clean is normal.** Many routers rate-limit or ignore
  the "TTL exceeded" messages they're asked to generate. Only loss that carries through to the destination (the
  last row) is a problem on the path.
- **Hops your targets share are probed once.** Targets that go out through the same first routers (your gateway,
  your ISP's) share one probe a round for each of those hops, instead of each sending its own. A gateway that
  rate-limits its "TTL exceeded" replies then stops showing loss at hop 1 that was only the gateway declining to
  answer 25 probes at once. A hop is shared only while every target using it has the same router there and at every
  hop before it, with the same source address, packet size, DSCP and reply timeout; a silent or load-balanced hop
  ends the shared part, and the destination is never shared. What that changes about the numbers:
  - At a shared hop each target's samples are the shared probes: one lost probe is a loss on every target that took
    it, and the targets' figures for that hop move together.
  - Each target still probes its shared hops itself, taking turns: once every 10 rounds, or once every N rounds when
    N targets (more than 10) share a hop, so the hop gets about one such check a round in all. A route change there
    that only one target sees shows on that target within about one round per target sharing the hop (about a
    minute with 25 targets at the default 2.5 s); that target then stops sharing from that hop on. Until then its
    numbers at those hops are the shared router's.
  - A hop's Details say "Probed: once for the N targets…" when its probe is shared. ICMP only; turn it off per target
    in Settings → Probing → **Probe shared hops once**.
- A latency *step* that appears at one hop and stays in every hop after it is where the delay comes in.
- **Where the trouble is waits for the evidence.** A loss figure is a count of lost probes, and one lost in three is
  "33%". So the Map's verdict says nothing until every hop that answers has 20 probes ("Where the trouble is shows
  after 20 probes at every hop (3 so far)"), and calls loss only when the destination's is at least 1% and more
  than chance would give (from none, that takes 4 lost probes). It names the place where most of the loss starts,
  with the hop where it begins, when the probes show that step clearly ("Loss reaching the destination starts in
  Chicago, US (hop 7, 12%)", or "starts at 192.168.1.1 (hop 1, 8%)" for a router with no place). Otherwise it
  names the first hop by which the loss has surely begun: "Loss reaching the destination (7%) starts at or before
  hop 6 (Dallas, US)", or "at hop 6" when the step into that hop is clear too. A destination that never answers
  has no loss to place: "The destination doesn't answer, so where loss starts can't be told". When other targets'
  loss starts at the same router, the verdict says so: the trouble is that router or something before it, often
  your own side. The table keeps the plain figures.
- **The live numbers cover each hop's last 600 probes**, about 25 minutes at the default interval. Once a hop has
  them, Sent stops growing, and the header says how far back the destination's go ("the last 25 min"). The
  [history](#history) has the rest.
- Sub-millisecond hops show as `<1`: the Windows ICMP API reports whole milliseconds.
- **Jitter** is the average change in RTT from one reply to the next (lost probes skipped): what a jitter buffer
  has to absorb, and what the MOS formula expects. A path that steps from a steady 20 ms to a steady 60 ms has a
  latency change, not jitter. (Before 1.3.3 this column was the standard deviation of RTT, which counted that step as
  jitter for as long as it sat in the window.)
- **MOS** runs from 1 to 5: 4.3 and up is excellent, under 3.6 is poor for a call.

## Alerts

**Settings → Alerts** (or a target's **Edit settings**): packet loss at or above X %, average latency at or above
Y ms, MOS at or below Z, over the last N probes. The window is what makes it "sustained": a single spike won't trip
a 20-probe window. `0` turns a check off. An alert raises when it crosses the threshold and clears by itself once
the path has stayed back under it for two windows' worth of rounds (at most 60): a path that sits at its threshold
is then one alert, not one a minute. Until it clears, the banner shows the live value marked "(recovering)". Both
go into Events, the banner, a notification (**Settings → Show a notification for alerts**), the
optional sound and the webhook. An alert's Events entry and webhook also say where on the path the trouble is, as
the Map does ("Loss reaching the destination starts in Chicago, US (hop 7, 12%)"), with each router placed by its
name, checked against the path's round trips; one with no place stands for itself ("starts at 192.168.1.1"). Until
every hop has 20 probes, or when nothing stands out, the alert leaves that sentence out.

Alerts and all-clears that come within three seconds of the first share one notification: one target reads
"example.net: alert" and the alert, several are counted and named ("25 targets alerting", "3 alerting, 2 back to
normal"), and on Windows a click opens the first target alerting. So a notification comes up to three seconds after
its alert.

Alerts judge the destination only, the one hop whose numbers aren't muddied by routers deprioritizing ICMP, and
only once it has answered, so a target that simply blocks ICMP never false-alarms. Such a target's card shows a
gray ring and "No reply from the destination", and the line under its name gives the last hop that does answer:
that hop's numbers are a router's, not the target's. (TCP with **Destination only** usually can check a target
that ignores pings, and the target offers it.) If it starts answering later, PingerPlot notices and says so in Events. The window counts only probes
since the destination took its current hop number: after a reroute, a hop's history can belong to a router that
held that TTL in the meantime, and its rate-limited "TTL exceeded" replies aren't the destination's loss. The hop
table still shows per-TTL statistics across responders, as `mtr` does.

**Webhook** (**Settings → Logging and webhooks**): an `https://` or `http://` address gets a POST when an alert
raises or clears, in the **Format** you pick:

- **Generic JSON**: `app`, `event` (`alert`, `clear`, `reminder` or `test`), `target`, `target_ip`, `text` and
  `time`, and for an alert `where`, the places on the path worst first, each
  `{place, hops, delay_added_ms, loss_starts_pct}`.
- **ntfy**: the text as the body, with a title, a priority (high for an alert) and tags.
- **Slack** (`{"text": ...}`), **Discord** (`{"content": ...}`, mentions disabled) and **Microsoft Teams** (an
  Adaptive Card, which the Workflows webhooks that replaced Teams' Office 365 connectors require; not tried
  against a real Teams).

**Send test** posts a marked test message and says whether it was delivered. **Remind me while an alert lasts**
(minutes; 0, the default, is off) re-sends a "still alerting" message to the webhook only. A delivery that fails is
a warning in Events naming only the host, never the full address (Slack, Teams and ntfy put the secret in the
path).

**When this computer loses its network** (sleep, a Wi-Fi drop, a cable out), every probe fails here, before it
reaches the path. Each target then logs one "This computer's network is down" warning and holds its alerts, and
says when the network is back. Those rounds go to the probe log but not into the statistics or the history, whose
chart shows a gap there.

## Probe modes

ICMP goes through the Windows IP Helper API (`IcmpSendEcho`, and `Icmp6SendEcho2` for IPv6), the same calls
`ping.exe` and `tracert.exe` use, which is why it needs no administrator rights. The others:

| Mode | Needs admin? | Use it for |
|---|---|---|
| **ICMP** | No | The default. Full traceroute and monitoring. |
| **TCP, destination only** | No | "Is this service up, and how fast?": a TCP handshake to a port (443, 3389, a device's web page). No per-hop trace. A port that refuses the connection is a failed check from a host that answers: it counts as loss, and Events and the alert say the port is closed. |
| **TCP / UDP, full traceroute** | **Yes** | IPv4 only. A per-hop trace where ICMP is blocked or deprioritized. Probes go out on a normal socket with `IP_TTL`; routers' "TTL exceeded" replies are captured on a raw `SIO_RCVALL` socket, which needs elevation: **⋯ → Restart as administrator** (also in the tray menu, Settings, and on a target that needs it). Windows asks first, naming the publisher; your targets carry on. |

Without admin, a full TCP/UDP traceroute is refused with a message rather than showing misleading all-timeout hops.
Its capture reads IPv4 only, so an IPv6 target in those modes is refused too, with the reason; a name set to Auto
(see [IPv6](#ipv6-experimental)) that also has an IPv4 address is probed over IPv4 instead, and Events says so.
Every probe goes to the port you set, TCP and UDP alike, so the trace follows the path that port's traffic takes.
An *open* UDP port stays silent and reads as a timeout, so prefer TCP for a definitive "the service is up".

> **One SYN per probe.** By default Windows resends an unanswered SYN after about a second, and answers a refusal
> by trying again twice before it tells the program, about 2 s. A handshake completed on a resent SYN would be
> timed from the first, so path loss would read as ~1,000 ms samples, and a closed port would take 2 s to show. On
> Windows each TCP probe is therefore one SYN (`SIO_TCP_INITIAL_RTO` with no resends): a lost SYN is a lost probe,
> and a closed port is reported when the refusal arrives. Linux can't be told to send only one SYN, so a handshake
> that needed a resent one counts as lost. A refused connection has no latency: it's a lost probe marked "port
> closed". On a Windows where the option doesn't take, TCP mode waits at least 3000 ms for a refusal to show, and
> says so in Events.

**ICMP for watching, TCP for checking.** For a target you leave running, use ICMP:

- **Path mixing.** A TCP traceroute sends each hop from its own socket, so each hop leaves from its own source
  port. Routers that spread traffic over parallel links (ECMP) pick the link from the addresses and ports, so
  neighboring hops can take different links and the hop list can join two paths into one. Paris traceroute
  prevents that by keeping every hop's ports the same, which takes raw TCP sends, and Windows forbids those.
- **ICMP is steadier, not immune.** ICMP mode uses one identifier for a whole round. Each probe's sequence number
  still changes the checksum some balancers hash, but a new port per hop splits far more often.
- **It can look like an attack.** TCP mode sends a SYN to the target's port for every hop of every round. Intrusion
  detection that ignores the TTL can take that for a SYN flood.

Use TCP to check a particular service, or to trace a path that blocks ICMP.

### DSCP and source address

**DSCP** (Settings → Probing) marks each probe with a DiffServ code point, so a path with QoS can be measured as the
class you care about rather than as best-effort: 46 is EF (voice), 34 AF41 (video), 26 AF31 (signalling), 0 best
effort. The low two bits of the ToS byte are ECN and are never touched.

> ICMP mode marks through the IP Helper API and is the mode to use for this. Windows **silently ignores** `IP_TOS` on
> an ordinary socket unless the `DisableUserTOSSetting` registry value is cleared, so a TCP/UDP run may go out
> unmarked while `setsockopt` reports success: confirm with a capture before drawing a conclusion from one. That
> the byte reaches the wire hasn't been verified here; every code point is accepted without error, which is a
> weaker claim.

**Source address** (Settings → Probing) pins the outgoing interface on a multi-homed PC, to ask what a path looks
like *from a particular VLAN*. An address the PC doesn't have is refused at start, in every mode (so are `0.0.0.0`
and `::`, which pin nothing: leave the field blank to let the system choose), as is a source of the other IP
version from the target's, and one that
disappears mid-run makes each probe report `ERROR_INVALID_NETNAME` rather than silently falling back to the default
route. A silent fallback is the dangerous outcome: the numbers look fine and describe a path you didn't ask about.

Both are recorded in the status line, the report header, the CSV export header and the saved session: a marked or
pinned run measured something different from a plain one.

### IPv6 (experimental)

**Experimental in 1.9.0.** The IPv6 code has been tested against this computer's own address and against
fakes, not yet across real routers (see the status at the end of this section). Each run over IPv6 says so once in
Events. If a trace looks wrong, compare it with `tracert -6` (`traceroute -6` on Linux and macOS) and please
[open an issue](https://github.com/jamesccupps/PingerPlot/issues).

**IP version** (Settings → Probing) chooses which of a host name's addresses to probe. **Auto** takes the first
address the system's resolver gives, in the order it prefers them (RFC 6724), which is the one other programs try
first, so the probes go where your traffic goes. **IPv4** or **IPv6** asks for that version only. An address typed
as the target is probed as typed, whatever the setting. The version is chosen when the target starts: if a VPN brings
IPv6 up mid-run, restart the target to follow it. Following a name that moves stays within the version being probed.

Over IPv6, ICMP traces every hop, with no administrator rights: on Windows through the IP Helper API's IPv6 calls
(`Icmp6SendEcho2`), on Linux and macOS through unprivileged ICMPv6 datagram sockets. TCP checks the destination
only; full TCP/UDP traces stay IPv4 (see [Probe modes](#probe-modes)). The ICMP packet size is capped at 1452 bytes
for an IPv6 target, the most a 1500-byte link carries in one packet, since IPv6 routers never fragment; a larger
setting is lowered and Events says so. A router answering from a link-local address keeps its zone where the system
gives one (an interface name on Linux; Windows gave none in testing).

> Browsers fall back to IPv4 within a fraction of a second when IPv6 doesn't answer (Happy Eyeballs). PingerPlot
> doesn't: on Auto, a name whose IPv6 path is broken shows the broken path. That is usually what you want to see,
> but it isn't what a browser would experience.

Honest status: tested live against `::1` on Windows (ICMPv6, TCP, a closed port, no route) and, in CI, on Linux.
Routers' replies (hop limit exceeded, unreachable, administratively prohibited) are tested only against fakes: no
trace over a real multi-hop IPv6 path has been checked yet, whether Windows puts the hop limit and DSCP on the wire
over IPv6 isn't confirmed, and nothing has run on macOS. Reports from a real IPv6 network are welcome.

## History

Everything PingerPlot measures is kept, with nothing to set up: every probe and the router that answered it,
per-minute loss, latency and jitter for each hop and router (and hourly summaries of the same, kept for years),
every event (alerts, reroutes, DNS moves, warnings),
and which route each target was on, when. It goes into one SQLite database on this computer (see
[Where it keeps things](#where-it-keeps-things)), shared by the window and the headless runner.

- **Reroutes, not noise.** A hop whose router changes and stays changed for 3 rounds is a reroute: one event that
  names the hops that moved. A hop that takes turns between routers (load balancing over parallel links) is noted
  once and not reported again. A route that comes back is recognized as the one seen before.
- **A name that moves is followed.** A target given by name is looked up again every 5 minutes. If the address
  being probed is no longer among the answers, Events says so once. PingerPlot moves to the new address, and traces
  the route to it, when the old one stops answering or has been out of the answers for an hour. Not sooner: big
  services answer with a few addresses out of a larger pool, a different few each time, and following each one
  would start the target over every few minutes. Round-robin DNS that only rotates the order isn't a move.
- **Settings → Recording**: turn it off, choose how long to keep probes (7 days), minute summaries and events (a
  year), hourly summaries (10 years; made from the minute summaries two hours after each hour ends), and a size
  limit (1 GB). Past the limit the oldest of whichever kind takes the most room goes first, Events
  say so once a session, and **Stored in** shows how far back probes and summaries really go. At 25 targets, 1 GB
  holds about a day and a half of probes: raise it, or record fewer probes, to keep more. **What to record** picks which parts are kept.
  **Open folder** shows the file; **Clear history** empties it. Changes apply at once, to running targets too.
- **Robust.** Writes happen on their own thread, so probing never waits on the disk. If PingerPlot crashes, it
  loses about the last second of probes and events (longer during the hourly clean-up of a big file) and the
  summary of the minute in progress; when Windows shuts down or signs you out, the window writes that minute
  first. A power cut or a crash of Windows itself can lose the last couple of minutes: the file is only forced to
  disk every so often, which keeps a busy history from writing to it all the time. A run that a crash or a restart left open ends where its record stops, so
  its route isn't credited with the time after it.
- **When the file can't be written.** A file that's read-only, locked by another program, or on a full or failing
  disk is left as it is. The target's Events say which, and PingerPlot tries again by itself, after 20 seconds and
  then less often, up to every 5 minutes, and says "History recording is on again". While another program holds
  the file, what's measured waits in memory and is written once it can be. If a write fails partway, that moment's
  probes and events are lost, but runs, route changes and minute summaries (up to an hour of them) are written once
  writing works. Only a file SQLite reports as damaged is set aside, as `history.sqlite3.damaged-<date>`, and a new
  one started. The webhook address is never written to the file.

**The History page** (next to Targets) shows what a target did over a span of time: the last hour to the last year,
stepped back and forth with **Earlier** and **Later**, or opened from a target's right-click menu (**Show history**).

- A chart of the destination's latency and loss (or, for a destination that never answered, the last hop that
  does, and it says so), with the route in use drawn as a numbered color band above it and reroutes and alerts
  marked. The line is each bucket's average, with a band from the best reply to the worst, so a spike inside a
  long bucket isn't averaged away; time nothing was monitoring (between runs, before the first, after the last) is
  shaded grey and the line doesn't join across it. Hovering reads out the moment under the pointer. A range of 25
  days or more is read from the hourly summaries, so a year loads in under a second.
- **Where the trouble was** over the range, in the same words as the live Map.
- **Routes**: each route taken in the range, how long and what share of the time, and the destination's latency
  and loss while on it, so the bad path stands out.
- **Hops**: every router that answered at each hop and how it did, so "which router?" has an answer. Pick a hop
  to graph it instead of the destination.
- **Events**: alerts, reroutes, DNS moves, warnings and notes, filtered by kind and searched.
- **Export…**: a report on the range as one HTML file for a ticket (the target and range, a summary, where the
  trouble was, the chart, the routes and when each was in use, the hops and the events; nothing in it is fetched
  from anywhere, and it prints on a light page), or the range's events, minute summaries or every probe as CSV.

The file is plain SQLite (tables `runs`, `probes`, `minutes`, `hours`, `events`, `routes`, `segments`), so any SQLite tool
can open it too.

## Sessions, logs and comparing runs

- **Probe log** (Settings → Logging and webhooks): every probe of every round to CSV, with a round number, so "did
  every hop spike in the same round?" is a one-line filter. Each target writes its own file (`probe.csv` becomes
  `probe_<target>.csv`), capped at 25 MB with one backup, so a run of weeks can't fill the disk. A rollover that
  fails (the file is open in Excel) is reported and retried, not silently repeated. A name without a full path goes
  in `PingerPlot` in your Documents folder (a portable copy: `logs` beside its settings), and the line under the box
  shows each target's whole path. Documents is often synced by OneDrive, which then uploads a file that grows all
  day: give a full path elsewhere to keep it out.
- **⋯ → Save session… / Open a saved session…**: the whole run as JSON, every sample included, to look at later.
- **⋯ → Compare with a saved session…** diffs the live path against one you saved earlier, per hop. A hop whose
  router changed is **rerouted**, with no latency difference: subtracting one router's latency from another's isn't
  a number that means anything.
- **⋯ → Export hops as CSV…**: the hop table with the destination's MOS, under a header recording the interval,
  timeout, probe mode, packet size, sample count and time window, so two exports can be compared rather than
  guessed at.

## Updates and privacy

PingerPlot sends probes to the targets you add and nowhere else, and reads nothing on your network beyond the
replies. It talks to three other places:

- Your DNS server, for each hop's hostname (**Settings → Look up hostnames**), and every 5 minutes for a target you
  gave by name, to notice when it moves.
- [ipwho.is](https://ipwho.is), for where each public router is and whose network it's on (the Location and
  Network columns, Details, History and the map): each public hop's address only, the destination's included,
  never a private, LAN or carrier-NAT one. Each router is asked about once a month (answers are kept in
  `lookups.json`), one at a time, at most 500 requests a day that get a reply. When the service can't be reached, or
  its replies aren't answers (a filter's block page), lookups wait a minute after five failures in a row, then
  longer, up to an hour, and the Map says so. **Settings → Look up where routers are** turns it off; then only the
  **Map** asks, while it's on screen: leaving it, or minimizing the window to the taskbar or tray, stops the asking
  and drops what was waiting. A router's city is also read from its name (`chcgil`, `dfw01`, `Dallas1`), which
  sends nothing.
- GitHub, once a day, for this project's `latest.json` (installed, portable and pipx copies, never a git
  checkout; turn it off in **Settings → Updates**). Nothing is downloaded until you click **Install**; a pipx copy
  is only told to run `pipx reinstall pingerplot`. An installed copy then runs the new installer
  silently and restarts; a portable copy swaps its program files in place and restarts, and puts everything back
  if that fails. Your targets resume either way. Running as administrator, it says a new version is out but
  doesn't install it: start PingerPlot normally to install (the download waits in your own temp folder, where
  any program running as you could swap it before it ran elevated).

Plus the webhook address, if you set one. The history stays on this computer. It sends nothing about you or your
PC anywhere. **⋯ → Report a
problem…** opens a GitHub issue form with the version filled in, which you edit and send yourself.

The [privacy policy](https://jamesccupps.github.io/PingerPlot/privacy/) has the details: what each of these is sent,
what a webhook alert carries and how its address is stored, what's kept on this computer and for how long, and how
to turn off or delete each part.

## Where it keeps things

- `%APPDATA%\PingerPlot\` holds `settings.json` (your targets, each with its settings, and the app's options),
  `update.log`, `error.log` (errors, and when PingerPlot started and quit; the headless runner's is
  `headless-error.log`), the history in `history\history.sqlite3`, and `lookups.json` (where routers are, kept a
  month).
  On Linux and macOS it's `$XDG_CONFIG_HOME/PingerPlot`, usually `~/.config/PingerPlot`.
- A portable copy keeps them beside `PingerPlot.exe` instead. Delete `portable.txt` to make it use `%APPDATA%`.
- On Linux, the menu and sign-in entries are `~/.local/share/applications/pingerplot.desktop` and
  `~/.config/autostart/pingerplot.desktop`, and the icon they use is in `~/.cache/PingerPlot`.
- Probe logs go where you put them. One named without a full path goes in `PingerPlot` in your Documents folder
  (`Documents\PingerPlot`, wherever Windows keeps Documents; on Linux, the XDG documents folder), made when it's
  first needed, or for a portable copy in `logs` beside its settings. Saved sessions go wherever you put them.

## Headless runner

For unattended monitoring on a box with no desktop session: the same engine without the window, each target
logging to its own size-capped CSV. `pingerplot-headless.exe` is beside `PingerPlot.exe` in either kind of install;
from source it's `python -m pingerplot.headless`.

```
pingerplot-headless.exe --init monitor.json   # write a starter config, then edit it
pingerplot-headless.exe monitor.json          # run it (Ctrl+C to stop)
pingerplot-headless.exe --version
```

The config is JSON: an optional `status_interval` (seconds between status lines; `0` is silent), a `defaults`
block, and a `targets` list where each entry may override any default:

```json
{
  "status_interval": 60,
  "defaults": { "interval": 2.5, "alert_loss_pct": 20, "alert_latency_ms": 250 },
  "targets": [
    { "target": "dns.example.net", "log_path": "logs/dns.csv" },
    { "target": "192.168.1.1", "log_path": "logs/gateway.csv", "final_hop_only": true,
      "webhook_url": "https://hooks.example/abc" }
  ]
}
```

Relative `log_path`s resolve next to the config file, and the folder is created if it's missing. A `log_path` in
`defaults` would put every target in one file; when several targets resolve to the same path, each gets its own
`<name>_<target>.csv` instead (and the runner says so). To run it at sign-in or boot, point a **Task Scheduler**
task at `pingerplot-headless.exe C:\path\to\monitor.json` (or `pythonw.exe -m pingerplot.headless …` from source).
On the task's **Settings** tab, clear **Stop the task if it runs longer than 3 days**: it's on by default, and it
ends the runner without a word. Anything that keeps the runner from starting (a typo in the config, a wrong path to
it, a target with a bad option) is written to `headless-error.log` in the settings folder, since no one sees the
console.
Besides the status lines, it prints every event as it happens: alerts raised and cleared, route changes, and
warnings such as a probe log it couldn't open or a webhook that wasn't delivered.

It records into the same [history](#history) as the window, so the window shows what it measured. A `recording`
object in the config changes that: `"recording": {"enabled": false}` turns it off, and `probe_days`,
`summary_days`, `hour_days`, `event_days` and `max_mb` set how much is kept, as in Settings → Recording. What it leaves out
follows the window's **Settings → Recording**, read from the history file itself, so the two agree.

Targets in one config share probes of the hops they have in common, as in the window; `"share_hops": false` in
`defaults` or a target turns it off. The window and a runner on the same PC don't share with each other.

`"ip_version"` (`"auto"`, `"ipv4"` or `"ipv6"`) in `defaults` or a target picks which of a name's addresses to
probe, as in [IPv6](#ipv6-experimental). An IPv6 target may be written bare or in brackets.

A target whose name doesn't resolve at start, the normal case for a task that runs at boot before DNS is up, is
**restarted automatically**, the delay backing off from 30 s to 5 minutes while it keeps failing. Restarts are
logged and shown in the status lines.

### One-shot reports

For a ticket, a scheduled check, or a before/after around a change: collect a fixed number of rounds, print a
table, and exit.

```
pingerplot-headless.exe monitor.json --report 20
pingerplot-headless.exe monitor.json --report 20 --report-csv out.csv
pingerplot-headless.exe monitor.json --report 20 --baseline last-week.json
```

The exit status is `0` only if every target reached its destination, so a scheduled job can branch on it without
parsing the output. The table names the probe mode, interval, timeout and any DSCP or source binding. `--baseline`
diffs against a session saved in the window (**⋯ → Save session…**), which turns "what does this path look like" into
"is it worse than it was":

```
example.net: now vs last-week
  route 3 -> 4 hops; 1 hop rerouted; 1 worse
  Hop  Address            Loss%     +/-   Avg ms     +/-  Verdict
  --------------------------------------------------------------------------
    1  192.168.1.1          0.0    +0.0      1.2    +0.0  same
    2  203.0.113.14         0.0    +0.0     18.4   +16.9  worse
    3  203.0.113.71        12.5              9.7          rerouted 203.0.113.9 -> 203.0.113.71
    4  198.51.100.20        0.0              9.9          new
```

## Platform

**Windows 10 and 11: tested**, and the only platform with a download. The ICMP backend (`icmp.py`) uses the Win32
IP Helper API, so it needs no admin rights and no capture driver.

**Linux: tested in CI** (see [Linux](#linux) for installing it). **macOS: implemented, untested on a Mac.** Both run
from source. `icmp_posix.py` uses
unprivileged `SOCK_DGRAM`/`IPPROTO_ICMP` sockets, the same technique `mtr` uses, and `icmp.ping()` dispatches to it,
so the engine, window and headless runner don't know which backend answered.

A traceroute on POSIX takes two mechanisms where Windows takes one. The echo reply arrives on the socket; the
router's "TTL exceeded" does **not**, because on Linux it's an *error* about the datagram we sent rather than a
message addressed to us, and it goes to the socket's error queue (`IP_RECVERR` + `recvmsg(MSG_ERRQUEUE)`). macOS
has neither and delivers it as an ordinary readable message. Both paths are implemented. IPv6 works the same way
on ICMPv6 sockets (`IPV6_RECVERR` on Linux).

On Linux each reply is timed by the kernel (`SO_TIMESTAMPNS` on the echo reply and on the error-queue message), not
by Python reading the clock after `recv` returns: a probe thread has to win the GIL back first, so anything else
busy in the process (a Timeline redraw holds it for tens of milliseconds) would otherwise be reported as network
latency and feed the alerts and MOS. macOS, and the TCP/UDP modes everywhere, still time in user space. macOS also
makes no promise that a socket only sees replies to its own echoes, so every reply is matched to its probe by
sequence number (and a router's error by the echo header it quotes back).

On Linux the unprivileged socket, ICMPv6 included, is gated by a sysctl. If PingerPlot reports the backend
unavailable, it names this:

```bash
sudo sysctl -w net.ipv4.ping_group_range="0 2147483647"
```

Honest status: packet building, error-queue decoding, reply matching and status mapping are unit-tested on every
platform. On the Linux CI runners the live socket path runs on every push (echo replies from loopback, a TTL-1 probe
answered by the runner's real first hop, and the kernel-timestamp timing under a busy Python thread), and CI fails
if those tests would skip. An external review for 1.3.3 reported a correct trace, and correct reroute detection,
across a four-router network-namespace lab. It hasn't yet run across a long real-world path on physical hardware,
and nothing has run on macOS. Smoke-test it before trusting a trace:

```bash
python -m pingerplot.selftest 8.8.8.8
```

Bug reports from a real Linux or macOS box are very welcome.

## Running from source

| | |
|---|---|
| `PingerPlot.vbs` | Double-click launch, no console window. |
| `Setup.cmd` | A menu: launch, launch elevated, make shortcuts, remove the old elevated logon task, status. |
| `python main.py` | From a terminal, which stays open to show errors. |

```powershell
.\launch.ps1 -CreateShortcuts    # Desktop and Start menu shortcuts
.\launch.ps1 -Elevated           # start it as administrator (UAC asks), for full TCP/UDP traceroute
.\launch.ps1 -UninstallAutostart # remove the elevated logon task an older copy set up
.\launch.ps1 -Status
```

The app's own **Start with Windows** starts it unelevated at sign-in, which is all ICMP and TCP to the destination
need. For full TCP/UDP traceroute, start it elevated when you need it: `-Elevated`, or right-click a shortcut and
choose **Run as administrator**. Both run the Python the `py` launcher resolves to now, found unelevated, with `-E -s`
(so a per-user `PYTHONPATH` and user site-packages don't run elevated), and the UAC prompt names that Python. An
elevated copy takes no log path from `settings.json`, which any program running as you can edit; set one in that
session if you want the probes logged. The saved paths stay in the file, unopened, for the next normal start. So
an empty log box in an elevated window means "not used this session": logging can't be turned off for good there.

> **The elevated logon task (`-InstallAutostart`) is retired** as of 1.4.3. It started PingerPlot as administrator at
> every sign-in with no prompt, and a program running unelevated as you could steer it: register a Python under
> HKCU for the `py` launcher to pick, or edit `settings.json` so the elevated app wrote files where it chose. If an
> older copy set one up, `.\launch.ps1 -UninstallAutostart` (or Setup.cmd option 4) removes it.

`pip install .` also registers `pingerplot` and `pingerplot-headless` commands.

## Troubleshooting

| What you see | Fix |
|---|---|
| Something went wrong, or PingerPlot quit or stopped recording | `error.log` in the settings folder (above) has the error and when PingerPlot started and quit. Web addresses in it are cut to their host, so it's safe to attach to an issue. |
| Loss at a hop in the middle | Usually normal: that router rate-limits the replies it generates. Only loss that reaches the destination row is a problem. |
| "Full TCP/UDP traceroute needs Administrator" | Click **Restart as administrator** beside it (or ⋯ → Restart as administrator), or use ICMP, or TCP with **Destination only**. From source, `launch.ps1 -Elevated`. |
| "Full TCP/UDP traceroute is Windows-only for now" (Linux, macOS) | Use ICMP, or TCP with **Destination only**. |
| "PingerPlot's window needs Tk" (Linux) | Install the package it names for your distribution (see [Linux](#linux)). |
| A target shows "Name not found · trying again" (or "No network route", "Nothing answers") | It couldn't start, usually because PingerPlot was started before the network was up. It tries again by itself: after 30 seconds, then less often, up to every 5 minutes. The line under its name and Events have the full reason. |
| A target shows "No reply from the destination" | The target itself has never answered; the hops listed are the routers on the way that did. It may be down, or it may ignore pings: try TCP with **Destination only** on a port it serves (443, say). |
| No notification for an alert | **Settings → Show a notification for alerts**, then Windows' *Settings → System → Notifications* for PingerPlot, and Do not disturb. |
| The window is gone | It's in the notification area: click the tray icon. Starting PingerPlot again also brings it back, on Linux too (one copy runs at a time). |
| "Windows protected your PC" | **More info** should show the publisher, James Cupps, then **Run anyway**. |
| "The probe log couldn't roll over" in Events | The CSV is open in another program, usually Excel. It keeps appending and tries again a minute later. |
| Where's the probe log? | A name without a full path goes in `Documents\PingerPlot` (a portable copy: `logs` beside its settings). The line under the log box in Settings, or in a target's **Edit settings**, shows the whole path. |
| "History recording is off: can't open … another program has it locked" (or "it is read-only") | The history file was left as it is, and PingerPlot tries again by itself, up to every 5 minutes, then says "History recording is on again". A lock often clears by itself (the window and the headless runner share the file, and each cleans it up once an hour); otherwise close whatever else has it open, or make it writable. |
| The Map says "lookups paused: can't reach the lookup service" | ipwho.is can't be reached: offline, or a filter blocks it. Lookups wait a minute, then longer, up to an hour, until one is answered. Places already found are kept. |
| "Where the trouble is shows after 20 probes at every hop" | Normal for a new target: the verdict waits for 20 probes at every hop (see [Reading the results](#reading-the-results)). A hop newly added to the path starts that count again. |
| The update didn't install | Details are in `update.log` in the settings folder. The previous version keeps running; the release page always has the full installer. If the headless runner runs from PingerPlot's folder (a Task Scheduler task), stop it first: Windows won't replace a program that's running, and PingerPlot says so rather than start an update that can't finish. |
| "ICMP backend unavailable" on Linux | `sudo sysctl -w net.ipv4.ping_group_range="0 2147483647"` (see [Platform](#platform)). |

## Uninstalling

- **Installed:** quit PingerPlot (right-click its icon in the notification area → **Quit**), then **Settings → Apps →
  Installed apps → PingerPlot → Uninstall**. That removes the program, its shortcuts and its Start with Windows
  entry. Your settings and history stay in `%APPDATA%\PingerPlot`, so a reinstall picks up your targets; delete that folder if
  you don't need them.
- **Portable:** turn off **Start with Windows** in Settings *first*, then quit and delete the folder. The folder holds
  the settings too. Start with Windows is a registry entry, not a file in the folder, so deleting the folder first
  leaves Windows trying to start a missing program at every sign-in. If that happened, delete the `PingerPlot` value
  under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.
- **Scoop:** turn off **Start with Windows** first, then `scoop uninstall pingerplot`. Your settings stay in
  `%APPDATA%\PingerPlot`.
- **From source:** turn off Start with Windows, then delete the clone and `%APPDATA%\PingerPlot`. If an older copy set
  up the elevated logon task, `.\launch.ps1 -UninstallAutostart` removes it.
- **Linux:** turn off **Show in the applications menu** and **Start when you sign in** in Settings (that removes both
  `.desktop` files), then `pipx uninstall pingerplot`. Delete `~/.config/PingerPlot` (settings) and
  `~/.cache/PingerPlot` (the icon) if you don't need them.

A download that was interrupted can leave a `PingerPlot-update-<version>` folder in `%TEMP%`. The next update removes
it, or delete it yourself.

## How it works

Route discovery walks the IP TTL upward and reads the "TTL exceeded" replies, the standard traceroute primitive.
On Windows, ICMP is sent through the IP Helper API (`IcmpSendEcho` in `iphlpapi.dll`, `IcmpSendEcho2Ex` with a
source address) via `ctypes`. That API runs in user space, so unlike raw-socket tools it needs **no administrator
rights and no packet-capture driver**. The TTL is set per probe through `IP_OPTION_INFORMATION`, and a router that
drops the packet answers with `IP_TTL_EXPIRED_TRANSIT` and its own address: that's the whole trick.

Each round probes every hop at once on a small thread pool, so a round takes about one timeout rather than the sum.
Targets in one window share one probe a round for the hops they have in common (`sharedhops.py`).
Statistics are kept per TTL in a ring buffer; the window reads immutable snapshots every 700 ms and redraws a
graph only when its data changed. Every round is a full traceroute, so a hop whose responding address changes is a
reroute, and a path that grows or shrinks is seen within a round. MOS is a simplified ITU-T G.107 E-model from the
destination's latency, jitter and loss. IPv4 and IPv6: over IPv6 the hop limit takes the TTL's place, and Windows
sends through `Icmp6SendEcho2`.

## Building and development

```
python -m pytest                       # ~40 s, offline; the GUI too (xvfb-run -a on Linux)
python scripts/demo.py                 # the real app against a pretend network
python -m pip install --require-hashes --only-binary=:all: -r packaging/requirements-build.txt
python packaging/build_windows.py      # dist\: the program folder, the zip, and with Inno Setup 6 the installer
```

The pure logic (statistics, address encoding, status handling, MOS, the alert state machine, ICMP error decoding,
baseline comparison) is covered on every platform; the Win32 calls are guarded behind `sys.platform`. The TCP/UDP
round loops run against a mock router (`tests/mock_router.py`): a loopback socket standing in for the capture
socket, fed router-shaped ICMP errors, so `select()`, `recvfrom()` and the timeouts are the real code paths. The
window is tested against the real `App`, with `%APPDATA%` redirected first so a test can never touch a real target
list. The updater is tested against releases in a temporary folder, its Ed25519 code against RFC 8032's vectors.

CI runs the suite on Windows and Linux for Python 3.10 to 3.13 (on Linux a live POSIX test that would skip is a
failure), then builds the Windows release files, runs the built app's self-test, installs, self-tests and uninstalls
the installer, and has a copy update itself to the build. A version tag (`v1.4.0`) builds, tests, signs and
publishes the release. The release workflow's build job is read-only, only a job that installs nothing holds the
signing key, and only one that runs nothing but `gh` can publish; every action is pinned by commit SHA and the
build tools by hash, all enforced by tests. [CLAUDE.md](CLAUDE.md) has the architecture, the release process and
what was learned along the way; [ROADMAP.md](ROADMAP.md) what's planned; [CONTRIBUTING.md](CONTRIBUTING.md) how to
help.

## License

MIT: see [LICENSE](LICENSE). The libraries inside the Windows build are listed, with their licenses, in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

PingerPlot is an independent hobby project, not affiliated with or endorsed by any commercial network-monitoring
product. It is a **read-only diagnostic**: it sends probes and reads replies, and never writes to or reconfigures
anything on the network.
