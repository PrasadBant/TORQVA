# Wi-Fi outage analysis, 10 Dec 2026 (RIG-1, phone hotspot "OnePlus 12")

Evidence read after the 3.3.3 to 3.3.4 over-the-air update. Nothing here is a claim about the motor; no port was opened for it.

## What the board reported
* Counters at 22:19 (boot 21:17:36, uptime 3737 s): `wifi_disconnects` 177, `absent_network_scans` 171, last reason `network not found` (201), `links_since_boot` 4.
* `wifi_disconnects` was incremented by every absent-network scan as well as by real association losses, so 171 of the 177 were scan misses with nothing connected; about 6 were real losses. From 3.3.5 an absent scan is counted only as an absent scan.

## What the laptop's Windows WLAN-AutoConfig log shows (Microsoft-Windows-WLAN-AutoConfig/Operational)
Both laptop adapters lost "OnePlus 12" at the same moments the board did:

| Hotspot gone | Hotspot back | Board link gap (backend `wifi_link.events`) |
|---|---|---|
| 21:25:00 | 21:31:34 | 21:25:04 to 21:31:45 |
| 21:34:14 | 21:37:44 | 21:34:19 to 21:37:47 |
| 21:41:36 | 22:18:39 | 21:41:41 to 22:18:55 |

The board relinked 3 to 16 s after the hotspot returned. Its uptime was continuous across all three gaps. These gaps are the hotspot disappearing (the phone), not a board or firmware fault; the board's "network not found" was correct.

## The 21:11:59 to 21:17:45 gap is different
No laptop Wi-Fi event in that window (the hotspot was up). The board was confirmed by its own self-test at 21:11:24, went silent about 36 s after its restart (last data about 21:11:51), and its next boot at 21:17:36 reported `reset_reason` power-on (esp reset code 1), with uptime restarting. A panic, a watchdog, a brown-out or a software reset report differently, and a hang would have been reset by a watchdog within seconds. So the supply was removed. Whether it was a power bank's low-current cut-off, a cable, or something else is NOT VERIFIED. The firmware is not shown to be fault-free by this: the coredump partition was not read (that needs the USB cable, which was unplugged), and 3.3.3 and 3.3.4 differ only in the version string, so a regression from the update is not indicated.

## Drops before 21:17
20:58:55 (130 s link), 21:02:13 (162 s) and 21:11:21 (OTA restart) have no laptop-side event. 21:02 coincides with moving the board from USB to its own supply. 20:58 is unexplained.

## Software changes
Diagnostics counter fix and gateway rediscovery (docs/hardware/WIFI_SETUP_GUIDE.md). Neither can fix a phone that switches its hotspot off: check the phone's hotspot auto-off and battery-optimisation settings.
