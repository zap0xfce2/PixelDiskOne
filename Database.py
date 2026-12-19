import sqlite3
import Notification


def read(
    tag_id: str | None, db_file: str = "NFC-Tags.db"
) -> tuple[str, str | None] | None:
    """Liefert (command, limit_mode) einer Diskette oder None, wenn sie unbekannt ist."""
    sql = sqlite3.connect(db_file)
    db = sql.cursor()

    suche = (tag_id,)
    db.execute("SELECT command, limit_mode FROM nfc_tags WHERE id=?", suche)

    result = db.fetchone()
    sql.close()

    if result:
        return result[0], result[1]
    else:
        Notification.send(
            "Datensatz nicht gefunden",
            f"Es existiert kein Datenbankeintrag für die ID {tag_id}!",
            "dialog-warning",
            "10000",
        )
        return None
