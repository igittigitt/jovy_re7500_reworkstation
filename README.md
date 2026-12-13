# Jovy Systems RE-7500 – Control & Profiler

![Jovy Systems RE-7500](docs/product_images/jovy-systems-re-7500-front.jpg)

Eine moderne, quelloffene Python-Steuerungssoftware für die **Jovy Systems RE-7500** IR-BGA-Reworkstation als Ersatz für die veraltete Original-Software (*Jovy RE-7500 Control Room v3.06*).

---

## Intention

Die Hardware der Jovy RE-7500 ist nach wie vor solide, die originale Windows-Software (*Control Room v3.06*) bereitet unter aktuellen Windows-Versionen jedoch zunehmend Probleme. Unter anderem enthält sie einen bekannten Bug (`FTDI.OpenByIndex(0)`), durch den blind der erste gefundene FTDI-Adapter geöffnet wird – sobald ein weiterer USB-Seriell-Wandler am PC angeschlossen ist, schlägt die Verbindung fehl oder spricht das falsche Gerät an.

Mithilfe von KI wurde das serielle/USB-Protokoll der Station aus der Original-Software analysiert, vollständig dokumentiert und darauf aufbauend eine schlanke, erweiterbare Desktop-Anwendung in **Python (Tkinter)** entwickelt – um die Station wieder zuverlässig nutzbar zu machen und gemeinsam mit der Community weiter zu optimieren.

---

## Aktuelle Umsetzung (v1.0.7)

- **Saubere serielle Kommunikation (`src/jovy_protocol.py`):**
  - Kommunikation über den virtuellen COM-Port des internen FT232R (`115200 Baud, 8N1`) via `pyserial`.
  - Automatische Port-Erkennung (`auto_detect_jovy_port`) sowie manuelle COM-Port-Auswahl (kein blinder `OpenByIndex(0)`-Zugriff).
  - Vollständige Statusabfrage (Thermoelement-Temperatur, Lower Heater, Upper Heater, Park-/Normal-Modus, Cooling Fan) und Steuerung über das Tasten-Emulationsprotokoll der Station.
- **Live-GUI & Telemetrie (`src/jovy_gui.py`):**
  - Echtzeit-Temperaturkurve mit Soll-/Ist-Verlauf.
  - Übersichtliche Statusanzeige für beide Heizer, Lüfter, Park-Position und Sensorzustand.
  - CSV-Logging aller Messwerte und Zustände.
  - Mehrsprachige Oberfläche (`src/jovy_i18n.py`).
- **Profil- & Programmsteuerung (`src/jovy_controller.py`):**
  - **Simple Program:** Einfacher Ablauf mit Zieltemperatur und Haltezeit.
  - **Curve Profiles:** Mehrstufige Löt- und Entlötprofile im JSON-Format (inkl. integrierter Presets, Hysterese, Temperaturkorridor und Pickup-Zeitfenster).
  - Profile werden unter Windows automatisch in `%APPDATA%\JovyRE7500Control\profiles\` verwaltet.
- **Dokumentation (`/docs`):**
  - [docs/protocol.md](docs/protocol.md) – Vollständige Beschreibung des seriellen/USB-Protokolls.
  - [docs/profile_format.md](docs/profile_format.md) – JSON-Schema und Ableitungsregeln für eigene Profile aus Bauteil-Datenblättern.

---

## Download & Nutzung

### Option 1: Fertige Windows-EXE herunterladen (ohne Python-Installation)

1. Lade die aktuelle ausführbare Datei direkt aus dem Repository herunter:
   👉 **[JovyRE7500Control.exe herunterladen](https://github.com/igittigitt/jovy_re7500_reworkstation/raw/main/dist/JovyRE7500Control.exe)** *(ca. 14 MB, Standalone-Build)*
2. Jovy RE-7500 per USB an den PC anschließen und einschalten (FTDI-VCP-Treiber muss unter Windows installiert sein).
3. `JovyRE7500Control.exe` starten, COM-Port auswählen (oder automatisch erkennen lassen) und verbinden.

### Option 2: Direkt aus dem Quellcode starten

Voraussetzung: **Python 3** (inkl. `tkinter`) und `pyserial`.

```powershell
git clone https://github.com/igittigitt/jovy_re7500_reworkstation.git
cd jovy_re7500_reworkstation
python -m pip install pyserial
python src/main.py
```

### Option 3: EXE selbst bauen

Für den Standalone-Build wird `pyinstaller` benötigt:

```powershell
python -m pip install pyserial pyinstaller
python build.py
```

Die fertige Datei landet anschließend unter `dist/JovyRE7500Control.exe`.

---

## Mitwirken

Feedback, Testberichte (auch unter Linux/macOS), neue Bauteilprofile sowie Pull Requests sind herzlich willkommen!
