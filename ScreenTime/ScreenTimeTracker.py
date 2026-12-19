#!/usr/bin/env python3
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import VenvBootstrap  # type: ignore # noqa: F401, E402

"""Screentime-Daemon für Linux/XFCE.

Trackt die Laufzeit konfigurierter Anwendungen und erzwingt Limits
per Benachrichtigung, Nag-Screen und ggf. Prozess-Terminierung.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timezone
from enum import Enum
from pathlib import Path
from typing import NoReturn

import yaml

# ---------------------------------------------------------------------------
# Konstanten
# ---------------------------------------------------------------------------

POLL_INTERVAL = 5  # Sekunden zwischen jedem Poll-Durchlauf
FAST_POLL_INTERVAL = (
    0.5  # Verkürzt wenn Soft-Limit aktiv (schnelles Erkennen von Neustarts)
)
MAX_ELAPSED_FACTOR = 2  # Cap für elapsed-Zeit: max. 2× POLL_INTERVAL
# Wartezeit nach SIGTERM vor SIGKILL; Wrapper (RunSteamGame.sh) brauchen sie für ihr cleanup()
_SIGKILL_TIMEOUT_SECS = 3.0
_SIGKILL_POLL_INTERVAL = 0.1  # Polling-Interval beim Warten auf Prozessende
MUTE_FILE = Path.home() / ".mute"
SCRIPT_DIR = Path(__file__).parent.resolve()
CONFIG_PATH = SCRIPT_DIR / "screentime.yaml"
STATE_PATH = SCRIPT_DIR / "screentime-state.json"
NAG_SCREEN_SCRIPT = SCRIPT_DIR / "NagScreen.py"
# Von Main.py geschrieben: welches Disketten-Programm gerade läuft
CURRENT_PROGRAM_PATH = Path.home() / ".screentime-current.json"

NOTIFY_SEND_CMD = "notify-send"

_DAY_NAME_TO_WEEKDAY: dict[str, int] = {
    "mo": 0,
    "di": 1,
    "mi": 2,
    "do": 3,
    "fr": 4,
    "sa": 5,
    "so": 6,
}


class LimitMode(str, Enum):
    """Verhalten beim Erreichen des Zeitlimits."""

    HARD = "hard"
    SOFT = "soft"
    DISABLED = "disabled"  # Diskette wird von ScreenTime komplett ignoriert


# ---------------------------------------------------------------------------
# Datenklassen
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CurrentProgram:
    """Von Main.py gestartetes Disketten-Programm.

    Attributes:
        pgid: Prozessgruppe des Programms (Main.py startet mit setsid).
        limit_mode: Effektiver Modus der Diskette.
    """

    pgid: int
    limit_mode: LimitMode


@dataclass
class UnlimitedWindow:
    """Tägliches Zeitfenster, in dem das Nutzungslimit nicht gilt.

    Attributes:
        start: Beginn des Fensters (inklusive, lokale Uhrzeit).
        end: Ende des Fensters (exklusive, lokale Uhrzeit).
        days: Wochentage als Integer (0=Mo … 6=So). None = gilt täglich.
    """

    start: dtime
    end: dtime
    days: list[int] | None = None


@dataclass
class Config:
    """Gesamtkonfiguration aus screentime.yaml.

    Attributes:
        limit_minutes: Nutzungslimit in Minuten.
        cooldown_minutes: Pflichtpause nach Limit-Erreichen in Minuten.
        notify_thresholds_remaining_percent: Schwellwerte (% verbleibend) für Benachrichtigungen.
        apps: Liste der getrackten Anwendungen.
        notification_icon: Icon-Name oder Pfad für Desktop-Benachrichtigungen.
        unlimited_windows: Tägliche Zeitfenster, in denen das Limit nicht gilt.
    """

    limit_minutes: float
    cooldown_minutes: float
    notify_thresholds_remaining_percent: list[float]
    notification_icon: str = "appointment-soon"
    default_limit_mode: LimitMode = LimitMode.SOFT
    unlimited_windows: list[UnlimitedWindow] = field(default_factory=list)

    @property
    def limit_seconds(self) -> float:
        """Limit in Sekunden."""
        return self.limit_minutes * 60

    @property
    def cooldown_seconds(self) -> float:
        """Cooldown-Dauer in Sekunden."""
        return self.cooldown_minutes * 60

    @property
    def smallest_threshold(self) -> float:
        """Kleinster konfigurierter Schwellwert (für Critical-Urgency)."""
        return min(self.notify_thresholds_remaining_percent)


@dataclass
class State:
    """Laufzeit-Zustand des Daemons (wird in screentime-state.json persistiert).

    Attributes:
        used_seconds: Bisher aufgelaufene Nutzungszeit in Sekunden.
        cooldown_started_at: Startzeitpunkt der aktuellen Cooldown-Phase (UTC).
        soft_allowed_pids: PIDs, die nach Limit-Erreichen (soft) noch laufen dürfen.
        notifications_sent: Schwellwerte, für die bereits eine Benachrichtigung gesendet wurde.
        last_poll_at: Zeitpunkt des letzten Poll-Durchlaufs (UTC).
        nag_proc: Popen-Objekt des laufenden Nagscreen.py-Prozesses (nur im Arbeitsspeicher, nicht persistiert).
    """

    used_seconds: float = 0.0
    cooldown_started_at: datetime | None = None
    soft_allowed_pids: list[int] = field(default_factory=list)
    notifications_sent: list[float] = field(default_factory=list)
    last_poll_at: datetime | None = None
    nag_proc: subprocess.Popen | None = field(default=None, init=False, repr=False)


# ---------------------------------------------------------------------------
# Config & State I/O
# ---------------------------------------------------------------------------


def load_config(path: Path) -> Config:
    """Lädt und validiert die YAML-Konfigurationsdatei.

    Args:
        path: Pfad zur screentime.yaml.

    Returns:
        Geparstes Config-Objekt.

    Raises:
        FileNotFoundError: Wenn die Config-Datei nicht existiert.
        KeyError: Wenn ein Pflichtfeld fehlt.
    """
    raw = yaml.safe_load(path.read_text())
    raw_icon = raw.get("notification_icon")
    notification_icon = "appointment-soon"
    if raw_icon:
        icon_path = (path.parent / raw_icon).resolve()
        notification_icon = str(icon_path) if icon_path.exists() else str(raw_icon)

    unlimited_windows = [
        UnlimitedWindow(
            start=dtime.fromisoformat(w["from"]),
            end=dtime.fromisoformat(w["to"]),
            days=(
                [_DAY_NAME_TO_WEEKDAY[d.lower()] for d in w["days"]]
                if "days" in w
                else None
            ),
        )
        for w in raw.get("unlimited", [])
    ]

    return Config(
        limit_minutes=float(raw["limit_minutes"]),
        cooldown_minutes=float(raw["cooldown_minutes"]),
        notify_thresholds_remaining_percent=[
            float(t) for t in raw["notify_thresholds_remaining_percent"]
        ],
        notification_icon=notification_icon,
        unlimited_windows=unlimited_windows,
        default_limit_mode=LimitMode(raw.get("default_limit_mode", "soft")),
    )


def resolve_limit_mode(db_value: str | None, default: LimitMode) -> LimitMode:
    """Wählt den Modus einer Diskette: DB-Wert, sonst Default aus der YAML.

    Raises:
        ValueError: Wenn der DB-Wert kein gültiger Modus ist.
    """
    # Leerer String aus der GUI gilt wie NULL
    if not db_value:
        return default
    return LimitMode(db_value.strip().lower())


def _parse_optional_datetime(value: str | None) -> datetime | None:
    """Parst einen ISO-8601-String in ein UTC-aware datetime oder gibt None zurück."""
    if value is None:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_state(path: Path) -> State:
    """Lädt den persistierten Zustand oder gibt einen frischen State zurück.

    Args:
        path: Pfad zur screentime-state.json.

    Returns:
        State-Objekt mit gespeicherten oder Standard-Werten.
    """
    if not path.exists():
        return State()

    raw = json.loads(path.read_text())
    return State(
        used_seconds=float(raw.get("used_seconds", 0.0)),
        cooldown_started_at=_parse_optional_datetime(raw.get("cooldown_started_at")),
        soft_allowed_pids=list(raw.get("soft_allowed_pids", [])),
        notifications_sent=list(raw.get("notifications_sent", [])),
        last_poll_at=_parse_optional_datetime(raw.get("last_poll_at")),
    )


def _build_state_dict(state: State) -> dict[str, object]:
    """Serialisiert den State in ein JSON-kompatibles Dict."""
    return {
        "used_seconds": state.used_seconds,
        "cooldown_started_at": (
            state.cooldown_started_at.isoformat() if state.cooldown_started_at else None
        ),
        "soft_allowed_pids": state.soft_allowed_pids,
        "notifications_sent": state.notifications_sent,
        "last_poll_at": (
            state.last_poll_at.isoformat() if state.last_poll_at else None
        ),
    }


def save_state(state: State, path: Path) -> None:
    """Schreibt den aktuellen Zustand atomar in die State-Datei.

    Verwendet tempfile + os.replace() für atomares Schreiben,
    damit kein korrupter Zwischenzustand entsteht.

    Args:
        state: Aktueller Daemon-Zustand.
        path: Zielpfad der State-Datei.
    """
    _write_json_atomic(path, _build_state_dict(state))


def _write_json_atomic(path: Path, data: dict[str, object]) -> None:
    """Schreibt JSON per tempfile + os.replace(), damit Leser nie halbe Dateien sehen."""
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)
    except OSError:
        os.unlink(tmp_path)
        raise


def write_current_program(path: Path, program: CurrentProgram) -> None:
    """Meldet das laufende Disketten-Programm an den Daemon."""
    _write_json_atomic(
        path, {"pgid": program.pgid, "limit_mode": program.limit_mode.value}
    )


def read_current_program(path: Path) -> CurrentProgram | None:
    """Liest die Statusdatei; fehlend oder ungültig bedeutet: kein Programm."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    pgid = raw.get("pgid")
    # bool ist eine int-Unterklasse und daher explizit auszuschließen
    if not isinstance(pgid, int) or isinstance(pgid, bool):
        return None
    # killpg(0) träfe die eigene Gruppe, killpg(1) alle Prozesse des Nutzers
    if pgid <= 1:
        return None
    try:
        return CurrentProgram(pgid=pgid, limit_mode=LimitMode(raw.get("limit_mode")))
    except ValueError:
        return None


def is_group_alive(pgid: int) -> bool:
    """Prüft per Signal 0, ob die Prozessgruppe noch Mitglieder hat."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running_program(path: Path) -> CurrentProgram | None:
    """Gibt das gemeldete Programm zurück, sofern seine Prozessgruppe noch lebt."""
    program = read_current_program(path)
    if program is None or not is_group_alive(program.pgid):
        return None
    return program


# ---------------------------------------------------------------------------
# Prozessgruppen-Steuerung
# ---------------------------------------------------------------------------


def _signal_group(pgid: int, sig: signal.Signals) -> None:
    """Sendet ein Signal an die Prozessgruppe; bereits beendete Gruppen sind kein Fehler."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        print(f"Keine Berechtigung: Prozessgruppe {pgid} konnte nicht beendet werden.")


def _wait_for_group_dead(pgid: int, timeout_secs: float) -> bool:
    """Wartet bis die Prozessgruppe leer ist; True wenn sie rechtzeitig endet."""
    deadline = time.monotonic() + timeout_secs
    while is_group_alive(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_SIGKILL_POLL_INTERVAL)
    return True


def _kill_program_group(pgid: int) -> None:
    """Beendet das Disketten-Programm synchron: SIGTERM, bei Bedarf SIGKILL.

    ~/.mute wird zuerst gelöscht und der Prozess ist bei Rückkehr garantiert tot,
    damit MuteMusicAndSplash.sh die Musik sofort zum NagScreen freigibt.
    """
    MUTE_FILE.unlink(missing_ok=True)
    _signal_group(pgid, signal.SIGTERM)
    if not _wait_for_group_dead(pgid, _SIGKILL_TIMEOUT_SECS):
        _signal_group(pgid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# Nag-Screen
# ---------------------------------------------------------------------------


def ensure_nag_visible(state: State) -> None:
    """Stellt sicher, dass der Nag-Screen sichtbar ist.

    Startet Nagscreen.py neu, falls der Prozess nicht mehr läuft.
    Popen.poll() erkennt auch per ESC geschlossene (Zombie-)NagScreens als beendet.

    Args:
        state: Aktueller Daemon-Zustand (nag_proc wird ggf. aktualisiert).
    """
    if state.nag_proc is not None and state.nag_proc.poll() is None:
        return
    subprocess.run(["pkill", "-f", "Nagscreen.py"], capture_output=True)
    if not NAG_SCREEN_SCRIPT.exists():
        print(f"Warnung: Nag-Screen-Skript nicht gefunden: {NAG_SCREEN_SCRIPT}")
        return
    state.nag_proc = subprocess.Popen(
        [
            sys.executable,
            str(NAG_SCREEN_SCRIPT),
            "--state-file",
            str(STATE_PATH),
            "--config-file",
            str(CONFIG_PATH),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# ---------------------------------------------------------------------------
# Benachrichtigungen
# ---------------------------------------------------------------------------


def send_notification(
    message: str,
    urgency: str = "normal",
    icon: str = "appointment-soon",
    timeout_ms: int = 5000,
) -> None:
    """Sendet eine Desktop-Benachrichtigung via notify-send.

    Args:
        message: Anzeigetext der Benachrichtigung.
        urgency: notify-send-Urgency ("low", "normal", "critical").
        icon: Themed icon name oder absoluter Pfad zur Icon-Datei.
        timeout_ms: Anzeigedauer in Millisekunden; erzwingt Verschwinden auch bei critical-Urgency.
    """
    subprocess.Popen(
        [
            NOTIFY_SEND_CMD,
            "-u",
            urgency,
            "-t",
            str(timeout_ms),
            "-i",
            icon,
            "Bildschirmzeit",
            message,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _format_remaining_time(seconds: float) -> str:
    """Formatiert Sekunden als lesbare deutsche Zeitangabe (z.B. '5 Minuten 30 Sekunden')."""
    total = int(seconds)
    hours = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    parts: list[str] = []
    if hours > 0:
        parts.append(f"{hours} {'Stunde' if hours == 1 else 'Stunden'}")
        if mins > 0:
            parts.append(f"{mins} {'Minute' if mins == 1 else 'Minuten'}")
        return " ".join(parts)
    if mins > 0:
        parts.append(f"{mins} {'Minute' if mins == 1 else 'Minuten'}")
        if secs > 0:
            parts.append(f"{secs} {'Sekunde' if secs == 1 else 'Sekunden'}")
        return " ".join(parts)
    return f"{secs} {'Sekunde' if secs == 1 else 'Sekunden'}"


def _build_notification_message(remaining_percent: float, limit_seconds: float) -> str:
    """Erstellt den Benachrichtigungstext mit verbleibender Zeit."""
    clamped = max(0.0, remaining_percent)
    remaining_seconds = (clamped / 100.0) * limit_seconds
    return (
        f"Noch {clamped:.0f}% verbleibend ({_format_remaining_time(remaining_seconds)})"
    )


def check_notifications(config: Config, state: State, remaining_percent: float) -> None:
    """Sendet Benachrichtigungen für noch nicht ausgelöste Schwellwerte.

    Args:
        config: Daemon-Konfiguration.
        state: Aktueller Daemon-Zustand.
        remaining_percent: Verbleibende Nutzungszeit in Prozent.
    """
    sorted_thresholds = sorted(config.notify_thresholds_remaining_percent, reverse=True)
    for threshold in sorted_thresholds:
        if remaining_percent > threshold or threshold in state.notifications_sent:
            continue
        urgency = "normal"
        message = _build_notification_message(remaining_percent, config.limit_seconds)
        send_notification(message, urgency, config.notification_icon)
        state.notifications_sent.append(threshold)


# ---------------------------------------------------------------------------
# Kern-Logik
# ---------------------------------------------------------------------------


def _reset_state(state: State) -> None:
    """Setzt den Daemon-Zustand nach Cooldown-Ende zurück."""
    state.used_seconds = 0.0
    state.cooldown_started_at = None
    state.soft_allowed_pids = []
    state.notifications_sent = []


def _needs_fast_polling(state: State) -> bool:
    """Gibt True zurück wenn Soft-Limit aktiv ist und Neustarts sofort erkannt werden sollen."""
    return bool(state.soft_allowed_pids) or state.cooldown_started_at is not None


def _handle_waiting_for_soft_close(config: Config, state: State) -> None:
    """Startet den Cooldown, sobald keine gemerkte Soft-Prozessgruppe mehr lebt.

    Neue Disketten-Starts sind in dieser Phase schon durch is_blocked() gesperrt.
    """
    still_alive = [pgid for pgid in state.soft_allowed_pids if is_group_alive(pgid)]
    if still_alive:
        state.soft_allowed_pids = still_alive
        return

    state.soft_allowed_pids = []
    state.cooldown_started_at = datetime.now(timezone.utc)
    send_notification(
        f"Cooldown gestartet – noch {_format_remaining_time(config.cooldown_seconds)} verbleibend.",
        "normal",
        config.notification_icon,
    )
    print(
        f"Soft-App geschlossen – Cooldown gestartet. ({datetime.now().strftime('%H:%M:%S')})"
    )


def _is_cooldown_active(config: Config, state: State, now: datetime) -> bool:
    """Gibt True zurück wenn ein gespeicherter Cooldown noch nicht abgelaufen ist.

    Args:
        config: Daemon-Konfiguration.
        state: Aktueller Daemon-Zustand.
        now: Aktueller Zeitpunkt (UTC-aware).

    Returns:
        True wenn `cooldown_started_at` gesetzt ist und die Cooldown-Dauer
        noch nicht verstrichen ist.
    """
    if state.cooldown_started_at is None:
        return False
    elapsed = (now - state.cooldown_started_at).total_seconds()
    return elapsed < config.cooldown_seconds


def handle_cooldown(config: Config, state: State) -> bool:
    """Verarbeitet die Cooldown-Phase.

    Args:
        config: Daemon-Konfiguration.
        state: Aktueller Daemon-Zustand.

    Returns:
        True wenn gerade Cooldown aktiv ist (Loop-Iteration soll enden).
    """
    if state.cooldown_started_at is None and state.soft_allowed_pids:
        _handle_waiting_for_soft_close(config, state)
        return True

    if state.cooldown_started_at is None:
        return False

    now = datetime.now(timezone.utc)

    if not _is_cooldown_active(config, state, now):
        state.nag_proc = None
        _reset_state(state)
        print(
            f"Cooldown beendet – Zustand zurückgesetzt. ({datetime.now().strftime('%H:%M:%S')})"
        )
        return True

    return True


def _seconds_since_last_poll(state: State) -> float:
    """Ungecappte Zeit seit dem letzten Poll, schließt ausgeschalteten Rechner ein."""
    if state.last_poll_at is None:
        return 0.0
    now = datetime.now(timezone.utc)
    return max(0.0, (now - state.last_poll_at).total_seconds())


def _calculate_elapsed(state: State) -> float:
    """Berechnet die vergangene Zeit seit dem letzten Poll (gecappt)."""
    return min(_seconds_since_last_poll(state), POLL_INTERVAL * MAX_ELAPSED_FACTOR)


def _refill_after_pause(config: Config, state: State, pause_seconds: float) -> None:
    """Gibt Pausenzeit 1:1 als Nutzungszeit zurück, höchstens bis zum vollen Limit.

    Warnschwellen, die durch das Auffüllen wieder unterschritten sind, werden
    scharf geschaltet, damit sie beim nächsten Verbrauch erneut auslösen.
    """
    state.used_seconds = max(0.0, state.used_seconds - pause_seconds)
    remaining_percent = (1.0 - state.used_seconds / config.limit_seconds) * 100.0
    state.notifications_sent = [
        t for t in state.notifications_sent if remaining_percent <= t
    ]


def _start_cooldown(config: Config, state: State, show_nag: bool) -> None:
    """Startet den Cooldown sofort, optional mit NagScreen."""
    state.cooldown_started_at = datetime.now(timezone.utc)
    if show_nag:
        ensure_nag_visible(state)
    send_notification(
        f"Cooldown gestartet – noch {_format_remaining_time(config.cooldown_seconds)} verbleibend.",
        "normal",
        config.notification_icon,
    )
    print(
        f"Limit erreicht – Cooldown gestartet. ({datetime.now().strftime('%H:%M:%S')})"
    )


def handle_limit_action(
    config: Config, state: State, program: CurrentProgram | None
) -> None:
    """Führt die Limit-Aktion für das laufende Disketten-Programm aus.

    Args:
        config: Daemon-Konfiguration.
        state: Aktueller Daemon-Zustand.
        program: Gezähltes laufendes Programm oder None.
    """
    if program is not None and program.limit_mode == LimitMode.SOFT:
        if program.pgid not in state.soft_allowed_pids:
            state.soft_allowed_pids.append(program.pgid)
        print(
            f"Limit erreicht – Warte auf Schließung der Soft-App. ({datetime.now().strftime('%H:%M:%S')})"
        )
        return

    if program is not None and program.limit_mode == LimitMode.HARD:
        _kill_program_group(program.pgid)
        _start_cooldown(config, state, show_nag=True)
        return

    _start_cooldown(config, state, show_nag=False)


def _is_unlimited(config: Config, now: datetime) -> bool:
    """Gibt True zurück wenn die aktuelle Uhrzeit in einem unlimited-Fenster liegt.

    Args:
        config: Daemon-Konfiguration.
        now: Aktueller Zeitpunkt (timezone-aware, wird in lokale Zeit umgewandelt).

    Returns:
        True wenn das Limit gerade deaktiviert ist.
    """
    local = now.astimezone()
    current = local.time().replace(tzinfo=None)
    weekday = local.weekday()
    return any(
        w.start <= current < w.end and (w.days is None or weekday in w.days)
        for w in config.unlimited_windows
    )


def _counted_program(current_path: Path) -> CurrentProgram | None:
    """Laufendes Programm, das auf das Limit angerechnet wird (disabled zählt nie)."""
    program = running_program(current_path)
    if program is None or program.limit_mode == LimitMode.DISABLED:
        return None
    return program


def poll(
    config: Config, state: State, current_path: Path = CURRENT_PROGRAM_PATH
) -> State:
    """Führt einen einzelnen Poll-Durchlauf durch.

    Args:
        config: Daemon-Konfiguration.
        state: Zustand vor diesem Durchlauf.
        current_path: Statusdatei, über die Main.py das laufende Programm meldet.

    Returns:
        Aktualisierter Zustand nach diesem Durchlauf.
    """
    if handle_cooldown(config, state):
        state.last_poll_at = datetime.now(timezone.utc)
        return state

    program = _counted_program(current_path)
    unlimited = _is_unlimited(config, datetime.now(timezone.utc))

    if program is None:
        _refill_after_pause(config, state, _seconds_since_last_poll(state))
    elif not unlimited:
        state.used_seconds += _calculate_elapsed(state)

    remaining_percent = (1.0 - state.used_seconds / config.limit_seconds) * 100.0
    if not unlimited and state.used_seconds < config.limit_seconds:
        check_notifications(config, state, remaining_percent)

    if not unlimited and state.used_seconds >= config.limit_seconds:
        handle_limit_action(config, state, program)

    state.last_poll_at = datetime.now(timezone.utc)
    return state


# ---------------------------------------------------------------------------
# Signal-Handling & Einstiegspunkt
# ---------------------------------------------------------------------------


def _setup_signal_handlers(config: Config, state_ref: list[State]) -> None:
    """Registriert Signal-Handler für sauberen Exit.

    Args:
        config: Daemon-Konfiguration (für State-Speichern).
        state_ref: Einelementige Liste, die den aktuellen State hält (Mutable-Referenz).
    """

    def _shutdown(signum: int, frame: object) -> NoReturn:
        print(f"\nSignal {signum} empfangen – Daemon wird beendet.")
        save_state(state_ref[0], STATE_PATH)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)


def main() -> None:
    """Startet den Screentime-Daemon und führt die Poll-Schleife aus."""
    print(f"Screentime-Daemon gestartet (Poll-Intervall: {POLL_INTERVAL}s).")
    print(f"Config: {CONFIG_PATH}")
    print(f"State:  {STATE_PATH}")

    config = load_config(CONFIG_PATH)
    state = load_state(STATE_PATH)

    state_ref: list[State] = [state]
    _setup_signal_handlers(config, state_ref)

    while True:
        state = poll(config, state)
        state_ref[0] = state
        save_state(state, STATE_PATH)
        sleep_interval = (
            FAST_POLL_INTERVAL if _needs_fast_polling(state) else POLL_INTERVAL
        )
        time.sleep(sleep_interval)


if __name__ == "__main__":
    main()
