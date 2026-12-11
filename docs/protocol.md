# Jovy Systems RE-7500 – USB / Serielles Protokoll

Dieses Dokument beschreibt das Kommunikationsprotokoll der **Jovy Systems RE-7500** Reworkstation, extrahiert aus der Original-Software *Jovy RE-7500 Control Room v3.06* (`RE7500CONTROLROOM`, `ClassSpecial`, `HomeForm`, `ProfileEditorForm`).

---

## 1. Schnittstelle & Verbindungsparameter

- **Hardware-Bridge:** FTDI FT232R USB-to-UART (`VID_0403`, `PID_6001`)
- **Baudrate:** `115200`
- **Datenbits / Parität / Stoppbits:** `8N1` (`8` Datenbits, `None`, `1` Stoppbit)
- **Flow Control:** In der Original-EXE via `ftd2xx.dll` als `FT_FLOW_RTS_CTS` (`0x0100`) konfiguriert; über den virtuellen COM-Port (z. B. `COM24`) funktioniert die Kommunikation auch ohne Hardware-Handshake (`Handshake = None`).
- **Bekannter Bug der Original-EXE:** `ClassSpecial.USBOpenDevice` ruft blind `FTDI.OpenByIndex(0)` auf. Sobald mehr als ein FTDI-Adapter am PC angeschlossen ist (z. B. `COM3` und `COM24`), öffnet die Original-Software unter Umständen das falsche Gerät.

---

## 2. Paketaufbau (Host → Jovy RE-7500)

Alle Befehle folgen einem einheitlichen Frame-Aufbau:

```text
[0xAA] [Checksum] [Length] [Payload...]
```

- `0xAA`: Startbyte
- `Checksum`: `(Length + sum(Payload)) & 0xFF` (Modulo 256)
- `Length`: Anzahl der Payload-Bytes (für Standardbefehle `0x01`)
- `Payload`: Befehls-Byte(s)

---

## 3. Status & Thermoelement abfragen (`USBReadingTC`)

- **Anfrage (4 Bytes):** `AA 02 01 01`
- **Antwort (10 Bytes):**

| Byte-Index | Bedeutung | Werte / Formel |
|---|---|---|
| `0` | Header | `0x55` |
| `1` | Status/Checksum | z. B. `0x20` |
| `2` | Nutzdatenlänge | `0x07` |
| `3` | Echo / Paket-ID | `0x01` |
| `4` | `Temp_Low` | `Temp (°C) = byte[4] + byte[5] * 256` |
| `5` | `Temp_High` | `Temp > 64000 (0xFA00)` → `TC N.C` (kein Sensor) |
| `6` | **Lower Heater (L.H.)** | `1` = OFF, `2` = PREHEAT, `3` = REFLOW, `4` = FAST REFLOW |
| `7` | **Upper Heater (U.H.)** | `1` = OFF, `2` = REFLOW, `3` = FAST REFLOW |
| `8` | **Machine Mode** | `1` = Normal Mode (U.H. über Board), `2` = Park Mode (weggeschwenkt) |
| `9` | **Cooling Fan** | `0` = OFF, `1` = ON |

*(Hinweis: Die Original-Software kappt angezeigte Temperaturen > 300 °C auf `300`.)*

---

## 4. Steuerbefehle (`ClassSpecial.GetKey`)

Die Station besitzt **keine** direkten Befehle zum Setzen einer Zieltemperatur oder einer direkten Leistungsstufe. Stattdessen emuliert das Protokoll die Tasten der Frontblende:

- **Anfrage (4 Bytes):** `AA  ((0xF1 + k) & 0xFF)  01  (0xF0 + k)`
- **Antwort:** 4 Bytes Bestätigung

| `k` | Befehl (Byte 3) | Kompletter Frame (Hex) | Funktion (`ClassSpecial`-Methode) |
|---|---|---|---|
| `1` | `0xF1` | `AA F2 01 F1` | `USBUHUp` – Oberhitze Stufe hoch (`OFF → REFLOW → FAST REFLOW`) |
| `2` | `0xF2` | `AA F3 01 F2` | `USBUHDown` – Oberhitze Stufe runter |
| `3` | `0xF3` | `AA F4 01 F3` | `USBLHUp` – Unterhitze Stufe hoch (`OFF → PREHEAT → REFLOW → FAST REFLOW`) |
| `4` | `0xF4` | `AA F5 01 F4` | `USBLHDown` – Unterhitze Stufe runter |
| `5` | `0xF5` | `AA F6 01 F5` | `USBCancelProcess` – Prozess abbrechen (`Fan/Cancel`) |
| `6` | `0xF6` | `AA F7 01 F6` | `USBChangeCoolFanStatus` – Kühllüfter umschalten |
| `7` | `0xF7` | `AA F8 01 F7` | `USBBuzzer` – Signalton auslösen |
| `8` | `0xF8` | `AA F9 01 F8` | `USBRunInternalFan` – Internen Lüfter einschalten |
| `9` | `0xF9` | `AA FA 01 F9` | `USBStopInternalFan` – Internen Lüfter ausschalten |

### Auswirkung für eigene Programme / Temperaturregelung
- Da die Hardware nur diskrete Stufen (`OFF`, `PREHEAT`, `REFLOW`, `FAST REFLOW`) kennt und **keine** eigene PID-Regelung besitzt, muss eine PC-gestützte Temperaturregelung:
  1. Über `AA 02 01 01` zyklisch Ist-Temperatur, aktuelle Heizerstufen (`byte[6]`, `byte[7]`) und `MachineMode` (`byte[8]`) lesen.
  2. Über `USBLHUp`/`USBLHDown` bzw. `USBUHUp`/`USBUHDown` die gewünschte Heizstufe (oder Zweipunkt-/PWM-ähnliche Taktung zwischen `OFF` und `PREHEAT`/`REFLOW`) nachführen und per Rückmeldung verifizieren.
- **Wichtig:** Im **Park Mode** (`byte[8] == 2`) lässt die Hardware die Oberhitze im manuellen Betrieb gesperrt; für Oberhitze muss der Arm über dem Board stehen (**Normal Mode**, `byte[8] == 1`).

---

## 5. EEPROM, Flash & interne Profile

- **EEPROM lesen (`USBSGetEEPROM`):**
  - Anfrage: `AA A1 01 A0`
  - Antwort: `17` oder `19` Bytes (je nach Firmware-Version; im Live-Test an `COM24` Header `55 22 0E A0 ...`). Enthält u. a. Geräteeinstellungen (Alarm-Setpoint, Sleep-Timer, Temperatureinheit).
- **EEPROM schreiben (`mmTimerUpdateEEPROM_Tick`):**
  - Sendet `17` bzw. `19` Bytes mit Kommando-Byte `0x50` byteweise (`USBWriteByte`) im 500-ms-Raster und erwartet 4 Bytes Antwort.
- **Flash / Geräte-ID lesen (`USBReadFlash`):**
  - Anfrage: `AA C9 01 C8` → erwartet `9` Bytes (auf `COM24` ohne Antwort, vermutlich firmwareabhängig).
- **Interne Profile (Profile 1–3) auf der Maschine:**
  - Lesen (`USBImportProfile`): `AA (1 + idx) 01 idx` → erwartet `85` Bytes.
  - Schreiben (`mmTimerExport_Tick`): sendet `85` Bytes byteweise und erwartet 4 Bytes Antwort.
  - **Hinweis:** Auch bei „Run Profile“ in der Original-Software wird das Profil **nicht** autonom von der Maschine gefahren, sondern der PC pollt `USBReadingTC` und schaltet bei Erreichen von `X1`/`X2`/`X3` die Heizerstufen per `USBLHUp/Down` und `USBUHUp/Down` um.
