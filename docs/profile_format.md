# Jovy RE-7500 – Format für Kurven-Profile (JSON)

Dieses Dokument beschreibt das JSON-Dateiformat für Löt- und Entlötprofile von **JovyRE7500Control** (`CurveProfile` / `CurveSegment` aus [jovy_controller.py](../src/jovy_controller.py)). Es dient als Referenz, um aus Bauteil- oder Lotpasten-Datenblättern direkt gültige Profile zu generieren.

---

## 1. Speicherort & Dateiname

- **Standard-Ordner (Windows):** `%APPDATA%\JovyRE7500Control\profiles\`
- **Dateiendung:** `.json` (UTF-8)
- **Dateiname:** Möglichst eindeutiger Name ohne Sonderzeichen (z. B. `BGA_Altera_CycloneII_SnAgCu.json`). Alle `.json`-Dateien in diesem Ordner erscheinen automatisch im Profil-Dropdown der Software.

---

## 2. JSON-Schema

```json
{
  "name": "Bauteilname / Lottyp",
  "hysteresis_c": 2.0,
  "corridor_c": 5.0,
  "pickup_start_s": 240,
  "pickup_end_s": 255,
  "pickup_max_hold_s": 30,
  "preheat_start_temp_c": 50.0,
  "segments": [
    {
      "name": "Preheat (Rampe)",
      "duration_s": 90,
      "target_temp_c": 130.0,
      "lh_max_level": 3,
      "uh_max_level": 1,
      "fan_on": false
    }
  ]
}
```

### Top-Level-Felder (`CurveProfile`)

| Feld | Typ | Standard | Beschreibung |
|---|---|---|---|
| `name` | `string` | `"Unbenannt"` | Anzeigename des Profils im Dropdown und Kurven-Editor. |
| `hysteresis_c` | `number` | `2.0` | Regel-Hysterese in °C für die Zweipunkt-Regelung (Heizer aus bei `Ist >= Soll`, wieder an bei `Ist <= Soll - hysteresis_c`). |
| `corridor_c` | `number` | `5.0` | Toleranz-Korridor (`±°C`) um die Soll-Kurve für die Live-Abweichungsanzeige im Graphen. |
| `pickup_start_s` | `integer \| null` | `null` | Optionaler frühester Zeitpunkt (in Sekunden ab Profilstart) zum Abheben des Chips (als grüner Korridor im Graphen markiert). |
| `pickup_end_s` | `integer \| null` | `null` | Optionaler spätester Zeitpunkt (in Sekunden ab Profilstart) zum Abheben des Chips. |
| `pickup_max_hold_s` | `integer` | `30` | Maximale Haltezeit (in Sekunden) beim Schwimm-Test-Dialog, bevor automatisch die Abkühlphase startet (kann im Dialog per „Restart“ zurückgesetzt werden). |
| `preheat_start_temp_c` | `number` | `50.0` | Start-Vorwärmtemperatur (°C): Vor dem eigentlichen Kurvenstart heizt die Unterhitze auf diesen Wert vor (`0` = deaktiviert). |
| `wait_for_target` | `boolean` | `true` | Bei `true` wartet die Steuerung am Ende einer Heizphase, bis die Ist-Temperatur mindestens `target_temp_c - corridor_c` erreicht hat, bevor das nächste Segment startet. |
| `segments` | `array` | `[]` | Geordnete Liste von `CurveSegment`-Objekten (mindestens 1 Segment). |

### Segment-Felder (`CurveSegment`)

| Feld | Typ | Pflicht / Standard | Beschreibung |
|---|---|---|---|
| `name` | `string` | Pflicht | Phasenname (z. B. `"Preheat"`, `"Soak"`, `"Reflow Peak"`, `"Cooldown"`). |
| `duration_s` | `integer` | Pflicht (`>= 5`) | Dauer des Segments in Sekunden. Die Solltemperatur wird über `duration_s` linear vom Endwert des vorherigen Segments (bzw. der Starttemperatur im 1. Segment) auf `target_temp_c` interpoliert. |
| `target_temp_c` | `number` | Pflicht | Zieltemperatur am **Ende** des Segments in °C. |
| `lh_max_level` | `integer` | `3` (`REFLOW`) | Maximal erlaubte Leistungsstufe der **Unterhitze (L.H.)** während dieses Segments. |
| `uh_max_level` | `integer` | `1` (`OFF`) | Maximal erlaubte Leistungsstufe der **Oberhitze (U.H.)** während dieses Segments. |
| `fan_on` | `boolean` | `false` | `true` für Abkühlsegmente: schaltet beide Heizer auf `OFF` (`1`) und aktiviert den Kühllüfter (funktioniert hardwareseitig nur im `PARK` Mode). |
| `pickup` | `boolean` | `false` | `true` kennzeichnet eine Entlöt-/Abhebe-Phase (in der Grafik farblich und mit Pickup-Symbol hervorgehoben; dient auch als automatisches Abhebe-Fenster, falls `pickup_start_s`/`pickup_end_s` nicht gesetzt sind). |

---

## 3. Gültige Heizstufen-Codes (`lh_max_level`, `uh_max_level`)

| Wert | Unterhitze (`lh_max_level`) | Oberhitze (`uh_max_level`) | Hinweise |
|---|---|---|---|
| `1` | `OFF` | `OFF` | Heizer aus |
| `2` | `PREHEAT` (~400 °C Element) | `REFLOW` (~600 °C Element) | Achtung: `2` bedeutet bei L.H. *PREHEAT*, bei U.H. bereits *REFLOW*! |
| `3` | `REFLOW` (~500 °C Element) | `FAST REFLOW` (~800 °C Element) | Oberhitze nur im `NORMAL` Mode aktiv |
| `4` | `FAST REFLOW` (~750 °C Element) | *(ungültig für U.H.)* | L.H. `FAST REFLOW` nur mit Vorsicht bei großen PCBs nutzen |

---

## 4. Regeln zur Ableitung aus Datenblättern (Jovy RE-7500)

1. **Rampen & Haltephasen:**
   - Ein **Temperaturanstieg** (z. B. 25 °C → 150 °C mit 1,5 °C/s) wird als ein Segment mit `duration_s = (150 - 25) / 1.5 ≈ 83` s und `target_temp_c = 150.0` modelliert.
   - Eine **Haltephase** (z. B. Peak-Haltezeit / TAL) erhält als `target_temp_c` denselben Wert wie das vorherige Segment und als `duration_s` die gewünschte Haltedauer.
2. **Thermische Trägheit der Keramikstrahler kompensieren:**
   - Die IR-Keramikstrahler der RE-7500 heizen nach dem Abschalten noch ca. **10–15 Sekunden** nach (Überschwingen).
   - Bei empfindlichen Bauteilen die Peak-Zieltemperatur im Profil ggf. **5–10 °C unter** dem absoluten Datenblatt-Maximum (`T_peak_max`) ansetzen oder vor dem Peak eine kürzere/sanftere Stufe (`uh_max_level = 2` statt `3`) wählen.
3. **Unterhitze vs. Oberhitze sinnvoll kombinieren:**
   - **Preheat:** Unterhitze (`lh_max_level = 3`), ggf. Oberhitze sanft (`uh_max_level = 2`, `REFLOW`) mitlaufen lassen, damit der Keramikstrahler bis zur Soak-Phase bereits vorgewärmt ist.
   - **Soak:** Unterhitze halten (`lh_max_level = 3`), Oberhitze (`uh_max_level = 2`).
   - **Reflow / Peak:** Unterhitze stabilisierend (`lh_max_level = 3`), Oberhitze auf `2` (`REFLOW`) oder bei großen BGAs/bleifrei auf `3` (`FAST REFLOW`).
   - **Cooldown:** `fan_on: true`, `lh_max_level: 1`, `uh_max_level: 1`.
4. **Sicherheit:**
   - Standard-Sicherheitsgrenze in der Software ist `260 °C` (bei `Ist >= SafetyMax` erfolgt Not-Aus).

---

## 5. Beispiel: Bleifrei-BGA-Profil (SnAgCu)

```json
{
  "name": "BGA_Generic_SnAgCu_225C",
  "hysteresis_c": 2.0,
  "corridor_c": 5.0,
  "pickup_start_s": 275,
  "pickup_end_s": 290,
  "segments": [
    {
      "name": "Preheat (Rampe)",
      "duration_s": 120,
      "target_temp_c": 130.0,
      "lh_max_level": 3,
      "uh_max_level": 2,
      "fan_on": false
    },
    {
      "name": "Soak (Aktivierung)",
      "duration_s": 80,
      "target_temp_c": 175.0,
      "lh_max_level": 3,
      "uh_max_level": 2,
      "fan_on": false
    },
    {
      "name": "Reflow (Peak)",
      "duration_s": 75,
      "target_temp_c": 225.0,
      "lh_max_level": 3,
      "uh_max_level": 3,
      "fan_on": false
    },
    {
      "name": "Peak Halten",
      "duration_s": 15,
      "target_temp_c": 225.0,
      "lh_max_level": 3,
      "uh_max_level": 2,
      "fan_on": false
    },
    {
      "name": "Abkühlen (Park Mode)",
      "duration_s": 90,
      "target_temp_c": 60.0,
      "lh_max_level": 1,
      "uh_max_level": 1,
      "fan_on": true
    }
  ]
}
```
