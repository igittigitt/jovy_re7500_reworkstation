"""Localization (DE/EN) and persistent user settings in %APPDATA%."""

from __future__ import annotations

import json
from pathlib import Path

from jovy_controller import get_appdata_dir

SETTINGS_FILE = "settings.json"

TRANSLATIONS: dict[str, dict[str, str]] = {
    "de": {
        "app_title": "Jovy RE-7500 Control & Profiler",
        "menu_file": "Datei",
        "menu_load_profile": "Profil laden...",
        "menu_save_profile": "Profil speichern...",
        "menu_open_profiles_dir": "Profilordner öffnen",
        "menu_connection": "Verbindung (COM-Port)...",
        "menu_exit": "Beenden",
        "menu_settings": "Einstellungen",
        "menu_language": "Sprache",
        "menu_help": "Hilfe",
        "menu_about": "Über...",
        "about_title": "Über Jovy RE-7500 Control & Profiler",
        "about_desc": "Open-Source-Steuerungssoftware für die Jovy Systems RE-7500 IR-Reworkstation.",
        "about_repo": "GitHub-Repository:",
        "about_close": "Schließen",
        "lang_de": "Deutsch",
        "lang_en": "English",
        "conn_dialog_title": "Verbindung (COM-Port)",
        "conn_port": "COM-Port:",
        "conn_auto": "Auto-Finden",
        "conn_connect": "Verbinden",
        "conn_disconnect": "Trennen",
        "conn_close": "Schließen",
        "conn_status_connected": "●  Verbunden ({port})",
        "conn_status_reconnecting": "◐  Verbindung prüfen...",
        "conn_status_disconnected": "○  Nicht verbunden",
        "live_status": "Live-Status",
        "lh_prefix": "LOWER:",
        "uh_prefix": "UPPER:",
        "mode_prefix": "Modus:",
        "fan_prefix": "Lüfter:",
        "fan_on": "AN",
        "fan_off": "AUS",
        "phase_prefix": "Phase:",
        "phase_ready": "Bereit",
        "estop": "NOT-AUS\n(HEIZER AUS)",
        "tab_simple": "Einfaches Programm",
        "tab_curve": "Kurven-Editor",
        "tab_manual": "Manuell & Sicherheit",
        "plot_title": "Temperaturverlauf (Soll vs. Ist)",
        "btn_clear_graph": "Graph leeren",
        "btn_export_csv": "CSV exportieren...",
        "btn_save_png": "PNG speichern...",
        "btn_copy_chart": "Kopieren",
        "legend": "Legende:  — Ist (T/C)   - - Soll   ░ Korridor",
        "log_title": "Protokoll / Meldungen",
        "simple_heaters": "Aktive Heizer",
        "simple_lh_only": "Nur Unterhitze (LOWER)",
        "simple_uh_only": "Nur Oberhitze (UPPER)",
        "simple_both": "Beides (Unterhitze + Oberhitze)",
        "simple_params": "Parameter",
        "simple_target": "Zieltemperatur X (°C):",
        "simple_lh_max": "Max. Unterhitze-Stufe:",
        "simple_uh_max": "Max. Oberhitze-Stufe:",
        "simple_hold": "Haltezeit (Sek., 0 = unbegrenzt):",
        "simple_hyst": "Regel-Hysterese (°C):",
        "simple_cool": "Nach Haltezeit auf 60°C abkühlen (Lüfter im Park Mode)",
        "btn_start_simple": "▶  START",
        "btn_stop": "■  STOP",
        "simple_hint": (
            "Hinweis: Da die RE-7500 nur feste Heizstufen kennt, schaltet die Software "
            "bei Erreichen der Zieltemperatur X automatisch zwischen AUS und der gewählten "
            "Maximal-Stufe um (Zweipunkt-Regelung)."
        ),
        "curve_profile_lbl": "Profil:",
        "unsaved_title": "Ungespeicherte Änderungen",
        "unsaved_msg": "Das aktuelle Profil '{name}' wurde geändert.\nMöchtest du die Änderungen vor dem Wechsel speichern?",
        "btn_load": "Laden",
        "curve_name_lbl": "Profilname:",
        "btn_save_appdata": "Speichern",
        "btn_new": "Neu",
        "btn_open": "Öffnen...",
        "btn_save": "Speichern...",
        "btn_folder": "Ordner",
        "curve_hyst_lbl": "Hysterese (°C):",
        "curve_corr_lbl": "Korridor (±°C):",
        "curve_preheat_lbl": "Start (°C):",
        "col_seg": "Phase",
        "col_dur": "Dauer(s)",
        "col_temp": "Ziel(°C)",
        "col_lh": "LOWER",
        "col_uh": "UPPER",
        "col_fan": "Lüfter",
        "col_pickup": "Pickup",
        "seg_edit_title": "Phase bearbeiten",
        "seg_name": "Name:",
        "seg_dur": "Dauer (s):",
        "seg_temp": "Ziel (°C):",
        "seg_fan": "Kühllüfter AN (Heizer AUS)",
        "seg_pickup": "Pickup (Abhebe-Phase)",
        "seg_lh": "LOWER Max:",
        "seg_uh": "UPPER Max:",
        "btn_seg_add": "+ Neu",
        "btn_seg_apply": "Übernehmen",
        "btn_seg_del": "Löschen",
        "btn_start_curve": "▶  START",
        "man_lh": "Unterhitze (Lower Heater) direkt schalten",
        "man_uh": "Oberhitze (Upper Heater) direkt schalten (nur NORMAL MODE)",
        "man_misc": "Lüfter & Hardware-Funktionen",
        "btn_man_fan": "Kühllüfter Umschalten (Park Mode)",
        "btn_man_buzzer": "Buzzer Piep",
        "btn_man_cancel": "Hardware Cancel (AA F6 01 F5)",
        "man_safety": "Sicherheit",
        "man_safety_max": "Max. Sicherheits-Temperatur (°C):",
        "in_corridor": "Im Korridor",
        "out_corridor": "AUSSERHALB!",
        "corridor_wait_title": "Warte auf Temperaturanstieg zurück in den Korridor...",
        "corridor_wait_info": "Ist: {cur}  |  Ziel-Korridor: ≥ {min_tgt:.0f}° C (Soll: {tgt:.0f}° C)",
        "corridor_wait_info_notgt": "Ist: {cur}",
        "corridor_helper_chk": "Korridor-Helper (Kurve pausiert bei Untertemperatur bis Pickup)",
        "soll_ist_none": "Soll/Ist: ---",
        "tc_guide_title": "Thermoelement (T/C) richtig anlegen",
        "tc_guide_text": (
            "Bitte das Thermoelement (T/C) vor dem Start wie abgebildet positionieren:\n"
            "• Gebogenes Ende flach auf die Leiterplatte (PCB) legen (min. 3 mm Kontakt)\n"
            "• 1–2 mm Abstand direkt neben dem Bauteil (BGA/IC)"
        ),
        "pickup_chk": "Abhebe-Korridor (s):",
        "pickup_to": "bis",
        "pickup_max_lbl": "Max. Halten (s):",
        "pickup_band_lbl": "Chip abheben",
        "pickup_dlg_title": "Chip prüfen (Schwimm-Test)",
        "pickup_dlg_text": (
            "Abhebe-Korridor erreicht ({temp:.0f} °C) – Temperatur wird gehalten.\n"
            "Bitte mit einer Pinzette leicht prüfen, ob der Chip frei „schwimmt“.\n"
            "Erst auf OK klicken, wenn der Chip abgenommen werden kann (startet Abkühlphase)."
        ),
        "pickup_dlg_timer": "Restzeit bis automatischer Abkühlung: {sec} s",
        "pickup_btn_restart": "Restart (Timer neu starten)",
        "pickup_btn_ok": "OK (Chip abheben & Abkühlen)",
        "plaus_warn_title": "Warnung: Thermoelement prüfen",
        "plaus_warn_text": (
            "Die Temperatur am Thermoelement steigt trotz eingeschalteter Heizung kaum an\n"
            "(nach {sec} s Heizen nur +{rise:.1f} °C, aktuell {temp:.0f} °C).\n\n"
            "Bitte prüfen, ob das Thermoelement korrekt auf dem PCB anliegt!\n"
            "Ohne Reaktion wird das Programm nach kurzer Zeit automatisch abgebrochen."
        ),
        "plaus_abort_title": "Programmabbruch: Thermoelement nicht angelegt?",
        "plaus_abort_text": (
            "Das Programm wurde aus Sicherheitsgründen abgebrochen,\n"
            "da die Temperatur nach {sec} s Heizen nur um +{rise:.1f} °C gestiegen ist (aktuell {temp:.0f} °C).\n\n"
            "Bitte Thermoelement-Sitz prüfen und anschließend neu starten."
        ),
        "plaus_btn_ignore": "Warnung ignorieren",
        "plaus_btn_stop": "Programm abbrechen",
        "plaus_btn_ok": "OK",
    },
    "en": {
        "app_title": "Jovy RE-7500 Control & Profiler",
        "menu_file": "File",
        "menu_load_profile": "Load Profile...",
        "menu_save_profile": "Save Profile...",
        "menu_open_profiles_dir": "Open Profiles Folder",
        "menu_connection": "Connection (COM Port)...",
        "menu_exit": "Exit",
        "menu_settings": "Settings",
        "menu_language": "Language",
        "menu_help": "Help",
        "menu_about": "About...",
        "about_title": "About Jovy RE-7500 Control & Profiler",
        "about_desc": "Open-source control software for the Jovy Systems RE-7500 IR rework station.",
        "about_repo": "GitHub Repository:",
        "about_close": "Close",
        "lang_de": "Deutsch",
        "lang_en": "English",
        "conn_dialog_title": "Connection (COM Port)",
        "conn_port": "COM Port:",
        "conn_auto": "Auto-Detect",
        "conn_connect": "Connect",
        "conn_disconnect": "Disconnect",
        "conn_close": "Close",
        "conn_status_connected": "●  Connected ({port})",
        "conn_status_reconnecting": "◐  Reconnecting...",
        "conn_status_disconnected": "○  Disconnected",
        "live_status": "Live Status",
        "lh_prefix": "LOWER:",
        "uh_prefix": "UPPER:",
        "mode_prefix": "Mode:",
        "fan_prefix": "Fan:",
        "fan_on": "ON",
        "fan_off": "OFF",
        "phase_prefix": "Phase:",
        "phase_ready": "Ready",
        "estop": "E-STOP\n(HEATERS OFF)",
        "tab_simple": "Simple Program",
        "tab_curve": "Curve Editor",
        "tab_manual": "Manual & Safety",
        "plot_title": "Temperature Profile (Target vs. Actual)",
        "btn_clear_graph": "Clear Graph",
        "btn_export_csv": "Export CSV...",
        "btn_save_png": "Save PNG...",
        "btn_copy_chart": "Copy",
        "legend": "Legend:  — Actual (T/C)   - - Target   ░ Corridor",
        "log_title": "Log / Messages",
        "simple_heaters": "Active Heaters",
        "simple_lh_only": "Lower Heater Only (LOWER)",
        "simple_uh_only": "Upper Heater Only (UPPER)",
        "simple_both": "Both (Lower + Upper Heater)",
        "simple_params": "Parameters",
        "simple_target": "Target Temp X (°C):",
        "simple_lh_max": "Max Lower Heater Level:",
        "simple_uh_max": "Max Upper Heater Level:",
        "simple_hold": "Hold Time (sec, 0 = unlimited):",
        "simple_hyst": "Control Hysteresis (°C):",
        "simple_cool": "Cool down to 60°C after hold (Fan in Park Mode)",
        "btn_start_simple": "▶  START",
        "btn_stop": "■  STOP",
        "simple_hint": (
            "Note: Because the RE-7500 only supports fixed heater levels, the software "
            "automatically toggles between OFF and the selected max level at target X "
            "(two-point control)."
        ),
        "curve_profile_lbl": "Profile:",
        "unsaved_title": "Unsaved Changes",
        "unsaved_msg": "The current profile '{name}' has unsaved changes.\nDo you want to save them before switching?",
        "btn_load": "Load",
        "curve_name_lbl": "Profile Name:",
        "btn_save_appdata": "Save",
        "btn_new": "New",
        "btn_open": "Open...",
        "btn_save": "Save...",
        "btn_folder": "Folder",
        "curve_hyst_lbl": "Hysteresis (°C):",
        "curve_corr_lbl": "Corridor (±°C):",
        "curve_preheat_lbl": "Start (°C):",
        "col_seg": "Phase",
        "col_dur": "Dur(s)",
        "col_temp": "Target(°C)",
        "col_lh": "LOWER",
        "col_uh": "UPPER",
        "col_fan": "Fan",
        "col_pickup": "Pickup",
        "seg_edit_title": "Edit Phase",
        "seg_name": "Name:",
        "seg_dur": "Duration (s):",
        "seg_temp": "Target (°C):",
        "seg_fan": "Cooling Fan ON (Heaters OFF)",
        "seg_pickup": "Pickup (Lift Phase)",
        "seg_lh": "LOWER Max:",
        "seg_uh": "UPPER Max:",
        "btn_seg_add": "+ New",
        "btn_seg_apply": "Apply",
        "btn_seg_del": "Delete",
        "btn_start_curve": "▶  START",
        "man_lh": "Control Lower Heater Directly",
        "man_uh": "Control Upper Heater Directly (NORMAL MODE only)",
        "man_misc": "Fan & Hardware Functions",
        "btn_man_fan": "Toggle Cooling Fan (Park Mode)",
        "btn_man_buzzer": "Buzzer Beep",
        "btn_man_cancel": "Hardware Cancel (AA F6 01 F5)",
        "man_safety": "Safety",
        "man_safety_max": "Max Safety Temperature (°C):",
        "in_corridor": "In Corridor",
        "out_corridor": "OUT OF CORRIDOR!",
        "corridor_wait_title": "Waiting for temperature to get back into corridor...",
        "corridor_wait_info": "Current: {cur}  |  Target corridor: ≥ {min_tgt:.0f}° C (Set: {tgt:.0f}° C)",
        "corridor_wait_info_notgt": "Current: {cur}",
        "corridor_helper_chk": "Corridor Helper (pause curve on under-temp until pickup)",
        "soll_ist_none": "Target/Actual: ---",
        "tc_guide_title": "Correct Thermocouple (T/C) Positioning",
        "tc_guide_text": (
            "Please position the thermocouple (T/C) as shown before starting:\n"
            "• Lay the bent tip flat on the PCB (min. 3 mm contact)\n"
            "• Place 1–2 mm next to the component (BGA/IC)"
        ),
        "pickup_chk": "Pickup Corridor (s):",
        "pickup_to": "to",
        "pickup_max_lbl": "Max hold (s):",
        "pickup_band_lbl": "Lift chip",
        "pickup_dlg_title": "Check Chip (Float Test)",
        "pickup_dlg_text": (
            "Pickup corridor reached ({temp:.0f} °C) – holding temperature.\n"
            "Gently nudge the chip with tweezers to verify it floats freely.\n"
            "Click OK only when ready to lift the chip (starts cooling phase)."
        ),
        "pickup_dlg_timer": "Time left before auto-cooling: {sec} s",
        "pickup_btn_restart": "Restart (Reset Timer)",
        "pickup_btn_ok": "OK (Lift Chip & Cool)",
        "plaus_warn_title": "Warning: Check Thermocouple",
        "plaus_warn_text": (
            "Thermocouple temperature is barely rising despite active heating\n"
            "(only +{rise:.1f} °C after {sec} s, current {temp:.0f} °C).\n\n"
            "Please check that the thermocouple is properly touching the PCB!\n"
            "Without action, the program will automatically abort shortly."
        ),
        "plaus_abort_title": "Program Aborted: Thermocouple Not Attached?",
        "plaus_abort_text": (
            "The program was aborted for safety because the temperature only rose by "
            "+{rise:.1f} °C after {sec} s of heating (current {temp:.0f} °C).\n\n"
            "Please check thermocouple placement and restart."
        ),
        "plaus_btn_ignore": "Ignore Warning",
        "plaus_btn_stop": "Abort Program",
        "plaus_btn_ok": "OK",
    },
}


def get_settings_path() -> Path:
    return get_appdata_dir() / SETTINGS_FILE


def load_settings() -> dict:
    p = get_settings_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"language": "de"}


def save_settings(settings: dict) -> None:
    p = get_settings_path()
    p.write_text(json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8")
