"""Textual TUI for discovering and configuring Nexmosphere XC UDP controllers."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rich.markup import escape
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Header, Input, Label, RichLog, Select, Static

from . import net, protocol
from .config import Config
from .manager import CONFIG_KEYS, FACTORY_DEFAULTS, ConfigResult, XCManager
from .protocol import DEFAULT_PORT, ConfigError
from .store import Device, DeviceStore


def ago(ts: float) -> str:
    secs = max(0, int(time.time() - ts))
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def timestamp(ts: float) -> str:
    return f"{datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M')} ({ago(ts)})"


def format_runtime(dev: Device) -> str:
    if dev.runtime is None:
        return "unknown"
    hours = protocol.runtime_hours(dev.runtime)
    text = dev.runtime if hours is None else f"{hours} h"
    if hours is not None and hours >= 24:
        text += f" ({hours // 24} d {hours % 24} h)"
    if dev.runtime_at:
        text += f", as of {ago(dev.runtime_at)}"
    return text


# --- Settings ----------------------------------------------------------------------------------


def _port(value: str) -> str:
    return str(protocol.validate_port(value))


def _dest(value: str) -> str:
    return "BROADCAST" if value.upper() == "BROADCAST" else protocol.validate_ip(value)


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    options: tuple[tuple[str, str], ...] = ()  # (label, value) for a Select; empty for an Input
    placeholder: str = ""
    validate: Callable[[str], str] = str
    max_length: int = 0

    def display(self, value: str) -> str:
        if self.key == "TERMINATION":
            return "none" if value == "" else value.replace("|", "")
        return dict((v, label) for label, v in self.options).get(value, value)


TERMINATION_OPTIONS = (
    ("none", "NONE"),
    ("0x00", "00"),
    ("CR", "CR"),
    ("LF", "LF"),
    ("CR+LF", "CRLF"),
    ("custom…", "CUSTOM"),
)

# Grouped and named as in sections 3.2 and 3.3 of the manual.
SECTIONS: tuple[tuple[str, tuple[Setting, ...]], ...] = (
    (
        "UDP and Network settings",
        (
            Setting("MODE", "IP mode", (("DHCP", "DHCP"), ("Fixed IP", "FIXEDIP"))),
            Setting(
                "FIXEDIP",
                "Fixed IP",
                placeholder="e.g. 192.168.1.172",
                validate=protocol.validate_ip,
            ),
            Setting(
                "SUBNETMASK",
                "Subnet mask",
                placeholder="e.g. 255.255.255.0",
                validate=protocol.validate_netmask,
            ),
            Setting("PORTIN", "Incoming port", validate=_port, max_length=5),
            Setting("PORTOUT", "Outgoing port", validate=_port, max_length=5),
            Setting("DESTIP", "Destination IP", placeholder="IP or BROADCAST", validate=_dest),
            Setting("TERMINATION", "Message termination", TERMINATION_OPTIONS),
        ),
    ),
    (
        "Controller behaviour",
        (
            Setting("PREFIX", "Outgoing message prefix", (("Controller ID", "ID"), ("None", "NO"))),
            Setting(
                "REQUIREID",
                "Incoming command prefix",
                (("Not required", "NO"), ("Required", "YES")),
            ),
            Setting(
                "ID",
                "Controller ID",
                placeholder="1–24 characters",
                validate=protocol.validate_controller_id,
                max_length=24,
            ),
            Setting(
                "ACK",
                "Acknowledgement",
                (("On (ACK reply)", "ON"), ("Echo", "ECHO"), ("Off", "OFF")),
            ),
            Setting(
                "STARTUPMESSAGE", "Startup message", (("Identification", "ID"), ("None", "NO"))
            ),
            Setting("INDEXNR", "Index prefix", (("On", "ON"), ("Off", "OFF"))),
        ),
    ),
)
SETTINGS = {s.key: s for _, settings in SECTIONS for s in settings}


def ack_summary(result: ConfigResult) -> str:
    if result.nacks:
        return f"{result.acks} ack(s), {result.nacks} NACK(s)"
    if not result.acks and result.ack_mode == "OFF":
        return "acknowledgements are off"
    return f"{result.acks} ack(s)"


# --- Modal screens --------------------------------------------------------------------------------


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "dismiss(False)", "Cancel")]

    def __init__(
        self, title: str, message: str, confirm: str = "OK", variant: str = "warning"
    ) -> None:
        super().__init__()
        self.title_text = title
        self.message = message
        self.confirm = confirm
        self.variant = variant

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="dialog-title")
            yield Static(self.message, classes="dialog-body")
            with Horizontal(classes="buttons"):
                yield Button(self.confirm, variant=self.variant, id="yes")
                yield Button("Cancel", id="no")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class DiscoverScreen(ModalScreen[tuple[int, int, str] | None]):
    """Ask for an override port pair for discovery."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, send_port: int, listen_port: int) -> None:
        super().__init__()
        self.send_port = send_port
        self.listen_port = listen_port

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Discover on a specific port", classes="dialog-title")
            with Grid(classes="form discover-form"):
                yield Label("Send to port")
                yield Input(str(self.send_port), id="send", restrict=r"\d*", max_length=5)
                yield Label("controller's incoming port", classes="hint")
                yield Label("Listen on port")
                listen = "" if self.listen_port == self.send_port else str(self.listen_port)
                yield Input(listen, id="listen", placeholder="same", restrict=r"\d*", max_length=5)
                yield Label("controller's outgoing port", classes="hint")
                yield Label("Identify")
                yield Select(
                    [
                        ("all controllers", "ALL"),
                        ("unconfigured only", "DEFAULT"),
                        ("configured only", "CONFIGURED"),
                    ],
                    value="ALL",
                    allow_blank=False,
                    id="scope",
                )
            yield Label("", id="error", classes="error")
            with Horizontal(classes="buttons"):
                yield Button("Discover", variant="primary", id="ok")
                yield Button("Cancel", id="cancel")

    @on(Input.Submitted)
    @on(Button.Pressed, "#ok")
    def _submit(self) -> None:
        try:
            send = protocol.validate_port(self.query_one("#send", Input).value)
            listen_text = self.query_one("#listen", Input).value.strip()
            listen = protocol.validate_port(listen_text) if listen_text else send
        except ConfigError as exc:
            self.query_one("#error", Label).update(str(exc))
            return
        self.dismiss((send, listen, self.query_one("#scope", Select).value))

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)


class DeviceScreen(ModalScreen[None]):
    """Details of one controller, with configuration and reset actions."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Close"),
        Binding("c", "configure", "Configure"),
        Binding("r", "refresh_status", "Refresh"),
        Binding("b", "blink", "Blink"),
    ]
    ROWS = (
        ("controller_id", "Controller ID"),
        ("mac", "MAC address"),
        ("ip", "IP address"),
        ("port_in", "Incoming port"),
        ("port_out", "Outgoing port"),
        ("state", "State"),
        ("configured", "Configured"),
        ("runtime", "Runtime"),
        ("commands", "Command prefix"),
        ("first_seen", "First seen"),
        ("last_seen", "Last seen"),
    )

    def __init__(self, dev: Device) -> None:
        super().__init__()
        self.dev = dev

    @property
    def xc(self) -> XCApp:
        return self.app  # type: ignore[return-value]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog wide"):
            yield Label("", id="title", classes="dialog-title")
            with Grid(classes="info"):
                for key, label in self.ROWS:
                    yield Label(label, classes="hint")
                    yield Static("", id=f"v-{key}")
            yield Label("Settings written by this tool", classes="section")
            yield Static("", id="known")
            with Horizontal(classes="buttons"):
                yield Button("Configure", variant="primary", id="configure")
                yield Button("Refresh", id="refresh")
                yield Button("Blink", id="blink")
                yield Button("Network reset", variant="warning", id="network-reset")
                yield Button("Factory reset", variant="error", id="factory-reset")
                yield Button("Close", id="close")

    def on_mount(self) -> None:
        self.refresh_info()
        self.action_refresh_status()

    def refresh_info(self) -> None:
        dev = self.dev
        if self.xc.store.get(dev.uid) is not dev:
            self.dismiss(None)
            return
        # Text, not str: Textual would parse e.g. "[ACK]" as markup.
        self.query_one("#title", Label).update(Text(f"Controller {dev.label}"))
        state = self.xc.state_text(dev)
        if dev.reachable is not None:
            state.append(" · ")
            state.append(*(("replying", "green") if dev.reachable else ("no reply", "red")))
        if dev.unsaved:
            state.append(" · unsaved settings (revert on reboot)", style="yellow")
        values = {
            "controller_id": dev.controller_id or "unknown (outgoing prefix off)",
            "mac": dev.mac or "unknown",
            "ip": dev.ip or "unknown: rediscover",
            "port_in": f"{dev.port_in} (this tool sends here)",
            "port_out": f"{dev.port_out} (this tool listens here)",
            "state": state,
            "configured": {True: "yes", False: "no (factory default)", None: "unknown"}[
                dev.configured
            ],
            "runtime": format_runtime(dev),
            "commands": f"TOID={dev.controller_id}:" if dev.to_id else "none",
            "first_seen": timestamp(dev.first_seen),
            "last_seen": timestamp(dev.last_seen),
        }
        for key, value in values.items():
            self.query_one(f"#v-{key}", Static).update(
                value if isinstance(value, Text) else Text(value)
            )
        known = [
            f"{SETTINGS[k].label}: {SETTINGS[k].display(dev.known[k])}"
            for k in CONFIG_KEYS
            if k in dev.known
        ]
        self.query_one("#known", Static).update(
            Text("\n".join(known)) if known else Text("none", style="dim")
        )
        for button in ("configure", "blink", "network-reset", "factory-reset", "refresh"):
            self.query_one(f"#{button}", Button).disabled = not dev.ip

    @on(Button.Pressed, "#close")
    def _close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#configure")
    def action_configure(self) -> None:
        if not self.dev.ip:
            return

        def done(result: tuple[dict[str, str], bool] | None) -> None:
            if result:
                self.xc.run_config(self.dev, *result)

        self.app.push_screen(ConfigScreen(self.dev), done)

    @on(Button.Pressed, "#refresh")
    def action_refresh_status(self) -> None:
        if self.dev.ip:
            self.xc.run_status(self.dev)

    @on(Button.Pressed, "#blink")
    def action_blink(self) -> None:
        self.xc.blink(self.dev)

    @on(Button.Pressed, "#network-reset")
    @on(Button.Pressed, "#factory-reset")
    def _reset(self, event: Button.Pressed) -> None:
        factory = event.button.id == "factory-reset"
        what = (
            "all settings, including the controller ID,"
            if factory
            else "all network and communication settings (the controller ID is kept)"
        )
        message = (
            f"Reset {what} of {self.dev.label} to factory defaults: DHCP, ports 5000, "
            "broadcast, ID prefix on, acknowledgement echo, CR+LF termination.\n\n"
            "The controller reboots, which takes 45–90 seconds. This tool then rediscovers it "
            "on port 5000."
        )
        title = "Factory reset" if factory else "Network reset"

        def done(ok: bool | None) -> None:
            if ok:
                self.xc.run_reset(self.dev, factory)

        self.app.push_screen(ConfirmScreen(title, message, title, "error"), done)


class ConfigScreen(ModalScreen[tuple[dict[str, str], bool] | None]):
    """Edit the settings of one controller. Empty fields are left unchanged."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, dev: Device) -> None:
        super().__init__()
        self.dev = dev
        self.my_ip = net.local_ip_for(dev.ip) if dev.ip else None

    def hint(self, s: Setting) -> str:
        dev = self.dev
        if s.key == "PORTIN":
            return f"current: {dev.port_in} (we send here)"
        if s.key == "PORTOUT":
            return f"current: {dev.port_out} (we listen here)"
        if s.key == "ID" and dev.controller_id:
            return f"current: {dev.controller_id}"
        if s.key in dev.known:
            return f"last set: {s.display(dev.known[s.key])}"
        default = "MAC address" if s.key == "ID" else s.display(FACTORY_DEFAULTS[s.key])
        if dev.configured is False:
            return f"current: {default} (factory default)"
        return f"unknown · default {default}"

    def compose(self) -> ComposeResult:
        dev = self.dev
        with Vertical(classes="dialog wide config"):
            yield Label(Text(f"Configure {dev.label}"), classes="dialog-title")
            yield Label(
                f"{dev.ip}  ·  send to {dev.port_in}  ·  listen on {dev.port_out}"
                "    (leave fields empty to keep them unchanged)",
                classes="hint",
            )
            with VerticalScroll(id="config-body"):
                for title, settings in SECTIONS:
                    yield Label(title, classes="section")
                    with Grid(classes="form config-form"):
                        for s in settings:
                            yield Label(s.label)
                            yield from self._editor(s)
                            yield Label(Text(self.hint(s)), classes="hint")
                            if s.key == "DESTIP":
                                # Quick-fill buttons get a row of their own, so they don't
                                # squeeze the input.
                                yield Label("")
                                with Horizontal(classes="quick-fill"):
                                    yield Button("Broadcast", id="dest-broadcast", compact=True)
                                    if self.my_ip:
                                        yield Button(
                                            f"This machine ({self.my_ip})",
                                            id="dest-me",
                                            compact=True,
                                        )
            yield Label("", id="error", classes="error")
            with Horizontal(classes="buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Apply (temporary)", id="apply")
                yield Button("Cancel", id="cancel")
            yield Label(
                "Save: SAVE! (persists across reboots).  Apply: INITIATE! (reverts on reboot).",
                classes="hint",
            )

    def _editor(self, s: Setting) -> ComposeResult:
        if s.key == "TERMINATION":
            with Horizontal(classes="inline"):
                yield Select(s.options, prompt="(unchanged)", id=s.key)
                yield Input(
                    id="TERMINATION-custom", placeholder="1–2 chars", max_length=3, disabled=True
                )
        elif s.options:
            yield Select(s.options, prompt="(unchanged)", id=s.key)
        elif s.max_length == 5:
            current = self.dev.port_in if s.key == "PORTIN" else self.dev.port_out
            yield Input(
                id=s.key, placeholder=str(current), restrict=r"\d*", max_length=5, classes="port"
            )
        else:
            yield Input(id=s.key, placeholder=s.placeholder, max_length=s.max_length)

    @on(Select.Changed, "#TERMINATION")
    def _termination_changed(self, event: Select.Changed) -> None:
        custom = self.query_one("#TERMINATION-custom", Input)
        custom.disabled = event.value != "CUSTOM"
        if not custom.disabled:
            custom.focus()

    @on(Button.Pressed, "#dest-broadcast")
    def _dest_broadcast(self) -> None:
        self.query_one("#DESTIP", Input).value = "BROADCAST"

    @on(Button.Pressed, "#dest-me")
    def _dest_me(self) -> None:
        self.query_one("#DESTIP", Input).value = self.my_ip or ""

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    def collect(self) -> dict[str, str]:
        changes: dict[str, str] = {}
        for s in SETTINGS.values():
            widget = self.query_one(f"#{s.key}")
            try:
                if isinstance(widget, Select):
                    value = widget.value
                    if value is Select.NULL:
                        continue
                    if s.key == "TERMINATION":
                        if value == "CUSTOM":
                            widget = self.query_one("#TERMINATION-custom", Input)
                            value = widget.value
                        changes[s.key] = protocol.validate_termination(str(value))
                    else:
                        changes[s.key] = str(value)
                elif text := widget.value.strip():
                    changes[s.key] = s.validate(text)
            except ConfigError as exc:
                widget.focus()
                raise ConfigError(f"{s.label}: {exc}") from None
        if not changes:
            raise ConfigError("nothing to change")
        if changes.get("REQUIREID") == "YES" and not self.effective_id(changes):
            raise ConfigError(
                "Incoming command prefix: the controller ID is unknown, so this tool couldn't "
                "address the controller. Set the controller ID too."
            )
        return changes

    def effective_id(self, changes: dict[str, str]) -> str | None:
        dev = self.dev
        return (
            changes.get("ID") or dev.controller_id or (dev.mac if dev.configured is False else None)
        )

    def risks(self, changes: dict[str, str]) -> list[str]:
        """Changes that may make the controller unreachable from this machine."""
        risks = []
        dest = changes.get("DESTIP")
        if dest and dest != "BROADCAST" and dest not in net.local_ips():
            risks.append(
                f"Destination IP {dest} is not this machine. The controller's replies, "
                "acknowledgements and identification will no longer reach this tool."
            )
        mode = changes.get("MODE") or self.dev.known.get("MODE")
        new_ip = changes.get("FIXEDIP") or self.dev.known.get("FIXEDIP")
        if mode == "FIXEDIP" and new_ip and net.local_ip_for(new_ip) is None:
            risks.append(
                f"Fixed IP {new_ip} is not on any of this machine's networks, so this tool "
                "will not be able to reach the controller."
            )
        if changes.get("MODE") == "FIXEDIP" and not new_ip:
            risks.append(
                "No fixed IP given: the controller will use its stored fixed IP (factory "
                "default 192.168.0.100), which this tool doesn't know. It will try to "
                "rediscover the controller."
            )
        return risks

    @on(Button.Pressed, "#save")
    @on(Button.Pressed, "#apply")
    def _submit(self, event: Button.Pressed) -> None:
        save = event.button.id == "save"
        try:
            changes = self.collect()
        except ConfigError as exc:
            self.query_one("#error", Label).update(str(exc))
            return
        risks = self.risks(changes)
        if not risks:
            self.dismiss((changes, save))
            return

        def confirmed(ok: bool | None) -> None:
            if ok:
                self.dismiss((changes, save))

        self.app.push_screen(
            ConfirmScreen("Are you sure?", "\n\n".join(risks), "Send anyway"), confirmed
        )


# --- Main app -------------------------------------------------------------------------------------


class DeviceTable(DataTable):
    BINDINGS = [Binding("enter", "select_cursor", "Open")]


class XCApp(App):
    TITLE = "Nexmosphere XC"
    CSS = """
    #devices { height: 1fr; }
    #log { height: 12; border-top: solid $primary-darken-2; }
    #log.hidden { display: none; }
    ModalScreen { align: center middle; }
    .dialog {
        width: 64; max-width: 100%; height: auto; max-height: 100%; padding: 1 2;
        border: thick $primary; background: $surface;
    }
    .dialog.wide { width: 110; }
    .dialog.config { height: 90%; }
    #config-body { height: 1fr; }
    .dialog-title { text-style: bold; margin-bottom: 1; }
    .dialog-body { margin-bottom: 1; }
    .section { text-style: bold; color: $accent; margin-top: 1; }
    .info {
        grid-size: 2; grid-columns: 18 1fr; grid-rows: auto; height: auto; grid-gutter: 0 2;
    }
    #known { height: auto; margin-left: 2; }
    .form {
        grid-size: 3; grid-columns: 16 1fr 30; grid-rows: auto;
        grid-gutter: 0 1; height: auto; margin: 1 0;
    }
    .form > Label { padding: 1 0 0 0; }
    .config-form { grid-columns: 25 1fr 36; margin: 0 0 1 0; }
    /* Fixed width: 5-digit port + cursor = 6, plus 2 border and 4 padding. An `auto` column
       would be re-measured from the input's content on every keystroke. */
    .discover-form { grid-columns: 16 12 1fr; }
    .discover-form Input, Input.port { width: 12; }
    .discover-form Select { column-span: 2; }
    .form .inline { height: auto; }
    .form .inline Input { width: 1fr; }
    .quick-fill { height: auto; margin-bottom: 1; column-span: 2; }
    .quick-fill Button { width: auto; margin: 0 2 0 1; }
    .form .inline Select { width: 1fr; }
    #TERMINATION-custom { width: 14; }
    .hint { color: $text-muted; }
    .error { color: $error; height: auto; }
    .buttons { height: auto; margin-top: 1; }
    .buttons Button { width: auto; min-width: 10; padding: 0 2; margin-right: 1; }
    """
    BINDINGS = [
        Binding("d", "discover", "Discover"),
        Binding("o", "discover_port", "Discover on port…"),
        Binding("p", "ping", "Ping"),
        Binding("b", "blink", "Blink"),
        Binding("x", "remove", "Remove"),
        Binding("C", "clear", "Clear list"),
        Binding("l", "toggle_log", "Log"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        store: DeviceStore,
        send_termination: bytes = b"",
        config_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.store = store
        self.config_path = config_path  # None: don't load or save the configuration
        self.config = Config.load(config_path) if config_path else Config()
        self.manager = XCManager(
            store,
            on_log=self._on_log,
            on_change=self._on_change,
            send_termination=send_termination,
        )
        self._row_uids: list[str] = []
        self._refresh_pending = False
        self._last_override = (DEFAULT_PORT, DEFAULT_PORT)
        self.startup_notes: list[str] = []  # shown in the log once mounted

    def compose(self) -> ComposeResult:
        yield Header()
        yield DeviceTable(id="devices", cursor_type="row", zebra_stripes=True)
        yield RichLog(id="log", markup=True, max_lines=2000)
        yield Footer()

    async def on_mount(self) -> None:
        if self.config.theme in self.available_themes:
            self.theme = self.config.theme
        # Remember the theme picked in the command palette (ctrl+p, "Change theme").
        self.theme_changed_signal.subscribe(self, self._on_theme_changed)
        table = self.query_one(DataTable)
        table.add_columns(
            "State",
            "Controller ID",
            "MAC",
            "IP address",
            "Send to",
            "Listen on",
            "Last seen",
            "Notes",
        )
        await self.manager.start()
        for note in self.startup_notes:
            self._log_info(note)
        self._log_info(f"{len(self.store)} device(s) loaded from {self.store.path}")
        self.refresh_table()
        self.set_interval(5, self.refresh_table)
        self._update_subtitle()

    def _on_theme_changed(self, theme) -> None:
        if self.config_path is None or theme.name == self.config.theme:
            return
        self.config.theme = theme.name
        try:
            self.config.save(self.config_path)
        except OSError as exc:
            self.notify(f"Cannot save configuration: {exc}", severity="error")

    async def action_quit(self) -> None:
        await self.manager.stop()
        self.exit()

    async def on_unmount(self) -> None:
        # Also covers exits other than action_quit (e.g. ctrl+c, the command palette).
        await self.manager.stop()

    # --- Rendering -------------------------------------------------------------------------

    def _on_change(self) -> None:
        if not self._refresh_pending:
            self._refresh_pending = True
            self.set_timer(0.1, self.refresh_table)

    def state_text(self, dev: Device) -> Text:
        if dev.needs_rediscovery:
            return Text("rediscover", style="yellow")
        if dev.is_new:
            return Text("new", style="bold green")
        if dev.seen_this_session:
            return Text("seen", style="cyan")
        return Text("cached", style="dim")

    def _notes(self, dev: Device) -> Text:
        notes = Text()
        if dev.reachable is True:
            notes.append("replying ", style="green")
        elif dev.reachable is False:
            notes.append("no reply ", style="red")
        if dev.configured is False:
            notes.append("factory default ", style="dim")
        if dev.unsaved:
            notes.append("unsaved settings ", style="yellow")
        if dev.require_id:
            notes.append("TOID ", style="dim")
        dest = dev.known.get("DESTIP")
        if dest and dest != "BROADCAST":
            notes.append(f"dest {dest} ", style="dim")
        return notes

    def refresh_table(self) -> None:
        self._refresh_pending = False
        table = self.query_one(DataTable)
        selected = self.selected_uid()
        table.clear()
        self._row_uids = []
        for dev in self.store:
            table.add_row(
                self.state_text(dev),
                dev.controller_id or "",
                dev.mac or "",
                dev.ip or "?",
                str(dev.port_in),
                str(dev.port_out),
                ago(dev.last_seen),
                self._notes(dev),
                key=dev.uid,
            )
            self._row_uids.append(dev.uid)
        if selected in self._row_uids:
            table.move_cursor(row=self._row_uids.index(selected), animate=False)
        for screen in self.screen_stack:
            if isinstance(screen, DeviceScreen) and screen.is_mounted:
                screen.refresh_info()

    def _update_subtitle(self, status: str = "") -> None:
        ports = ", ".join(map(str, self.manager.listening_ports))
        self.sub_title = f"listening on {ports}" + (f"  ·  {status}" if status else "")

    def _on_log(self, direction: str, addr: tuple[str, int], text: str) -> None:
        if not self.is_running:
            return
        log = self.query_one(RichLog)
        stamp = datetime.now().strftime("%H:%M:%S")
        where = f"{addr[0]}:{addr[1]}" if addr[0] else ""
        style, arrow = {
            "tx": ("cyan", "→"),
            "rx": ("green", "←"),
            "error": ("red", "!"),
        }.get(direction, ("dim", "·"))
        log.write(f"[dim]{stamp}[/] [{style}]{arrow} {escape(where):<21}[/] {escape(text)}")

    def _log_info(self, text: str) -> None:
        self._on_log("info", ("", 0), text)

    # --- Selection -------------------------------------------------------------------------

    def selected_uid(self) -> str | None:
        table = self.query_one(DataTable)
        if not self._row_uids or table.cursor_row < 0:
            return None
        return self._row_uids[min(table.cursor_row, len(self._row_uids) - 1)]

    def selected(self) -> Device | None:
        uid = self.selected_uid()
        dev = self.store.get(uid) if uid else None
        if dev is None:
            self.notify("No device selected", severity="warning")
        return dev

    # --- Actions ---------------------------------------------------------------------------

    def action_discover(self) -> None:
        self.run_discovery(DEFAULT_PORT, DEFAULT_PORT, "ALL")

    def action_discover_port(self) -> None:
        def done(result: tuple[int, int, str] | None) -> None:
            if result:
                self._last_override = result[:2]
                self.run_discovery(*result)

        self.push_screen(DiscoverScreen(*self._last_override), done)

    @work(exclusive=True, group="discover")
    async def run_discovery(self, send_port: int, listen_port: int, scope: str) -> None:
        self._update_subtitle(f"discovering (send {send_port}, listen {listen_port})…")
        try:
            found = await self.manager.discover(send_port, listen_port, scope)
        finally:
            self._update_subtitle()
        self.notify(f"Discovery on {send_port}/{listen_port}: {len(found)} controller(s) replied")

    @on(DataTable.RowSelected)
    def _row_selected(self) -> None:
        dev = self.selected()
        if dev is not None:
            self.push_screen(DeviceScreen(dev))

    @work(exclusive=True, group="config")
    async def run_config(self, dev: Device, changes: dict[str, str], save: bool) -> None:
        try:
            result = await self.manager.apply_config(dev, changes, save)
        except ConfigError as exc:
            self.notify(str(exc), severity="error")
            return
        self._update_subtitle()
        verb = "Saved" if save else "Applied (temporary)"
        self.notify(
            f"{verb}: {', '.join(result.sent)} ({ack_summary(result)})",
            severity="error" if result.nacks else "information",
        )
        for warning in result.warnings:
            self.notify(warning, severity="warning", timeout=10)

    @work(exclusive=True, group="config")
    async def run_reset(self, dev: Device, factory: bool) -> None:
        try:
            result = await self.manager.reset(dev, factory)
        except ConfigError as exc:
            self.notify(str(exc), severity="error")
            return
        self._update_subtitle()
        self.notify(
            f"Sent {result.sent[0]} ({ack_summary(result)})",
            severity="error" if result.nacks else "information",
        )
        for warning in result.warnings:
            self.notify(warning, severity="warning", timeout=10)

    @work(group="status")
    async def run_status(self, dev: Device) -> None:
        await self.manager.query_status(dev)

    @work(group="ping")
    async def action_ping(self) -> None:
        dev = self.selected()
        if dev is None:
            return
        ok = await self.manager.ping(dev)
        self.notify(
            f"{dev.label}: {'replied' if ok else 'no reply'}",
            severity="information" if ok else "warning",
        )

    def blink(self, dev: Device) -> None:
        if self.manager.blink(dev):
            self.notify(f"{dev.label}: blinking until it receives the next command")

    def action_blink(self) -> None:
        if dev := self.selected():
            self.blink(dev)

    def action_remove(self) -> None:
        dev = self.selected()
        if dev is None:
            return

        def done(ok: bool | None) -> None:
            if ok:
                self.manager.remove(dev.uid)

        self.push_screen(
            ConfirmScreen("Remove device", f"Remove {dev.label} from the list?", "Remove"), done
        )

    def action_clear(self) -> None:
        def done(ok: bool | None) -> None:
            if ok:
                self.manager.clear()

        self.push_screen(
            ConfirmScreen(
                "Clear list", f"Remove all {len(self.store)} devices from the list?", "Clear"
            ),
            done,
        )

    def action_toggle_log(self) -> None:
        self.query_one(RichLog).toggle_class("hidden")
