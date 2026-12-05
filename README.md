# xc-tool

A terminal UI for discovering and configuring Nexmosphere XC UDP controllers (XC-101U(P), XC-102U,
XC-741U, XC-841U, XC-931U/941U), based on the protocol in the
[UDP controllers manual](https://www.nexmosphere.com/s/Manual-UDP-controllers.pdf).

## Install and run

Requires [uv](https://docs.astral.sh/uv/) (it fetches Python 3.13+ if needed).

```bash
uv run xc-tool                # the TUI
uv run xc-tool discover       # headless discovery on port 5000, prints the device list
uv run xc-tool discover --port 5171 --listen 5071 -v   # override ports, show all traffic
uv run xc-tool list           # print the stored device list
```

Or install it as a command with `uv tool install .`.

## Using the TUI

| Key | Action                                                                       |
| --- | ---------------------------------------------------------------------------- |
| `d` | Discover: broadcast `N000B[IDENTIFY=ALL]` to port 5000 and listen on 5000    |
| `o` | Discover on another port pair (send port and listen port), optionally scoped |
| `⏎` | Open the selected controller: details, configuration and resets              |
| `p` | Ping the selected controller (`N000B[MAC?]`)                                 |
| `b` | Blink the selected controller's blue LED until it receives the next command  |
| `x` | Remove the selected controller from the list                                 |
| `C` | Clear the list                                                               |
| `l` | Show or hide the traffic log                                                 |
| `q` | Quit                                                                         |

The **State** column shows `new` for controllers first found in this session, `seen` for known ones
that replied in this session, `cached` for known ones that have not (yet) replied and `rediscover`
for ones whose address is unknown after a configuration change.

**Send to** is the controller's incoming port (PORTIN), **Listen on** its outgoing port (PORTOUT).
The tool always listens on port 5000 and on the outgoing port of every listed controller. It ignores
datagrams from loopback addresses, which only the tests' fake controllers use.

The controller screen shows its details, including runtime and whether it is configured (both
queried when it opens and after discovery), and the settings this tool has written. Its keys are `c`
(configure), `r` (refresh), `b` (blink) and `esc` (close); **Network reset** and **Factory reset**
are buttons and ask for confirmation.

## Discovery

Identification requests go to 255.255.255.255 and to the broadcast address of every IPv4 interface,
since macOS sends 255.255.255.255 out of the primary interface only.

A controller replies to its outgoing port, which the identification message doesn't contain. The
tool records the port a reply arrived on as the controller's outgoing port. The controller's own
destination IP must be broadcast or this machine; otherwise its replies never arrive.

After identification the tool queries `N000B[MAC?]`, `N000B[RUNTIME?]` and `N000B[CONFIGURED?]`. It
keys controllers by MAC address, so they are recognised after an IP or controller ID change, and
also when the ID prefix is turned off.

## Configuration

The configuration dialog has the settings of sections 3.2 and 3.3 of the manual, under the same
headings:

- **UDP and Network settings:** IP mode, fixed IP, subnet mask, incoming and outgoing port,
  destination IP and message termination.
- **Controller behaviour:** outgoing message prefix, incoming command prefix, controller ID,
  acknowledgement, startup message and index prefix.

Empty fields are left unchanged. **Save** finishes with `SAVE!`; **Apply (temporary)** with
`INITIATE!`, which reverts on reboot (the entry is marked with "unsaved settings").

The protocol cannot read settings back, so the dialog shows the values this tool last wrote, or the
factory defaults when the controller reports that it is not configured.

After sending, the list entry is updated so further messages go to the right place:

- A new incoming port changes where the tool sends; a new outgoing port where it listens.
- Switching to fixed IP mode (now, or earlier through this tool) with a fixed IP moves the entry to
  that IP.
- Switching to DHCP marks the entry for rediscovery, and the tool rediscovers it on its own for up
  to two minutes (DHCP takes 45–90 s according to the manual).
- A new controller ID replaces the entry's ID. With the incoming command prefix required, the tool
  prefixes every command with `TOID=<id>:`.
- Afterwards, the tool pings the controller at its new address and marks it as replying or not.

All commands of one change, including `SAVE!`/`INITIATE!`, are sent with the prefix that applies
before the change, assuming that a new ID or incoming prefix setting only takes effect once saved or
initiated. The dialog refuses to require the incoming prefix when the controller ID is unknown
(outgoing prefix off and no ID set through this tool).

The dialog asks for confirmation before sending a destination IP other than this machine or
broadcast, or a fixed IP outside this machine's networks, because the tool would lose contact.

With acknowledgements in ECHO mode (factory default), a controller echoes every command. An echo of
e.g. `N000B[PORTIN=5071]` is identical to an identification message, so replies matching a command
sent in the last few seconds are treated as echoes.

Commands are sent without termination, which the controllers accept. Use `--send-termination` to
append one.

## Resets

**Network reset** (`NETWORKRESET!`) resets all network and communication settings, **Factory reset**
(`FACTORYRESET!`) also the controller ID. The entry is reset to the factory defaults (ports 5000, no
command prefix, ID = MAC address after a factory reset) and the tool rediscovers the controller on
port 5000 while it reboots, for up to two minutes.

## Device list

The device list is stored in `$XDG_CACHE_HOME/xc-tool/devices.json` (by default
`~/.cache/xc-tool/devices.json`). Use `--cache PATH` to use another file. A device list in the
earlier location, `nexmosphere-xc` instead of `xc-tool`, is moved over on first start.

## Configuration file

Preferences are stored in `$XDG_CONFIG_HOME/xc-tool/config.toml` (by default
`~/.config/xc-tool/config.toml`). Use `--config PATH` to use another file. So far it holds the
colour theme, saved when you pick one in the command palette (`ctrl+p`, "Change theme"):

```toml
theme = "nord"
```

## To do

- Section 3.4 of the manual: start-up commands (record, verify and clear).
- A better name than xc-tool. The directory name is `APP_DIR` in `paths.py`; add the old name to
  `LEGACY_CACHE_DIRS` so existing device lists move along (the config file would need the same).

## Development

```bash
uv run pytest                 # unit tests and end-to-end tests against a simulated controller
uv run python -m xc_tool.sim --id LOBBY --port-in 5071 --port-out 5171   # a fake controller
uv run ruff check             # lint Python (rules in pyproject.toml)
uv run ruff format            # format Python
npx prettier --write '*.md'   # format Markdown (settings in .prettierrc.json)
```

The end-to-end tests bind local UDP ports; in a sandbox this needs local binding to be allowed.
Close xc-tool before running them: some tests use port 5000, which the tool always listens on, and a
datagram sent to a shared port reaches only one of the sockets. If the tool gets it, it drops it (it
ignores loopback), and the test fails.

| Module        | Contents                                                           |
| ------------- | ------------------------------------------------------------------ |
| `protocol.py` | Message parsing, command building and setting validation           |
| `store.py`    | The device model and its persistence                               |
| `config.py`   | The configuration file                                             |
| `paths.py`    | Cache and config locations, migration of the legacy cache          |
| `net.py`      | UDP sockets and interface enumeration                              |
| `manager.py`  | Discovery, reply handling, configuration and entry updates (no UI) |
| `app.py`      | The Textual TUI                                                    |
| `sim.py`      | A fake controller: identification, status, settings and resets     |
