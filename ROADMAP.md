# Roadmap

What's planned or been asked for, roughly in order. Ideas welcome as
[issues](https://github.com/jamesccupps/PingerPlot/issues/new?template=feature_request.yml).

## Next

1.4 (an installer and a portable zip, signed in-app updates, the notification area, Start with Windows, the
new window, a project page) and 1.5 (everything recorded, the History page, reroutes and DNS moves tracked, where
routers are and whose, the map's "where the trouble is") are done; see the [CHANGELOG](CHANGELOG.md). Next up:

- **winget and SourceForge** listings, as the sibling projects have, so `winget install PingerPlot` works. The
  SourceForge listing is ready to paste ([packaging/sourceforge](packaging/sourceforge/README.md)).

## Later, or if asked

- **History in the headless runner's reports**: the History page's routes and per-place verdict from the command
  line, for a scheduled check.
- **Service checks in final-hop mode**: BACnet ReadProperty (UDP 47808), DNS query time and HTTPS time to first
  byte, through the existing probe interface so statistics, alerts and logging work unchanged.
- **Path MTU discovery**: find the largest packet that gets through unfragmented, to catch MTU black holes on VPN and
  PPPoE links.
- **A metrics endpoint for headless mode** (Prometheus format, localhost only by default) for Grafana or Home
  Assistant.
- **A multi-hop network-namespace lab in CI**, so traces and reroutes are tested on every push, not just loopback
  and the first hop.
- **macOS** testing on real hardware (the backend is written for it but has never run on a Mac).
- Sub-millisecond RTT for Windows ICMP, which `IcmpSendEcho` reports in whole milliseconds.
- **IPv6 beyond experimental.** 1.9.0's IPv6 was tested against this computer's own address, not across real
  routers: a trace over a real IPv6 path checked against `tracert -6` comes first, then full TCP/UDP traceroute
  over IPv6, which needs an IPv6 capture tested as administrator.

## Not planned

- Raw sockets or Npcap for ICMP: needing no administrator rights and no capture driver is the point.
- Anything that changes the network it measures. PingerPlot only sends probes and reads replies.
