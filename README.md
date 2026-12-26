# PixelDiskOne

Die PixelDiskOne ist eine Spielekonsole welche als Medium 3,5" Disketten nutzt. Das Diskettenlaufwerk wurde mit einem NFC-Reader modifiziert.

Auf dem Gerät läuft Ubuntu 24.04.5 LTS es wird ein ACR122U als NFC-Reader verwendet. Der NFC-Reader wurde wie unter https://www.jamesridgway.co.uk/install-acr122u-drivers-on-linux-mint-and-kubuntu beschrieben eingerichtet.

Um die Zeit für Kinder zu begrenzen wurde eine eigene Lösung names `ScreenTime` integriert. Die Konfigurationsdatei hierfür findet sich in `ScreenTime/screentime.yaml`. Pro Diskette legt die Spalte `limit_mode` in `NFC-Tags.db` fest, wie das Limit greift: `hard` beendet das Programm sofort, `soft` lässt es zu Ende laufen, `disabled` nimmt die Diskette ganz von der Zeitbegrenzung aus (z.B. für Erwachsene). Leer bedeutet `default_limit_mode` aus der YAML, sonst `soft`.

<p align="center">
  <img src="Pics/IMG_5425.jpg" width="50%">
</p>
<p align="center">
  <img src="Pics/IMG_5427.jpg" width="32%">
  <img src="Pics/IMG_5447.jpg" width="32%">
  <img src="Pics/IMG_5682.jpg" width="32%">
</p>

## Einrichtung

Die Python-Abhängigkeiten liegen in einem `.venv` im Projektverzeichnis, `VenvBootstrap.py` wechselt beim Start automatisch hinein. Nach einem Ubuntu-Upgrade mit neuer Python-Version muss das `.venv` neu angelegt werden.

```bash
sudo apt install python3-venv python3-tk libnotify-bin
cd ~/PixelDiskOne
rm -rf .venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Neues Spiel hinzufügen

### Core ermitteln

```bash
ls -1 ~/.config/retroarch/cores/*.so | xargs -n 1 basename
```

### Datenbankeintrag erstellen

Erstelle nun einen Datenbankeintrag in die SQLite Datei `NFC-Tags.db`.
Ein Beispieleintrag für das NES sieht so aus:

```text
retroarch -L "mesen_libretro.so" "/home/retro/Roms/nes/Super Mario Bros. + Tetris + Nintendo World Cup (E) [!].nes"
```

Ein Eintrag für ein Steam Spiel sieht dann z.B. so aus:

```text
/home/retro/PixelDiskOne/RunProtonGame.sh "/home/retro/Games/Subnautica/Subnautica.exe" "Proton 9.0 (Beta)"
```

Ein über Steam installiertes Spiel wird über seine App-ID gestartet:

```text
/home/retro/PixelDiskOne/RunSteamGame.sh 1330890
```

Es können auch andere Emulatoren oder Scripte hinzugefügt um diese via Diskette zu starten.

Über die Spalte `limit_mode` legst du fest, wie `ScreenTime` die Diskette begrenzt: `hard` für Spiele, die beim Limit sofort enden sollen, `soft` für Videos, die zu Ende laufen dürfen, `disabled` für Inhalte ohne Zeitbegrenzung. Leer lassen bedeutet den Standard aus `ScreenTime/screentime.yaml`.

Achtung: Optionen wie `--unseen` brauchen zwei Bindestriche. Eine Autokorrektur macht daraus gern einen Gedankenstrich (`—`), dann bricht das Script mit `Unbekannter Parameter` ab.

### NFC-Tag erstellen

Nun schreibt man die DatensatzID auf das NFC-Tag in einen Texteintrag. Hierfür kann man die App "NFC Tools" auf seinem Handy verwenden.

## Erleuterung der Scripte

Anbei eine unsortierte Kurzerläuterung der Scripte und Ihrer Funktion.

### Backgroundmusic

Aus einem Verzeichnis wird eine Playliste erstellt und anschließend die Musik zufällig abgespielt.

### EmbyPlayer

Steuert eine Emby Instanz an und Spielt deren Inhalte ab. Mit --help kann die Hilfe so wie Beispiele für den Aufruf angezeigt werden.

### HomeButton

Dient dazu eine URL auf den Homebutton der Fernbedienung zu legen.

### MediathekPlayer

Ein Script um Inhalte von https://mediathekviewweb.de abzuspielen.

### MuteMusicAndSplash

Läuft im Hintergrund und fadet den Splash oder die Backgroundmusic ein oder aus. Je nachdem ob ein Content läuft oder nicht.

Damit gestartete Inhalte (z.B. mpv) nicht die vom Ducking auf 0 gesetzte Lautstärke erben, darf WirePlumber gespeicherte Stream-Lautstärken nicht wiederherstellen (es merkt sie pro `media.role`, nicht pro Anwendung). Einrichten via (WirePlumber 0.4.x):

```bash
mkdir -p ~/.config/wireplumber/main.lua.d
cp wireplumber/51-disable-stream-restore.lua ~/.config/wireplumber/main.lua.d/
systemctl --user restart wireplumber
```

### NfcReaderReset

Resettet den NFC-Reader (ACR122U) per PCI-Unbind/Rebind des USB4-Host-Controllers, falls der Reader hängt. Läuft als systemd-Service (`nfc-reader-reset.service`). Aktivieren via:

```bash
sudo cp nfc-reader-reset.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable nfc-reader-reset.service
sudo systemctl start nfc-reader-reset.service   # optional: sofort testen ohne Reboot
journalctl -u nfc-reader-reset.service -b       # Log/Status seit letztem Boot prüfen
```

### PixelDiskOne-Start

Das Startscript für die PixelDiskOne. Von hier aus geht alles los.

### RunProtonGame

Dient zum starten von Windows Spielen via Proton.

### RunSteamGame

Startet ein Steam-Spiel über die App-ID.

### WithPad

Startet RetroArch oder ein natives Spiel so, dass es nur die SNES- oder nur die NES-Pads sieht:

```text
/home/retro/PixelDiskOne/WithPad.sh snes /home/retro/Games/SecretOfManaRemaster/secretofmana
```

RetroArch wird automatisch erkannt, die Pads sind dann unabhängig vom USB-Port Spieler 1 und 2. Ein `--appendconfig` mit `nes-pads.cfg`/`snes-pads.cfg` muss dabei aus dem Befehl raus:

```text
/home/retro/PixelDiskOne/WithPad.sh snes retroarch -L "snes9x2010_libretro.so" "/home/retro/Roms/snes/Super Mario Kart (U) [!].smc.zip"
```

Reagieren die Pads nur bei einem bestimmten Core nicht, steht in dessen Override (`~/.config/retroarch/config/<Core>/<Core>.cfg`) meist eine alte Pad-Nummer. Sie hat Vorrang vor `retroarch-pads.cfg`, die Zeilen `input_playerN_joypad_index` dort löschen.

Benötigt `bubblewrap`. Ab Ubuntu 24.04 muss AppArmor `bwrap` einmalig erlauben:

```bash
cd "$(mktemp -d)"
apt-get download apparmor-profiles
dpkg-deb -x apparmor-profiles*.deb x
sudo install -m 644 x/usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

### PixelDiskOne-Updater

Zieht die letze Version des Repos von Github.

### VideoSplash

Startet ein Video als Splashscreen indem es das Video auf den Desktophintergrund legt und im letzen Frame anhält.

### YoutubePlayer

Spielt ein Video oder eine Playlist (zufällige Videoauswahl) von YouTube ab.

### Extras/LoudNom

Dient zum Normalisieren der Backgroundmusic MP3's, so das alle Musikstücke die gleiche Lautstärke haben. Wenn man das Script ohne Parameter aufruft wird eine Hilfe ausgegeben.
