# Changelog

All notable changes to **Watch Dogs Go** are documented in this file.
Format inspired by [Keep a Changelog](https://keepachangelog.com/).
This project follows [Semantic Versioning](https://semver.org/) — currently in
the `0.x` series, meaning the API and on-disk format may still change between
minor versions.

---

## [Unreleased]

---

## [0.17.0] - 2026-12-31

### Added
- **Reply to a specific message in WDGWars #general.** Up/Down now move a
  selection cursor over the chat entries (the whole message, including its
  wrapped lines, highlights). Enter on a selected message with an empty input
  arms a reply; the quoted message is previewed above the input, and sending
  prepends a one-line `↪ author: quote…` so the context travels with the reply.
- **@mention from a message.** Ctrl+N on the selected message inserts
  `@author`, taking the real author from the message body (hub-relayed
  #general lines arrive under the `WDGWars` bridge name, so the author is
  parsed out of the text rather than the sender field).
- **Mesh picker jumps straight to a running chat.** Opening Mesh Messaging
  while a stack is already up now goes directly to the conversation instead of
  re-asking for the stack; Ctrl+R in the chat re-opens the picker (both
  MeshCore and Meshtastic).

### Fixed
- **#general messages parked on the propagation node now arrive.** The game
  only ever set the propagation node for *sending*; it now also pulls queued
  messages from it (shortly after connecting and every ~150 s) and re-announces
  its delivery address over TCP (~every 15 min and after a reconnect), so a
  message the hub stored on the node instead of delivering directly is fetched
  rather than silently missed.
- **Long chat messages wrap instead of being cut off.** Entries longer than the
  panel width now flow onto indented continuation lines (capped, with an
  ellipsis) rather than being clipped at the right edge; incoming control
  characters can no longer overrun the next line.
- The `↪` glyph is baked into the chat font, so reply quotes (ours and the
  web client's) render instead of degrading to a dot.

---

## [0.16.4] - 2026-12-31

### Fixed
- The game no longer crashes shortly after the system-status (preflight) screen.
  The 0.16.3 status readout called the module-level `_disp()` text helper, but a
  local variable of the same name elsewhere in the main loop made Python treat
  `_disp` as a local throughout `main()`, so the status line raised
  `UnboundLocalError` the first time a status message was drawn (on ADS-B
  activation, or at startup when a status was already pending). The local is
  renamed, a second redundant name-shadow is removed, and a static scan now
  guards against this whole class of shadowing regression before release.

---

## [0.16.3] - 2026-12-30

### Fixed
- Chat and status text now render Polish and European letters (ł ą ę ś ć ż …),
  dashes and punctuation as real glyphs. Every font is baked with an extended
  codepoint set (ASCII + Latin-1 + Latin Extended-A + common punctuation)
  instead of ASCII-only, which previously drew `?` for anything outside ASCII.
- Incoming WDGWars / mesh messages are sanitised to a single line before
  drawing: embedded newlines and control characters no longer let one message
  overdraw the next row, and a codepoint with no glyph degrades to `·` rather
  than `?`. The local input bar is unchanged (already ASCII-filtered).

---

## [0.16.2] - 2026-12-28

### Changed
- Device Watch find pop-ups are now a large panel in the right third of the map
  area, with an animated per-category illustration (camera, tracker, drone,
  camera glasses, Flipper, BLE toy) and full live info: device name, why it was
  recognised, a signal meter, a GPS-tag marker, confidence dots, a LOST flag for
  a separated tracker, and a countdown. The panel is information only: a footer
  points to where to act on the device (ADDONS > Device Watch > NEARBY) and
  lists the actions available there ([H] guide / fox hunt, and [R] ring for a
  separated tracker). [P] still toggles the pop-ups on or off.

---

## [0.16.1] — 2026-12-28

### Added

- **Device Watch pop-ups.** When the scanner finds something worth a glance — a camera, a tracker, a drone, camera glasses, a Flipper Zero or a Bluetooth adult toy — a small card now slides in at the top-right telling you what it is, on whatever screen you are on. A short blip comes with a find and a longer one with an alarm (a lost tracker). Each device shows once; the same one under a new address is not repeated. Turn the cards off or on with `P` on the Device Watch screen (they stay off until you turn them back on); muting the game's sounds mutes their blip.
- **Device Watch now recognises Bluetooth adult toys** (Lovense, We-Vibe, Magic Motion, Kiiroo, Satisfyer and others), by their vendor signatures from public sources. Such a find is discreet: a plain pop-up and a log entry, no alarm and no map marker.

---

## [0.16.0] — 2026-12-28

### Added

- **Device Watch: the game tells you what is around you.** While the game runs it listens for Bluetooth devices in the background, with nothing to switch on, and recognises trackers (AirTag and other Find My tags, SmartTag, Google Find Hub, Tile, Chipolo), drones that broadcast Remote ID, camera glasses, body and licence-plate cameras, Flipper Zero, serial modules, beacons, headphones, watches, phones and more. ADDONS > Device Watch lists them with the reason for each guess.
  - **Alerts** for the ones that matter, such as a tracker that is away from its owner, and a louder one when the same tracker travels with you.
  - **Fox hunt** any device with `H`: warmer, colder, right here.
  - **Make a lost tracker ring** with `R`. Offered only for trackers that report being away from their owner and support it (AirTag, Find My, Find Hub). This follows the published specifications and has not been tried on a real tag yet, so tell us how it goes.
  - **Watch** or **ignore** a device with `W` / `I`, and browse the log of what was seen.
  - **Every find is tagged with its GPS position** when there is a fix: the place where its signal was strongest, with the accuracy. The device card shows it, and cameras, drones, camera glasses, hacking tools and lost trackers get a marker on the map (cameras for 30 days, the rest for a day). `I` on the device card hides one.
  - **One device, one entry.** Phones, tags and glasses change their address every few minutes; when the game can tell that it is still the same one, it keeps one entry, one history and one alert, and a hunt goes on. What cannot be told apart is counted together in the log.
  - It steps aside by itself when something else needs Bluetooth or when you press STOP, and comes back once the game is idle. `O` on its screen turns it off for good.
  - The log stays on your device (`loot/devices.db`) and is never uploaded. Old entries are deleted: other people's phones after 2 days, recognised devices after 30.
- **Radar view.** `G` now cycles three views: map, radar, clean. The radar view turns the map off and keeps the range rings, compass and sweep on a dark screen, with or without ADS-B running. Captured networks show as small blips there. The clean view is the old map-off view, now one more press away.

### Changed

- **One reward per network.** A network or Bluetooth device earns its XP once per session, as soon as it is saved, whether a scan or wardriving found it first. Repeating the same scan no longer pays again.
- **The game uses less battery.** The screen is redrawn only as often as needed (20 or 30 times a second when no key is pressed, 60 while you use the keyboard), and a map that stands still is drawn once and reused. On a uConsole CM5 with the map standing still, the compute module went from 3.46 W to 2.94 W; it needs 2.6 W with the game closed. With the keyboard in use the same map now runs at 60 fps instead of 39.
- **Fewer disk writes while wardriving.** New networks are still written at once. So are the first position and the first name of a network. A stronger signal of a network that is already saved is written within about 10 seconds instead of rewriting the whole file each time, so a sudden power cut can lose only the last seconds of such updates.
- **STOP also silences the proximity radio.** Turn it back on in ADDONS > Proximity or with `O` on the Prox Radar screen. After a restart it follows your saved choice.
- **ADS-B scope:** the rings stay centred on you when you pan the map, they are drawn as smooth circles, and they go below 1 km when zoomed in.

### Fixed

- **Bluetooth helpers no longer stay behind when the game crashes or is killed.** They kept scanning in the background and used battery until a restart. Now they end by themselves within a few seconds.
- **A full or failing disk no longer costs data silently.** Networks, first positions, XP and badges the disk refused are kept in memory and written as soon as it works again; the game says so, and warns before you quit with unsaved data. An update or a restore waits until everything is saved. Backups and uploads write the newest data first, and a backup made while driving no longer cuts a file in half.
- **XP and badges earned before the first capture of a fresh install are no longer lost** when the first session starts.
- **A wardrive file cut off by a power loss is repaired.** The damaged record is set aside in `wardriving.csv.damaged` instead of swallowing the networks saved after it.
- **Backup and restore are safer.** A backup is confirmed only once it is really on the card, a file the restore would refuse is left out and named, mesh settings can be restored on their own, and a restore that fails keeps your previous undo copy.
- **Proximity files moved out of the shared `/tmp`.** Another account on the device could have used them to freeze the game. They now live in a private folder.
- **Proximity and other Bluetooth features no longer fight over the adapter.** Turned on during a Bluetooth scan, it starts when the scan ends.

---

## [0.15.5] — 2026-12-25

### Fixed

- **WDGWars Sync notices when the portal stored only part of a session.** The portal could answer "received" and still leave out new networks from a batch, and the game marked the session as uploaded anyway. Such a batch now stays in the queue and is sent again on a later sync, up to 3 times. After that the game tells you and stops sending it; the session itself stays on your device.
- **Networks lost since December 9 get another chance.** Some sessions re-sent with 0.15.3 or 0.15.4 before December 25, 03:06 UTC were turned away by the portal, and some earlier uploads were stored only in part. The portal is fixed. After this update the game puts the sessions that may be affected back in the queue once, asks the portal what it is missing and sends only that. Networks the portal already has are not counted twice. Sessions deleted from the device cannot be recovered.
- **A session counts as uploaded only with a clear confirmation.** An empty or contradictory answer from the portal keeps it in the queue, and networks recorded while an upload was running are no longer skipped when the recording ends before the portal answers.

**What to do:** update, start the game and run **WDGWars Sync** once. Many sessions may show up in the queue; those the portal already has are skipped quickly.

---

## [0.15.4] — 2026-12-25

### Fixed

- **The start command printed by the one-line installer works.** The installer told new players to run `sudo ./run.sh` and created a desktop icon that did the same, but the game had no such file (`./run.sh: command not found`). There is now a `run.sh` in the game folder, so that command and existing icons work after an update. The icon also gets its picture back. `sudo` is not needed; the launcher asks for it. If the game never started for you, run the one-line installer again. (Reported by treddoc.)

---

## [0.15.3] — 2026-12-25

### Fixed

- **WDGWars Sync re-sends networks the portal may have lost.** From December 19 (16:28 UTC) to December 24 (23:34 UTC) the portal confirmed uploads but stored no WiFi/BLE networks, and the game marked those sessions as uploaded. The portal is fixed. After this update the game puts the sessions that may be affected back in the queue once; run **WDGWars Sync** to send them (stopping a Cluster wardrive also uploads the queue). If the local sync log does not reach back to December 19, all uploaded sessions with networks are offered again. Networks the portal already has are not counted twice. Sessions deleted from the device cannot be recovered.
- **The list of uploaded sessions is saved safely.** An interrupted write or a full disk no longer damages it, and starting a second sync during an upload can no longer forget a session that was just confirmed.

---

## [0.15.2] — 2026-12-23

### Fixed

- **Fleet key import now accepts what you can read off a phone.** A uConsole has no camera and no shared clipboard with a phone, so a player types the key by hand — but the phone's export screen only showed the QR code and the 8-character *fingerprint*, which looks like a key and is not one. Typing the fingerprint gave a bare "key must be 32 hex chars". Import now accepts the bare 32-hex key with or without the `WDGFLEET1:` prefix (any case), ignores space/dash grouping, and when the value looks like the fingerprint (8 or 16 hex) it says so instead of a plain length error. (Reported as #16.) The companion phone apps are being updated to also show the full `WDGFLEET1` line as readable text.

---

## [0.15.1] — 2026-12-23

### Fixed

- **Host BLE no longer needs a WiFi card to be available.** BLE → host was gated on a host WiFi card being detected, so a bare uConsole (its own CM5 Bluetooth, no extra card) could not route BLE to the host. BLE availability is now detected independently from the CM5 Bluetooth controller; the other functions (WiFi scan/wardrive, handshake, deauth) still require a host WiFi card. An explicit BLE → host choice always stays on the CM5 adapter and never silently swaps to the ESP32.

---

## [0.15.0] — 2026-12-23

### Added

- **Host WiFi card: scan once.** The plain **WiFi Scan** now honours the radio matrix. With an AC1200 (or any host card) routed to WiFi in **SYSTEM > Radio**, it runs a one-shot `iw` scan straight into the network list — SSID, channel, signal, security — with no wardrive and no GPS. The card is no longer limited to wardriving.
- **BLE wardrive on the uConsole's own Bluetooth (experimental).** The BLE source can now be the CM5's own Bluetooth adapter (BlueZ) instead of only the ESP32 / an external node. Receive-only (it listens for advertisements, never connects or pairs), feeds the same live map + loot log. Set BLE → host in **SYSTEM > Radio**; it is flagged *experimental* and wants field reports, especially from AC1200 users.
- **Discoverability for the radio matrix.** A map hint points you to **SYSTEM > Radio** when a host card is present but WiFi still runs on the ESP32, a subline on the Radio screen explains host-card routing, and the menu tips now say which radio each scan/wardrive uses and that GPS is optional.

### Fixed

- **Wardrive "all" no longer drops BLE when a host WiFi card is used.** Selecting the host card for WiFi used to make an *all-bands* wardrive return before the BLE source ever started; WiFi and BLE are now routed independently and both run.
- **Stopping a wardrive now stops every source.** A mixed (host card + ESP32 node) wardrive could leave the ESP32 node streaming after STOP; the stop now tears down the host WiFi scanner, the host BLE scanner and the node together.

### Notes

- Default behaviour is unchanged for a setup with only an ESP32 / node: WiFi and BLE scan and wardrive exactly as before. The new paths engage only when you route a function to a host card in SYSTEM > Radio.

---

## [0.14.0] — 2026-12-22

### Added

- **Quansheng UV-K5 radio companion (receive-only).** A UV-K5 on the WDGWARS firmware, plugged into the programming cable, turns the game into a receive-only companion: a **VFO** with a live S-meter and band presets, a 2 m **spectrum scanner**, an **APRS** station list that drops heard stations on the map, and a received message/bulletin feed. Remote-tune from the game; the game also mirrors a tune made on the radio. Nothing is transmitted — the cable session is receive-only by design.
- **APRS compose form (preview only).** Message / bulletin / status frames with a live **TNC2 preview** and callsign validation; **SEND** stays disabled on purpose (groundwork for a future callsign + transmit-capable firmware), so it never keys the radio.
- **Honeycomb map aggregation** for dense loot fields: nearby captures bin into wall-sharing hexagons, with an AUTO mode for dense fields. **[M]** toggles the loot layer.

### Changed

- **Map performance.** raylib buffer reuse, cached hex geometry, and an incremental cluster index — O(visible) instead of O(all ~17k points) — so a large loot history no longer stalls the map.

### Security

- **Hardened the UV-K5 receive parser against untrusted input**: bounded reassembly buffer, clamped sweep counts, overflow-safe frequency/position decoding, a hard station cap with oldest-eviction, and a decoder that never raises. No transmit path, no secrets — both verified.

---

## [0.13.3] — 2026-12-07

### Fixed

- **Map: the avatar no longer jumps to the "wrong" street when the GPS fix drops.** The map now remembers your last known position (persisted across fix drops and restarts) and holds the avatar there, instead of snapping to the median of your captured points — the street where most of your loot was collected.
- **Mesh chat: Meshtastic nodes now appear in the chat node list** (and on the map when they report a position). The node scan reads `nodesByNum`, so a peer you are already messaging — or a node heard via telemetry/position before its NodeInfo — shows up instead of "Nodes (0)".
- The incoming mesh-message toast is suppressed while the chat window is open (you already see the message in the thread).

### Added

- **MeshCore self-advert** so nearby peers discover your node: **Ctrl+A** announces now, **Ctrl+O** toggles periodic auto-advert (default **off**). A position is only put on the air when your GPS fix is current, and it is rounded for privacy.

### Changed

- Key hints in the LoRa stack picker and the MeshCore region window are now cyan and larger, matching the mesh chat; the picker window was widened so the hint fits inside the modal.

---

## [0.13.2] — 2026-12-07

### Added

- Map navigation: when you pan away from your GPS fix, the map now shows the ground-truth distance to the fix above the proton line.
- Map screen: a prompt to press **[R]** on the main map when the map engine is unloaded.

### Changed

- Device status badges (**GPS / LoRa / SDR / USB**) now read the **live AIO rail state**, so they match what the AIO v2 app shows instead of only the in-game signal. Without an AIO board the badges fall back to the in-game state as before; the USB rail stays forced on so the ESP32 is present.
- Mesh chat: the bottom hint is larger (15 px) and cyan, so it is readable.

### Removed

- The dead raster basemap (39 MB) left over after the switch to WMP vector maps.

---

## [0.13.1] — 2026-12-03

- Map navigation polish.

---

## [0.13.0] — 2026-12-03

- Offline vector maps (WMP) with an in-game downloader.

---

## [0.12.14] — 2026-12-02

- **[R]** key to reinstall Python dependencies, ahead of the offline-maps release.

---

## [0.12.13] — 2026-12-02

Multi-Card Monitor: a live access-point counter on every card, and a screen that is easier to read.

### Added

- Multi-Card Monitor: every card shows **APs NOW / TOTAL**, the unique access points it heard in the last 20 s / since the test started. The counter runs in every test; **[W]** only decides whether the observations are also saved as wardrive rows. Without [W] nothing is saved and the observations never leave the card's receiver.

### Changed

- Multi-Card Monitor is easier to read: the key legend is a 2 x 5 table at 17 px (key in magenta, action in light text; top row for the cards, bottom row for the test), the region / 5 GHz listen-only notice has its own centred row, the second line of each card and the hints are larger, and the bottom block (legend, hints, plan panel) is laid out from measured heights so nothing overlaps at large text sizes.
- "0 disabled" channels are no longer shown in red (zero is fine). The raw "RX n obs" readout is replaced by the AP counter; a card that cannot count with [W] off says so quietly ("AP count n/a").
- Python 3.11 or newer is now the documented requirement; `setup.sh` warns on older versions. The Multi-Card receive (AP counter, **[W]**) now also works on Python 3.11 and 3.12 (64-bit systems).

### Fixed

- The game no longer closes when the TAB menu stays open on an item long enough for its description to appear (a regression in 0.12.11 and 0.12.12).

### Security

- The per-card table of recently heard access points is bounded, so a flood of spoofed beacons cannot grow it without limit.
- System tools (`iw`, `ip`, `lsusb`, `pinctrl`) run only from the system directories with a clean `PATH`; `setup.sh` pins a safe `PATH` when it runs as root.
- The Multi-Card "card in use" check fails closed when the process list or a command line cannot be read, also recognises hostapd `bss=` interfaces, and runs again right before every change to a card (a hostapd or wpa_supplicant started in the meantime stops the start).
- Settings files (`ui.json`, `radio.json`) are read only as small regular files (no links, no FIFOs) and a file the game will not read is never overwritten; a malformed text size no longer stops the game from starting.
- Extras hub running as root: a fixed cache directory and fixed accounts, which environment variables can no longer change.
- More key and identity files the game writes at run time (MeshCore, Reticulum, proximity, WPA-sec results) and their copies are git-ignored and blocked by the pre-commit secret guard, which now scans the full staged files (binary ones too) and stops a commit when it cannot read what is staged.

---

## [0.12.12] — 2026-12-01

### Changed

- Update Game (and the other companion screens): the OUTPUT panel only appears when there is output, with a bigger, coloured header and bigger lines. An empty panel with a tiny dim "OUTPUT" label was hard to read and looked like an error.


## [0.12.11] — 2026-12-01

### Fixed

- The game always fits its window. On a desktop with a panel (e.g. Parrot OS / MATE) the 1280x720 window ran past the bottom of the screen, so the chat input in Mesh Messaging and the bottom status lines were hidden (typed text only showed up after ENTER). The window is now resizable, is maximized into the free screen area when it does not fit, and the whole frame is scaled into it, letterboxed. On the uConsole (exactly 1280x720) nothing changes. `WDGO_NO_AUTOFIT=1` turns the automatic maximize off.


## [0.12.10] — 2026-11-30

### Added

- Menu: SYSTEM > USB shows a green **ON** when the AIO USB power rail is on, like GPS / LoRa / SDR. The rail state is read in the background (at most every 5 s, only while the row is on screen) and updated at once when you switch it.


## [0.12.9] — 2026-11-30

### Added

- Map: a service tray in the bottom-left corner shows an icon for every background service that is running (ADS-B with the aircraft count, 433 scanner / capture / hunter, emergency radio, LoRa mesh, cluster, multi-card monitor, Dragon Drain, MITM, proximity, PipBoy watch, Flipper, Monster RF). It never goes under the top bar or the map's top-left panels: with many services it switches to two columns, then to icons only. It replaces the old RADIO sprite.
- Menu: every background service and toggle now shows its state: running items are lit with a green **ON** (Cluster Wardrive, Dragon Drain, MITM, Mesh Messaging, Flipper, Monster RF, PipBoy Watch, Proximity, GPS / LoRa / SDR power), Multi-Card shows **TEST**, Mute shows **MUTED**, and 433 Beep and Text size show their current value.


## [0.12.8] — 2026-11-30

### Added

- ADS-B (and the other SDR modes) show that they are running: the menu item is lit with a green **ON**, like in the old version, and the bottom status bar shows a pulsing **ADS-B ON** badge with the live aircraft count (with a position / all heard). The status bar no longer shows the meaningless `/0` after the ADS-B count.


## [0.12.7] — 2026-11-30

### Changed

- HUD: the total XP next to the level bar (top right) is bigger, bold and bright. It was small and dim and hard to read on the uConsole screen.


## [0.12.6] — 2026-11-30

### Fixed

- Multi-Card Monitor: coverage counts only the standard 20 MHz channels. Some drivers (rt2800usb, e.g. Alfa AWUS051NH) also list 40 MHz centre numbers (38, 46, ... 151, 159) and Japan's channel 14; no card is tuned to those, so they showed as NOT COVERED and pulled the coverage down (76 % instead of ~100 %).


## [0.12.5] — 2026-11-30

### Fixed

- Multi-Card Monitor: a card still managed by NetworkManager can be taken on systems whose udev gives network devices no `ID_PATH` (seen on Parrot OS). The start was refused with "NetworkManager's wlanX is another device". The card is now also proven by NetworkManager's device UDI, which must equal the interface's own sysfs path.


## [0.12.4] — 2026-11-30

### Added

- Multi-Card Monitor: cards on the in-kernel `rt2800usb` driver (RT2870 / RT3070 / RT5370 / RT5572, for example the Alfa AWUS036NH) are supported. Before, they were listed as "candidate" and could not be picked.


## [0.12.3] — 2026-11-30

### Fixed

- Multi-Card Monitor: 5 GHz can be picked on every card again, whatever card was plugged in first. The monitor now also listens on DFS and no-IR channels (it only receives, never transmits). Before, with no regulatory country set (region `00`), all 5 GHz channels were no-IR, so a card could only be pinned to 2.4 GHz until another card's driver happened to set a country.
- Multi-Card Monitor: the screen shows the regulatory region; under `00` (world) it says how to set your own country.


## [0.12.2] — 2026-11-30

Layout fixes for the larger text sizes, from a player's screenshots.

### Fixed

- TAB menu: a long item description no longer runs off the top of the screen. It stays inside its box and scrolls by itself (pause, then line by line), or manually with **[** / **]** or **PageUp / PageDown**; the box shows which lines are visible.
- Multi-Card Monitor: card rows no longer overlap. Columns follow the chosen text size, and the PIN / PREFERRED / ACTIVE / driver labels moved to the second line of each card; the plan summary and header stay inside the screen.
- Confirmation dialogs (restore, delete, missing dependency, Multi-Card start / switch / forget preferred / driver) keep their lines apart at every text size.
- A few on-screen texts showed an empty box instead of a dash.

## [0.12.1] — 2026-11-29

Bigger text everywhere, and the Extras hub works without any manual step.

### Added

- **SYSTEM > Text size** (hotkey **t**): NORMAL / LARGE / XL, applied live and saved per device in `~/.wdgo/ui.json`. **LARGE is the new default.** The `WDGO_UISCALE` environment variable still overrides it.

### Changed

- Every screen lays out by the chosen text size: the map HUD, status bar and terminal, the TAB menu, the Extras hub (list, details card, wrapped messages), the Multi-Card Monitor, captured data, scan results, mesh chat, the quit dialog and the other modals no longer overlap or run off-screen.

### Fixed

- Extras hub: on an install updated with *Update Game* / `git pull`, the hub now creates its unprivileged `wdgo-hub` system account by itself on first use (no password, no login, no home folder) instead of showing a red "needs the system account" line.

## [0.12.0] — 2026-11-29

This release turns the Multi-Card Monitor into a working (still experimental) feature: several USB Wi-Fi cards at once, a band split between them, access-point observations to the wardrive and switching cards while it runs. Menus and the update window are easier to read.

### Added

- Multi-Card Monitor test mode (SYSTEM > Multi-Card Monitor): picked USB cards (MT7921AU, RTL8812AU) go to monitor mode and hop channels. A separate root supervisor owns the cards and puts each one back exactly as it found it on stop, on quit, after a crash or after an unclean exit (journal in `/run/watchdogs-ng/radio/`). Nothing is transmitted.
- **[W]** saves access-point observations (BSSID, name, security, frequency, signal) from beacons and probe responses to the normal `wardriving.csv`, GPS-tagged. No client data and no raw frames are kept.
- **[P]** band pins: cards pinned to the same band share it in blocks (two cards on 2.4 GHz get channels 1-7 and 8-13), up to 4 per band.
- Preferred host card: a one-card test that runs makes that card the preferred one (also used by the normal host Wi-Fi scan); **[X]** forgets it. A missing preferred card is reported instead of silently using another radio.
- Switching while a test runs: pick another set and press **[ENTER]**; the old cards are put back first, the wardrive session continues.
- **[D]** loads the in-kernel driver for a supported card that has none (until reboot), e.g. RTL8812AU with `rtw88_8812au`.
- Power warning before starting two or more cards on uConsole power; a start is refused while the board reports under-voltage.

### Changed

- Larger text in the TAB menu and in the update window; the changelog in the update window wraps to the screen width and scrolls with UP/DOWN.
- Map HUD readability: overlays get dark backings, status chips no longer run under the profile badge, mode tags stay readable over map labels, the zoom and cluster hints are brighter.

### Fixed

- Extras hub: the unprivileged `wdgo-hub` system account it downloads with is now created by `setup.sh`; on an install updated with `git pull`, press **[A]** twice in the hub screen to create it (it used to show only a red "needs the system account" line and an empty list).

### Security

- The root-side multi-card code trusts its state directory only when it is root-owned and closed to others, reads other processes' configuration only safely (and treats anything undecidable as "card in use"), ends a hung helper only through a verified process handle, writes `radio.json` privately and atomically, and runs system tools from system directories only.

### Removed

- The static `LoRa:IDLE` text in the status bar (the header shows the real LoRa state) and the duplicate `[TAB] MENU` overlay.

## [0.10.6] — 2026-11-24

This release expands offline map coverage and identifies device models on the proximity radar.

### Changed

- Filled approximately 590 blank basemap tiles in the dark ctOS style, adding about 12 MB. Tiles use English labels where the bundled Latin font supports them.

### Added

- Added a backward-compatible BLE Service Data tag for the hardware model. Fleet scanners can identify a uConsole, and older parsers ignore the tag.

## [0.10.5] — 2026-11-23

This release fixes session logging, BLE process cleanup and radar updates.

### Fixed

- Updated `_mc_on_node` to accept the public key passed by the LoRa manager. MeshCore adverts now reach loot, the map and WDGWars. Incoming channel messages and direct messages are saved to loot.
- Stopped both proximity BLE child processes on exit. When one process fails, the radio supervisor stops its partner before restarting the pair.
- Saved incoming and outgoing WDGWars `#general` messages to loot and added delivery failures to the chat log.
- Populated the contacts store used by the CONTACTS panel and its counter with MeshCore nodes.
- Capped the MeshCore log, WDGWars chat log and Meshtastic message list.
- Updated the UI to take snapshots of the aircraft, 433 MHz sensor and emergency-reader dictionaries before iterating, preventing radar flicker and dropped contacts during background updates.

## [0.10.4] — 2026-11-23

The offline map now supports panning and displays English place names.

### Changed

- Re-rendered the dark ctOS basemap with the map style's `text-field` set to `name:en`. Names outside the bundled font's Latin glyph set may appear without labels.

### Added

- Added arrow-key panning and a `0` shortcut to recenter the map and reset zoom. The avatar tracks its geographic position and stays visible at the pane edge.
- Reserved the arrow keys for navigation while the loot, cluster, data or proximity screen is open.

## [0.10.3] — 2026-11-23

The radar expires stale contacts and the HUD displays low-battery warnings based on pack voltage.

### Fixed

- `poll()` now calls `SDRManager.prune_stale()` each frame. The method checks a snapshot every few seconds and removes aircraft after 60 seconds and 433 MHz sensors after five minutes.

### Added

- Read `voltage_now` to trigger a terminal warning below approximately 3.45 V and re-arm it above 3.65 V. The HUD shows the live voltage and turns the battery indicator red on warning. The Status screen includes a BATT line.

## [0.10.2] — 2026-11-22

Setup now handles distribution-specific radio packages and fullscreen startup on the uConsole.

### Fixed

- Made optional `meshtasticd` installation non-fatal. Setup selects the matching Debian or Raspbian repository for Debian, Raspberry Pi OS, Raspbian, Kali and Parrot, and skips the step on Ubuntu and DragonOS.
- Added an idempotent labwc window rule that starts the game fullscreen on the rotated DSI panel. Setup backs up `rc.xml` before applying the rule.

## [0.10.1] — 2026-11-22

Fresh clones and in-game updates now include the offline world map.

### Fixed

- Corrected the `.gitignore` exclusion and bundled `basemap.mbtiles` (approximately 28 MB, zoom levels 0–6). The map centers on the GPS position once a fix is available.

## [0.10.0] — 2026-11-20

This is the first public release of the raylib-based Next-Gen build.

### Added

- Added EXTRAS, a sandboxed mini-app platform for browsing, installing, rating and running reviewed extras. The hub catalogue is signed offline with a hardware key and displays official extras in green.
- Added Cluster Wardrive with the uConsole XIAO as an ESP-NOW core for parallel scanning by Marauder V8 nodes, with node adoption, coverage radar and per-node health.
- Combined MeshCore and native Meshtastic in one LoRa picker with shared chat and map markers.
- Added an offline ctOS world basemap layer beneath map markers.
- Added RTL-SDR tools for ADS-B tracking and KML export, 433 MHz scanning, 433 Hunter direction finding, 433 Capture recording (`.cu8` and Flipper-compatible `.sub`) and emergency-radio reception.
- Added host WiFi card support and per-function ESP32, host or automatic radio selection for scanning, wardriving, handshakes, deauthentication and BLE.
- Added WDGWars pairing by code, Chase the White Rabbit objectives, a HUD for rank, team and territory, and stable per-device identity.
- Added a loot session journal with date browsing, file previews and single-file backup and restore.
- Added BLE proximity radar using rotating identities and a protocol shared across the WDGW firmware family.

### Changed

- Relicensed the project under PolyForm Noncommercial 1.0.0.
- Updated the README with the Next-Gen installer, features and hub links. The classic build remains available as a secondary option.

### Fixed

- Restored AIO rail power when enabling GPS. `ensure_gps` powers the rail for wardrive and cluster modes.
- Counted distinct ICAO codes for the session aircraft total.
- Treated empty responses, HTML and login redirects as pending WDGWars uploads.

## [0.9.14] — 2026-10-07

Game updates are available from the SYSTEM menu.

### Added

- Added a launch-time update check and HUD notification. **Update Game** runs `git pull` and prompts for a restart. Loot and saves are excluded from Git.
- Documented in-game, terminal and installer update paths in the README.

### Changed

- The version check fetches the checkout's own `origin/<branch>` and compares commits against the upstream used by the updater.

## [0.9.13] — 2026-06-04

Wardrive uploads can recover from transient HTTP 413 responses.

### Added

- Added up to three retries in `plugins/wardrive_upload.py`, after 1, 5 and 30 seconds. Each attempt signs a fresh nonce. A successful retry resumes totals, badge sync and normal `_mark_uploaded` handling.
- Logged persistent HTTP 413 failures and kept the session in the pending queue for the next upload. A different HTTP status ends the 413 retry loop immediately.

## [0.9.12] — 2026-06-04

The Captured Passwords screen and loot totals filter diagnostic events out of credential records.

### Fixed

- Updated the `passwords` and `et_captures` counters in `watchdogs/loot_manager.py` to count lines containing `received post` or `form submission`, case-insensitively.
- Restricted `_load_all_captures` in `watchdogs/app.py` to entries that parse as POST form data. Existing sessions are rescanned at launch without rewriting their logs.

## [0.9.11] — 2026-05-08

Map downloads now check for a Stadia Maps API key before starting.

### Changed

- Updated `_start_map_download()` in `watchdogs/app.py` to call `_load_stadia_key()`. If the key is empty, the game displays setup instructions and skips the download worker.
- Updated the `download_tiles()` docstring and throttling comment in `watchdogs/tile_manager.py` to identify the Stadia Maps Alidade Smooth Dark tile source.

## [0.9.10] — 2026-05-02

Offline tile downloads are available through Stadia Maps.

### Added

- Added `_load_stadia_key()` and updated `_tile_url()` in `watchdogs/tile_manager.py` to read `STADIA_API_KEY` from `secrets.conf` and construct Alidade Smooth Dark tile URLs. Updated the User-Agent.
- Enabled the `_dl_map` handler in `watchdogs/app.py` and removed the WIP label from **Download Map**. Pressing `m` again cancels the active download.
- Documented `STADIA_API_KEY` in `secrets.conf.example`.

## [0.9.9] — 2026-05-02

The loot screen now tracks aircraft, and wardrive uploads allow longer processing times.

### Added

- Added `save_adsb_aircraft()` to `watchdogs/loot_manager.py`. It appends each distinct ICAO code once per session to `adsb_aircraft.csv`, writes the header on first use and syncs the file to disk. The format is compatible with `_parse_adsb` in the upload plugin.
- Updated `_scan_session_dir`, `_recalc_totals` and `_rebuild_db` to include the `adsb` count in all-time totals.
- Connected the `aircraft_new` event in `watchdogs/app.py` to the loot writer to record callsign, position, altitude, speed and heading.
- Added an Aircraft row to both loot columns. ALL-TIME uses synced aircraft totals with a local fallback, and THIS SESSION uses the live SDR count.

### Fixed

- Increased the request timeout in `plugins/wardrive_upload.py` from 30 to 90 seconds for both uploads and rate-limit retries.
- Added handling for `TimeoutError` and `OSError` that logs a warning and marks closed sessions as uploaded. The active session stays pending.

## [0.9.8] — 2026-04-26

The upload log distinguishes newly imported aircraft from aircraft already seen.

### Changed

- Updated `plugins/wardrive_upload.py` to display `aircraft_already_seen` alongside `aircraft_imported` on success. A missing `aircraft_already_seen` field defaults to zero.

## [0.9.7] — 2026-04-26

The game accepts serial bridges exposed as character devices outside `/dev/`.

### Fixed

- Added `_looks_like_serial(path)` in `watchdogs/__main__.py`. It recognizes `/dev/*`, `COM*` and paths that `os.stat()` resolves to character devices, including symlinks to PTYs.

## [0.9.6] — 2026-04-24

Wardrive sync keeps the recording session eligible for upload as new data arrives.

### Fixed

- Centralized completion tracking in `_active_session_name()` and `_mark_uploaded(session_dir)` in `plugins/wardrive_upload.py`. The active directory stays in `_pending_sessions()` until a new session starts.
- Added log messages for successful and empty active-session uploads to indicate that the session will be checked again.

## [0.9.5] — 2026-04-24

MeshCore radio presets can now be selected at runtime.

### Added

- Added six SX1262 regional presets to `MESHCORE_PRESETS` in `watchdogs/lora_manager.py`, with narrow and legacy wide modes.
- Added the **MeshCore Region** picker to ADDONS. It displays frequency, bandwidth and spreading factor, saves the selection in `~/.watchdogs_meshcore.json` and restarts an active MeshCore sniffer with the selected settings.

### Changed

- Added the optional `region` argument to `LoRaManager.start_meshcore()`. Startup and `_toggle_lora` in `app.py` pass `self._mc_region`.
- Updated `load_meshcore_config()` and `save_meshcore_config()` to persist the `region` field. Missing or unknown values use `DEFAULT_MESHCORE_REGION`.

## [0.9.4] — 2026-04-24

The installer now supplies missing ADS-B and wireless interface tools.

### Fixed

- Updated `setup.sh` to install build dependencies and build FlightAware's `dump1090` from source when the binary is missing. The build installs to `/usr/local/bin/dump1090`.
- Added `iw` to the apt dependencies for Dragon Drain and interface bridging.
- Updated `watchdogs/app.py` to direct installations missing `dump1090` to `./setup.sh`.
- Updated the system dependencies in `README.md`, including `python3-gi` and `gir1.2-glib-2.0`.

## [0.9.3] — 2026-04-21

The WDGWars sync plugin now identifies the client consistently across HTTP requests.

### Fixed

- Set an explicit User-Agent in `plugins/wardrive_upload.py` with the game version, platform and Python version. Linux builds identify the platform as uConsole, and other builds use `platform.system()`.
- Routed all six HTTP request sites through `_open(req, timeout)`, which sets the User-Agent and `Accept: application/json` before calling `urlopen`.

## [0.9.2] — 2026-04-20

Watch pairing supports the authenticated BLE connection required by PipBoy-3000 firmware v0.4 and later on the LilyGO T-Watch Ultra.

### Added

- Updated `watch_manager._async_connect` to check BlueZ pairing and trust before opening GATT. When pairing or trust is missing, a worker runs `bluetoothctl pair` with a 90-second timeout. The D-Bus agent routes passkey requests through `provide_pin()`, and successful pairing marks the watch as trusted.
- Updated `setup.sh` to install `python3-gi` and `gir1.2-glib-2.0` and link the system GI package and native extensions into the game environment.
- Added a `python3-gi` preflight check to `watchdogs/__main__.py`.

### Changed

- Enlarged the Watch PIN overlay to 320×112, centered the six cyan PIN digits using Spleen 5×8 metrics, and added entry, erase and confirmation hints.
- Updated `__version__` from `0.9.0` to `0.9.2`.

### Fixed

- Changed map drawing order to player, aircraft, sensors, markers and particles. Nearby contacts remain visible over the player sprite at low zoom.

## [0.9.1] — 2026-04-19

This release updates text and map rendering and makes session data more resilient to power loss.

### Added

- Bundled the BSD-2-Clause Spleen 5×8 font at `assets/spleen-5x8.bdf`. `WatchDogsGame.__init__` loads it as the default for `pyxel.text`, preserves explicit font arguments and falls back to the built-in 4×6 font if loading fails. MeshCore chat transliterates Polish letters to ASCII.
- Updated `_draw_markers` to render MeshCore nodes as pulsing cyan diamonds with labels from zoom 4 and handshake markers as red skulls with labels from zoom 5. `_draw_aircraft` uses pulsing, altitude-colored aircraft symbols.
- Added `_fsync_file`, `_sync_append` and `_sync_write` in `watchdogs/loot_manager.py` to flush event logs, wardrive and scan CSVs, Bluetooth and MeshCore records, handshake files and loot database writes to disk.
- Added a background thread in `LootManager` that runs `flush_all()` every 30 seconds to sync `serial_full.log` and call `os.sync()`. On shutdown, `close()` stops the thread, performs a final sync, writes the session summary and updates the loot database before closing the serial log.

### Changed

- Adjusted HUD anchors, menu rows, dialogs, pickers, overlays and list spacing in `watchdogs/app.py` for the 5×8 font. The terminal now displays approximately 12 lines.
- Updated `_draw_mc_screen` to use the global font with 5-pixel character widths and 10-pixel line spacing.
- Cached cluster colors and radii in `_update_clusters` for reuse by `_draw_loot_points`.
- Precomputed coastline segment bounds and combined line and point rendering into one projection pass in `_draw_coastlines`.
- Updated `_term_add` to cache colors from `_color_for_terminal_line()` alongside the last 500 terminal lines for reuse by `_draw_terminal`.

### Fixed

- Added `_fsync_file` to `_save_db` before `Path.replace` renames `loot_db.tmp` to `loot_db.json`, preventing a zero-byte database after an interrupted save.
- Corrected map symbols for MeshCore nodes and ADS-B aircraft that previously appeared as handshake markers.

## [0.9.0] — 2026-04-12 (early access release)

The first public release includes the core gameplay loop, plugins and hardware integrations for the uConsole.

### Added

- Added the Watch Dogs Go Wars Sync plugin for session uploads, identity and stats retrieval from `GET /api/me`, two-way sync for eight badges and MeshCore node naming. The plugin includes a built-in endpoint, validates the API key inline and unlocks at level 6 (6000 XP).
- Added the JanOS Loot Import plugin with automatic XP recalculation for imported sessions.
- Added BLE NUS support for the PipBoy Watch (T-Watch Ultra), including NFC reads, MeshCore messaging and ESP32 controls.
- Added wardriving CSV compatibility with Bruce Firmware on more than 50 ESP32 boards.
- Added a one-line installer, dependency installation via `setup.sh`, a `secrets.conf.example` template, a desktop launcher and a first-launch `dialout` group check.
- Added unhandled-exception logging to `~/.watchdogs/last_run.log` with rotation to `previous_run.log`.
- Added the node name and `Ctrl+N`, `Ctrl+A`, `Ctrl+C` and `Ctrl+X` shortcut hints to MeshCore Messenger.
- Added support for multiple plugins with overlay interfaces.

### Changed

- Renamed `janos_*` files and `JANOS_*` environment variables to `watchdogs_*` and `WDG_*`. MeshCore key and configuration files migrate automatically. Reads accept legacy variable names and writes use the new names.
- Updated the WiGLE CSV header to `appRelease=WatchDogsGo` and pointed automatic updates at the public release repository.
- Updated XIAO ESP32-C5 flashing to use `--before usb-reset` for in-game firmware updates.
- Encoded the plugin index in dispatch keys using `_p_<idx>_<action>`.
- Generated first-run MeshCore node names from eight hex characters of the Ed25519 public key. Configuring the WDGWars API key switches to the account-based node name.
- Marked Download Map, BLE HID, HID Type, BlueDucky and RACE Attack as disabled in their menus.

### Fixed

- Corrected the upload URL to include `/api/upload/`, resolving HTTP 403 on uploads.
- Replaced comma splitting with `csv.reader` and `csv.writer` to handle commas in MeshCore node names.
- Fixed fresh installs broadcasting the same default MeshCore node name.
- Fixed overlay dispatch when `janos_import` and `wardrive_upload` both register `open_overlay`.
- Fixed a five-second LVGL UI stall from `get_local_time(timeout=5000)` in the PipBoy Watch firmware.

## [0.x history] — pre-release

Watch Dogs Go evolved from the JanOS wardriving application for the ClockworkPi uConsole.

### Added

- Added a Pyxel UI, RPG progression and badges in the Watch Dogs Go rewrite.
- Added projectZero firmware for the ESP32-C5 and PipBoy-3000 firmware for the T-Watch Ultra.
- Rewrote the WDGWars portal from Django to PHP, with gang warfare, anti-cheat, WiGLE-compatible uploads and badges.
- Proposed native WDGWars upload support for Bruce Firmware.

[0.9.13]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.12...v0.9.13
[0.9.12]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.11...v0.9.12
[0.9.11]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.10...v0.9.11
[0.9.10]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.9...v0.9.10
[0.9.9]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.8...v0.9.9
[0.9.8]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.7...v0.9.8
[0.9.7]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.6...v0.9.7
[0.9.6]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.5...v0.9.6
[0.9.5]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.4...v0.9.5
[0.9.4]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/LOCOSP/WDGoNG/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/LOCOSP/WDGoNG/releases/tag/v0.9.0
