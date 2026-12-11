# Projekt-Richtlinien: Jovy RE-7500 Reworkstation

## Dokumentationsregel

- **Wissensspeicherung:** Alles Wissen, das in diesem Projekt zusammengetragen wird, ist thematisch getrennt in eigenen Markdown-Dateien (`.md`) im Verzeichnis `/docs` zu speichern.
- **Referenzierung:** In dieser `AGENTS.md` werden keine detaillierten Wissensinhalte abgelegt, sondern ausschließlich die jeweiligen Markdown-Dateien aus `/docs` thematisch referenziert.

## Wissensbasis (`/docs`)

- [protocol.md](docs/protocol.md) – Vollständige Beschreibung des seriellen/USB-Protokolls der Jovy RE-7500 (Schnittstelle, Statusabfrage, Tasten-/Heizerbefehle, EEPROM/Profile, bekannte Bugs der Original-Software).
- [profile_format.md](docs/profile_format.md) – JSON-Schema, Heizstufen-Codes und Ableitungsregeln für eigene Löt-/Entlötprofile aus Bauteil-Datenblättern.
