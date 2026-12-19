# ScreenTime: limit_mode pro Diskette

## Warum

Welche Programme ScreenTime zählt, steht heute doppelt: in `NFC-Tags.db` und als `apps:`-Liste in `screentime.yaml`. Neue Disketten werden leicht vergessen. Steam-, Proton- und Emby-Spiele, `zelda3`, OpenDana und 3DNewLand zählen deshalb aktuell gar nicht. Künftig soll allein die Diskette bestimmen, ob und wie gezählt wird. Gepflegt wird das in der bestehenden GUI-App für `NFC-Tags.db`.

## Ziele

- Gezählt wird genau das Programm, das `Main.py` von einer Diskette gestartet hat.
- `limit_mode` pro Diskette mit den Werten `hard`, `soft` oder `disabled`.
- Rangfolge: Wert in der DB, sonst `default_limit_mode` in der YAML, sonst `soft`.
- `disabled` (z. B. Emby für Erwachsene): Die Zeit zählt nicht, kein Limit beendet das Programm, und es startet auch bei aufgebrauchtem Limit oder während eines Cooldowns. Während es läuft, füllt sich die Zeit wie in einer Pause auf.

## Nicht-Ziele

- Kein `limit_minutes` pro Diskette. Es bleibt ein gemeinsamer Zeittopf aus der YAML. Lässt sich später als weitere Spalte nachrüsten.
- Programme, die ohne Diskette gestartet werden, zählen nicht. Die Kinder kommen ohne Diskette an nichts heran.
- Keine Änderungen an der GUI-App, sie liegt nicht in diesem Repo. Sie muss die neue Spalte selbst anbieten.

## Ansätze

1. **Gewählt:** `Main.py` meldet das laufende Programm über eine Statusdatei. Das baut auf dem `~/.mute`-Mechanismus mit Hintergrund-Thread auf und ist robust für Wrapper, AppImages und Steam.
2. Verworfen: ScreenTime liest die DB und sucht die Befehle in `/proc`. Prozessnamen weichen vom Befehl ab, zum Beispiel bei Wrappern, AppImages oder dem Steam-reaper.
3. Verworfen: `~/.mute` als Signal mitbenutzen. Das vermischt zwei Aufgaben, und ScreenTime löscht `~/.mute` beim harten Limit ohnehin.

## Design

**DB:** `ALTER TABLE nfc_tags ADD COLUMN limit_mode TEXT`, `NULL` bedeutet Standard. Die Änderung wird direkt an der versionierten `NFC-Tags.db` vorgenommen. `Database.read()` liefert `command` und `limit_mode`. Unbekannte Werte werden mit einer Warnung wie `NULL` behandelt.

**YAML:** Die Einträge `apps:` und `title_blacklist` entfallen. Neu ist der optionale Eintrag `default_limit_mode: soft`.

**Main.py:**
- Ermittelt den effektiven Modus.
- Bei `disabled` entfällt die Prüfung mit `ScreenTimeChecker.is_blocked()`, und es wird keine Statusdatei geschrieben.
- Sonst schreibt `Main.py` nach erfolgreichem `Popen` die Datei `~/.screentime-current.json` (versteckt im Home-Verzeichnis wie `~/.mute`, nicht im Git-Repo) mit `{"pgid": …, "limit_mode": …}`, atomar per tempfile und `os.replace`.
- `_unmute_when_finished()` löscht die Statusdatei zusammen mit `~/.mute`. Dabei gilt derselbe Schutz bei schnellem Diskettenwechsel.
- `PixelDiskOne-Start.sh` räumt die Statusdatei beim Start mit ab, wie `~/.mute`. Sonst könnte nach einem Neustart eine wiederverwendete PGID fälschlich als laufendes Programm gelten.

**ScreenTimeTracker.py:**
- Das `/proc`-Scanning über `config.apps` wird ersetzt. Ein Programm „läuft“, wenn die Statusdatei existiert und die Prozessgruppe noch lebt (`os.killpg(pgid, 0)`).
- `hard` beim Limit: `~/.mute` löschen, `killpg` mit SIGTERM, Überlebende mit SIGKILL beenden, NagScreen zeigen und den Cooldown sofort starten.
- `soft` beim Limit: Die PGID wird gemerkt. Der Cooldown startet, sobald die Gruppe nicht mehr lebt.
- Das 1:1-Auffüllen bleibt. „Keine App läuft“ heißt dabei: keine Statusdatei oder Gruppe tot.

**ScreenTimeChecker.py:** `is_blocked()` bleibt unverändert. Die Ausnahme für `disabled` liegt in `Main.py`.

## Dem Umsetzer überlassen

- Toter Code fällt weg: `AppConfig`, `find_app_pids`, `get_mpv_title`, `cooldown_notified_pids` und die Logik für neue PIDs während der Soft-Wartephase. Während der Wartephase und im Cooldown blockt `is_blocked()` neue Disketten ohnehin.
- Wie die Statusdatei gelesen und gelöscht wird (`unlink(missing_ok=True)`).
- Tests in `ScreenTime/tests/` für die Rangfolge des Modus, `hard`, `soft`, `disabled` und das Auffüllen.
- `CLAUDE.md` und `README.md` aktualisieren.
