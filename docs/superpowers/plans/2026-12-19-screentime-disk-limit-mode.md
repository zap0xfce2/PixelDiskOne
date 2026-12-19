# ScreenTime limit_mode pro Diskette – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ScreenTime zählt genau das Programm, das `Main.py` von einer Diskette gestartet hat. Ob es hart, weich oder gar nicht begrenzt wird, steht pro Diskette in `NFC-Tags.db`.

**Architecture:** `Main.py` schreibt nach dem Start die Datei `~/.screentime-current.json` mit `{pgid, limit_mode}` und löscht sie beim Prozessende im bestehenden `_unmute_when_finished`-Thread. `ScreenTimeTracker.py` ersetzt das `/proc`-Scanning über `config.apps` durch das Lesen dieser Datei und arbeitet auf der Prozessgruppe (`os.killpg`).

**Tech Stack:** Python 3.12, sqlite3, PyYAML, pytest. Tests laufen im `.venv`, lokal ohne `.venv` in einer Scratch-venv mit `pyyaml` und `pytest`.

**Spec:** `docs/superpowers/specs/2026-12-19-screentime-disk-limit-mode-design.md`

## Global Constraints

- `limit_mode`-Werte: genau `hard`, `soft`, `disabled`.
- Rangfolge: DB-Wert, dann `default_limit_mode` in `screentime.yaml`, sonst `soft`.
- Unbekannter DB-Wert: Warnung über `Console.error` und Behandlung wie `NULL`.
- Statusdatei: `~/.screentime-current.json`, atomar per tempfile und `os.replace()`.
- `disabled`: keine Statusdatei, keine Prüfung mit `is_blocked()`, Start auch im Cooldown.
- Es bleibt ein gemeinsamer Zeittopf (`limit_minutes` aus der YAML). Kein `limit_minutes` pro Diskette.
- Für Code und Commits gelten die Regeln aus `~/.claude/CLAUDE.md`: Type Hints, keine bare `except`, Funktionen ≤ 30 Zeilen, Conventional Commits auf Englisch, keine AI-Attribution.
- `ScreenTime/tests/` steht in `.gitignore`. Tests werden geschrieben und ausgeführt, aber nicht committet.

## Review Focus

1. Kaputte Statusdatei (ungültiges JSON, fehlende Keys, unbekannter Modus): Sie gilt als „kein Programm läuft“, der Daemon stürzt nicht ab. → Task 2
2. Statusdatei vorhanden, Prozessgruppe aber tot (Absturz von `Main.py`): Sie gilt als „läuft nicht“, die Zeit füllt sich auf. → Task 2
3. Alte `screentime.yaml` enthält noch `apps:`: Der Eintrag wird ignoriert, kein Absturz. → Task 1
4. Daemon-Neustart während der Soft-Wartephase: Die PGID in `soft_allowed_pids` wird weiter überwacht, und der Cooldown startet, wenn die Gruppe stirbt. → Task 3
5. Hartes Limit bei einem Steam-Wrapper: `killpg` trifft die Wrapper-Gruppe, und deren `cleanup()`-Trap beendet den Spielbaum. Das ist nicht unit-testbar und wird auf dem Gerät geprüft. → Task 4, Schritt „Geräte-Check“

---

### Task 1: LimitMode `disabled`, Config ohne `apps`, Modus-Auflösung

**Files:**
- Modify: `ScreenTime/ScreenTimeTracker.py` (`LimitMode`, `Config`, `load_config`, neu `resolve_limit_mode`)
- Modify: `ScreenTime/screentime.yaml` (`apps:` raus, `default_limit_mode: soft` rein)
- Test: `ScreenTime/tests/test_screentime_tracker.py`

**Interfaces:**
- Produces: `LimitMode.DISABLED = "disabled"`; `Config.default_limit_mode: LimitMode = LimitMode.SOFT` (das Feld `apps` entfällt); `resolve_limit_mode(db_value: str | None, default: LimitMode) -> LimitMode`, das bei einem unbekannten `db_value` `ValueError` wirft.

- [ ] **Step 1: Failing Tests schreiben**

```python
def test_resolve_uses_db_value():
    assert stt.resolve_limit_mode("hard", stt.LimitMode.SOFT) == stt.LimitMode.HARD

def test_resolve_falls_back_to_default():
    assert stt.resolve_limit_mode(None, stt.LimitMode.DISABLED) == stt.LimitMode.DISABLED

def test_resolve_rejects_unknown():
    with pytest.raises(ValueError):
        stt.resolve_limit_mode("bogus", stt.LimitMode.SOFT)

def test_load_config_defaults_to_soft(tmp_path):  # YAML ohne default_limit_mode, mit Alt-Eintrag apps:
    assert stt.load_config(_yaml(tmp_path, apps=[{"name": "mpv", "limit_mode": "soft"}])).default_limit_mode == stt.LimitMode.SOFT

def test_load_config_reads_default_limit_mode(tmp_path):
    assert stt.load_config(_yaml(tmp_path, default_limit_mode="hard")).default_limit_mode == stt.LimitMode.HARD
```
`_yaml(tmp_path, **extra)` schreibt eine minimale YAML (`limit_minutes: 20`, `cooldown_minutes: 45`, `notify_thresholds_remaining_percent: [30]`) plus `extra` und gibt den Pfad zurück. Die bestehenden Tests stellen `_config()` auf `default_limit_mode` statt `apps` um.

- [ ] **Step 2:** `pytest ScreenTime/tests -q` ausführen. Erwartet: FAIL, weil `resolve_limit_mode` und `DISABLED` fehlen.
- [ ] **Step 3: Implementieren.** `resolve_limit_mode` nutzt `LimitMode(db_value)`, wenn ein Wert da ist, sonst `default`. `load_config` liest `raw.get("default_limit_mode", "soft")` und ignoriert `apps`. In `screentime.yaml` den `apps:`-Block durch `default_limit_mode: soft` ersetzen.
- [ ] **Step 4:** `pytest ScreenTime/tests -q` ausführen. Erwartet: Die neuen Tests sind grün, die `poll`-Tests sind noch rot oder werden in Task 3 angepasst.
- [ ] **Step 5: Commit** `feat(screentime): add disabled limit mode and default_limit_mode config`

---

### Task 2: Statusdatei für das laufende Programm

**Files:**
- Modify: `ScreenTime/ScreenTimeTracker.py` (neue Konstante, Dataclass und Funktionen)
- Test: `ScreenTime/tests/test_screentime_tracker.py`

**Interfaces:**
- Consumes: `LimitMode` (Task 1)
- Produces:
  - `CURRENT_PROGRAM_PATH = Path.home() / ".screentime-current.json"`
  - `@dataclass(frozen=True) class CurrentProgram: pgid: int; limit_mode: LimitMode`
  - `write_current_program(path: Path, program: CurrentProgram) -> None`, atomar wie `save_state`
  - `read_current_program(path: Path) -> CurrentProgram | None`: gibt `None` zurück, wenn die Datei fehlt, das JSON ungültig ist, ein Key fehlt, der Typ falsch ist oder der Modus unbekannt ist
  - `is_group_alive(pgid: int) -> bool`: `os.killpg(pgid, 0)`; `ProcessLookupError` ergibt `False`, `PermissionError` ergibt `True`
  - `running_program(path: Path) -> CurrentProgram | None`: das Ergebnis von `read_current_program`, aber nur wenn `is_group_alive(pgid)`

- [ ] **Step 1: Failing Tests schreiben**

```python
def test_current_program_roundtrip(tmp_path):
    p = tmp_path / "cur.json"; stt.write_current_program(p, stt.CurrentProgram(123, stt.LimitMode.HARD))
    assert stt.read_current_program(p) == stt.CurrentProgram(123, stt.LimitMode.HARD)

def test_read_missing_file_is_none(tmp_path):
    assert stt.read_current_program(tmp_path / "nope.json") is None

def test_read_corrupt_json_is_none(tmp_path):      # Datei mit Inhalt "{kaputt"
def test_read_unknown_mode_is_none(tmp_path):      # {"pgid": 1, "limit_mode": "bogus"}
def test_read_missing_pgid_is_none(tmp_path):      # {"limit_mode": "soft"}
    # jeweils: assert stt.read_current_program(p) is None

def test_running_program_ignores_dead_group(tmp_path, monkeypatch):
    monkeypatch.setattr(stt, "is_group_alive", lambda pgid: False)
    # Datei mit gültigem Inhalt
    assert stt.running_program(p) is None

def test_is_group_alive_for_own_group():
    assert stt.is_group_alive(os.getpgrp()) is True
```

- [ ] **Step 2:** `pytest ScreenTime/tests -q -k "current or running or group"` ausführen. Erwartet: FAIL.
- [ ] **Step 3: Implementieren** wie in den Interfaces beschrieben. Die Validierung an der Systemgrenze passiert in `read_current_program`. `pgid` muss ein `int` sein (`bool` ausgeschlossen).
- [ ] **Step 4:** Tests erneut ausführen. Erwartet: PASS.
- [ ] **Step 5: Commit** `feat(screentime): add current-program status file helpers`

---

### Task 3: Tracker arbeitet auf dem laufenden Programm statt auf `/proc`-Scans

**Files:**
- Modify: `ScreenTime/ScreenTimeTracker.py`: `poll`, `handle_limit_action`, `handle_cooldown`, `_handle_waiting_for_soft_close`, die Hard-Kill-Helfer; Entfernen von `AppConfig`, `find_app_pids`, `get_mpv_title`, `_is_title_blacklisted`, `_get_comm`, `kill_pids`, `cooldown_notified_pids`
- Test: `ScreenTime/tests/test_screentime_tracker.py`

**Interfaces:**
- Consumes: `running_program`, `CURRENT_PROGRAM_PATH`, `is_group_alive`, `CurrentProgram` (Task 2)
- Produces: `poll(config: Config, state: State, current_path: Path = CURRENT_PROGRAM_PATH) -> State`; `handle_limit_action(config: Config, state: State, program: CurrentProgram | None) -> None`. `State.soft_allowed_pids` enthält ab jetzt PGIDs. Feldname und JSON-Key bleiben gleich, damit gespeicherte States lesbar bleiben.

Verhalten:
- `poll` ermittelt `program = running_program(current_path)`. Ist es `None` oder `DISABLED`, ist das eine Pause, und `_refill_after_pause` greift. Sonst wird die Zeit wie bisher hochgezählt.
- `hard` beim Limit: `~/.mute` löschen, `os.killpg(pgid, SIGTERM)`, bis `_SIGKILL_TIMEOUT_SECS` auf `not is_group_alive` warten, dann `SIGKILL`, NagScreen anzeigen und den Cooldown starten.
- `soft` beim Limit: `soft_allowed_pids = [pgid]`. `_handle_waiting_for_soft_close` startet den Cooldown, sobald keine der gemerkten Gruppen mehr lebt. Die Erkennung neuer PIDs entfällt.
- Im Cooldown wird nicht mehr nach neuen PIDs gesucht. `is_blocked()` verhindert neue Starts.

- [ ] **Step 1: Failing Tests schreiben.** Die bestehenden Auffüll-Tests werden auf `monkeypatch.setattr(stt, "running_program", lambda path: None)` bzw. `CurrentProgram(4242, SOFT)` umgestellt. Neu:

```python
def test_disabled_program_counts_as_pause(...):   # running_program -> CurrentProgram(1, DISABLED), used 10 min, Pause 5 min
    assert state.used_seconds == pytest.approx(5 * MINUTE, abs=1)

def test_hard_limit_kills_group_and_starts_cooldown(...):  # used == limit, HARD; killpg + ensure_nag_visible + send_notification gemockt
    assert killed == [(4242, signal.SIGTERM)]   # aus gemocktem os.killpg aufgezeichnet
def test_hard_limit_sets_cooldown(...):
    assert state.cooldown_started_at is not None

def test_soft_limit_remembers_pgid(...):          # used == limit, SOFT
    assert state.soft_allowed_pids == [4242]

def test_soft_wait_starts_cooldown_when_group_dead(...):  # State(soft_allowed_pids=[4242]), is_group_alive -> False
    assert state.cooldown_started_at is not None

def test_soft_wait_keeps_waiting_while_group_alive(...):  # is_group_alive -> True
    assert state.cooldown_started_at is None
```

- [ ] **Step 2:** `pytest ScreenTime/tests -q` ausführen. Erwartet: Die neuen Tests sind FAIL.
- [ ] **Step 3: Implementieren** nach der Verhaltensliste. Die entfernten Symbole löschen und mit `grep -rn` prüfen, dass `ScreenTimeChecker.py` und `NagScreen.py` keins davon nutzen.
- [ ] **Step 4:** `pytest ScreenTime/tests -q` und `python3 -m py_compile ScreenTime/*.py` ausführen. Erwartet: alles grün.
- [ ] **Step 5: Commit** `refactor(screentime): track disk-launched program via status file instead of /proc scan`

---

### Task 4: Main.py schreibt die Statusdatei und behandelt `disabled`

**Files:**
- Modify: `Database.py` (`read` liefert `tuple[str, str | None] | None`)
- Modify: `NFC-Tags.db` (`ALTER TABLE nfc_tags ADD COLUMN limit_mode TEXT`)
- Modify: `Main.py` (Tag-Auswertung, `on_connect`, `start_process`, `_mute_while_running`, `_unmute_when_finished`)
- Modify: `PixelDiskOne-Start.sh` (`rm -f "$HOME/.screentime-current.json"` neben `~/.mute`)

**Interfaces:**
- Consumes: `resolve_limit_mode`, `LimitMode`, `CurrentProgram`, `write_current_program`, `CURRENT_PROGRAM_PATH`, `load_config` aus `ScreenTimeTracker` (Task 1, 2)
- Produces: `Database.read(tag_id) -> tuple[str, str | None] | None` mit `SELECT command, limit_mode`

Ablauf in `on_connect`:
1. `_read_tag_value(tag)` aus `start_process` herausziehen.
2. `Database.read` aufrufen.
3. Den Modus über `resolve_limit_mode(db_value, load_config(...).default_limit_mode)` ermitteln. Bei `ValueError` `Console.error` aufrufen und den YAML-Default nehmen.
4. Nur wenn der Modus nicht `DISABLED` ist, `is_blocked()` prüfen.
5. `start_process(command, mode)` aufrufen.

Nach `Popen` legt `_mute_while_running(proc, mode)` `~/.mute` an. Ist der Modus nicht `DISABLED`, schreibt es zusätzlich `CurrentProgram(os.getpgid(proc.pid), mode)`. `_unmute_when_finished` löscht beide Dateien unter derselben `_current_proc`-Bedingung.

- [ ] **Step 1:** DB-Spalte anlegen: `sqlite3 NFC-Tags.db "ALTER TABLE nfc_tags ADD COLUMN limit_mode TEXT"`. Mit `sqlite3 NFC-Tags.db ".schema nfc_tags"` prüfen. Erwartet: Die Spalte `limit_mode TEXT` ist da.
- [ ] **Step 1b:** Werte setzen (Vorgabe Nutzer): `sqlite3 NFC-Tags.db "UPDATE nfc_tags SET limit_mode='disabled' WHERE id=2; UPDATE nfc_tags SET limit_mode='hard' WHERE command LIKE 'retroarch %'"`. id 2 ist die Erwachsenen-Emby-Diskette (`firefox --kiosk …emby…`). Die `EmbyPlayer.sh`-Disketten für die Kinder bleiben leer, also `soft`. Prüfen mit `sqlite3 NFC-Tags.db "select limit_mode, count(*) from nfc_tags group by 1"`. Erwartet: `disabled|1`, `hard|48`, und der Rest ist leer.
- [ ] **Step 2:** `Database.py`, `Main.py` und `PixelDiskOne-Start.sh` wie beschrieben ändern.
- [ ] **Step 3:** `/private/tmp/claude-501/s/081838753424/scratchpad/check_mute.py` erweitern. Der Check verifiziert, dass bei `SOFT` beide Dateien während der Laufzeit existieren und nach dem Ende weg sind, und dass bei `DISABLED` nur `~/.mute` entsteht. Ausführen mit `python3 …/check_mute.py Main.py <scratch-dir>`. Erwartet: `alle Checks ok`.
- [ ] **Step 4:** `python3 -m py_compile Main.py Database.py && bash -n PixelDiskOne-Start.sh` ausführen. Erwartet: keine Ausgabe.
- [ ] **Step 5: Commit** `feat: per-disk limit_mode from NFC-Tags.db drives screentime`
- [ ] **Geräte-Check (nach dem Merge, vom Nutzer):**
  1. Steam-Diskette auf `hard` stellen und `limit_minutes: 1` setzen. Erwartet: Das Spiel endet, der NagScreen erscheint, die Musik setzt ein.
  2. Emby-Diskette auf `disabled` stellen und während eines Cooldowns einlegen. Erwartet: Emby startet.

---

### Task 5: Doku

**Files:**
- Modify: `CLAUDE.md` (Abschnitte Architektur ScreenTime, Konfiguration, `Main.py`, Externe Nutzung; Hinweis, dass die GUI-App die Spalte `limit_mode` kennen muss)
- Modify: `README.md`, falls dort die `apps:`-Konfiguration beschrieben ist

- [ ] **Step 1:** Alle Erwähnungen von `apps:`, `title_blacklist`, `find_app_pids`, `cooldown_notified_pids` und `get_mpv_title` in `CLAUDE.md` und `README.md` ersetzen. Prüfen mit `grep -n "title_blacklist\|find_app_pids\|cooldown_notified_pids\|get_mpv_title" CLAUDE.md README.md`. Erwartet: keine Treffer.
- [ ] **Step 2: Commit** `docs: describe per-disk limit_mode` (betrifft nur `README.md`, weil `CLAUDE.md` gitignored ist)
