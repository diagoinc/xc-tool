# CLAUDE.md

Read `README.md` first: it covers usage, behaviour, the module layout and the development commands.
This file only adds what is easy to get wrong.

## Before committing

```bash
uv run ruff check && uv run ruff format --check && uv run pytest
npx prettier --check '*.md'
```

## Claude Code sandbox

- The tests and the app bind UDP ports, including 5000. That fails with `PermissionError: [Errno 1]`
  in the sandbox unless `sandbox.network.allowLocalBinding` is on; otherwise run them outside it.
- uv and npx write caches outside the sandbox: use `UV_CACHE_DIR=$TMPDIR/uv-cache`,
  `UV_TOOL_DIR=$TMPDIR/uv-tools` (for `uvx`) and `npm_config_cache=$TMPDIR/npm-cache`.
- `$TMPDIR` differs between sandboxed and unsandboxed commands, so files written by one are not
  where the other looks.

## Real controllers

- Discovery and status queries (`IDENTIFY`, `MAC?`, `RUNTIME?`, `CONFIGURED?`) are harmless. Ask
  before sending configuration, `SAVE!`/`INITIATE!`, `BLINK!` or resets to real controllers.
- Verified on hardware: commands need no termination; controllers echo `IDENTIFY` requests and, with
  `ACK=ECHO`, every command; the first `MAC?` after identification sometimes gets no reply.
- Not yet verified on hardware: when a new controller ID or `REQUIREID` takes effect, whether a
  controller that requires `TOID=` answers `IDENTIFY` broadcasts, and the resets.

## Protocol and code gotchas

- With `ACK=ECHO`, the echo of e.g. `N000B[PORTIN=5071]` is identical to an identification message.
  `XCManager._is_echo` tells them apart; route new reply types through the same check.
- The protocol can't read settings back. `Device.known` holds what this tool wrote; don't present it
  as the controller's actual state.
- Textual parses `[...]` in strings given to `Static`, `Label` and `Select` options as markup, so
  `N000B[ACK]` loses its brackets. Pass `rich.text.Text` for anything that comes from a controller
  or contains brackets. (`RichLog` uses Rich markup, where `rich.markup.escape` works.)
- Don't put an `Input` in an `auto` grid column: the column is re-measured on every keystroke and
  the input grows. Use fixed widths.

## Tests

- End-to-end tests run `FakeController` (`sim.py`) on loopback: pass
  `broadcast_targets=lambda: ["127.0.0.1"]` and `accept_loopback=True` (the manager ignores loopback
  by default) and use `free_ports()`. Don't use port 5000 for a fake controller: the manager always
  listens there, and with `SO_REUSEPORT` a unicast datagram reaches only one of the sockets.
- Keep the simulator in line with what real controllers were seen to do (see above).

## Checking the UI

Look at new or changed screens instead of trusting the code: render them with
`app.run_test(size=(120, 40))` and `app.save_screenshot()`, convert with
`rsvg-convert -w 1500 shot.svg -o shot.png` and view the PNG. Check a 100-column terminal too, and a
controller on a real local network (some widgets, such as "This machine", only appear then).
