"""Tkinter GUI for Jovy Systems RE-7500 Control & Profiling."""

from __future__ import annotations

import csv
import datetime as dt
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from jovy_controller import (
    CurveProfile,
    CurveSegment,
    ProgramController,
    SimpleProgramConfig,
    TelemetrySample,
    _safe_filename,
    ensure_default_profiles,
    get_builtin_presets,
    get_logs_dir,
    get_profiles_dir,
    list_saved_profiles,
)
from jovy_protocol import (
    LH_FAST_REFLOW,
    LH_NAMES,
    LH_OFF,
    LH_PREHEAT,
    LH_REFLOW,
    MODE_NORMAL,
    MODE_PARK,
    UH_FAST_REFLOW,
    UH_NAMES,
    UH_OFF,
    UH_REFLOW,
    JovyStation,
    JovyStatus,
    auto_detect_jovy_port,
    list_serial_ports,
)

LH_LABEL_TO_ID = {v: k for k, v in LH_NAMES.items()}
UH_LABEL_TO_ID = {v: k for k, v in UH_NAMES.items()}


class JovyApp(tk.Tk):
    """Main application window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Jovy RE-7500 Control & Profiler")
        self.geometry("1220x780")
        self.minsize(1020, 680)

        self._ui_queue: queue.Queue[tuple] = queue.Queue()
        self.station = JovyStation(log_cb=self.log_threadsafe)
        self.controller = ProgramController(self.station, log_cb=self.log_threadsafe)

        self._poll_thread: Optional[threading.Thread] = None
        self._poll_stop = threading.Event()
        self._samples: list[TelemetrySample] = []
        self._plot_start_ts: Optional[float] = None
        self._last_status: Optional[JovyStatus] = None

        self._presets = get_builtin_presets()
        self._saved_profiles: list[tuple[str, object]] = []
        ensure_default_profiles()
        self._active_curve: CurveProfile = self._presets["Pre-Profile 60°C (Nur Unterhitze)"]

        self._build_ui()
        self._refresh_ports()
        self._refresh_saved_profiles(load_first=True)
        self._refresh_curve_table()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Start UI queue pump and auto-detect in background on startup
        self.after(100, self._process_ui_queue)
        self.after(250, self._on_auto_detect)

    # ------------------------------------------------------------------
    # Thread-safe logging & UI dispatch
    # ------------------------------------------------------------------
    def log_threadsafe(self, msg: str) -> None:
        self._ui_queue.put(("log", msg))

    def _append_log(self, msg: str) -> None:
        ts = dt.datetime.now().strftime("%H:%M:%S")
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", f"[{ts}] {msg}\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _process_ui_queue(self) -> None:
        try:
            while True:
                item = self._ui_queue.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1])
                elif kind == "status":
                    self._handle_status_update(item[1])
                elif kind == "alert":
                    messagebox.showwarning("Sicherheitshinweis", item[1])
                elif kind == "conn_err":
                    self._append_log(f"Verbindungsfehler: {item[1]}")
                    self._set_disconnected_ui()
                elif kind == "auto_found":
                    port = item[1]
                    if port:
                        self._append_log(f"Jovy RE-7500 automatisch an {port} gefunden.")
                        self._select_port_in_combo(port)
                        self._connect_port(port)
                    else:
                        self._append_log("Keine Jovy RE-7500 automatisch gefunden. Bitte Port manuell wählen.")
        except queue.Empty:
            pass
        self.after(100, self._process_ui_queue)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        # Top connection & live status bar
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")

        conn_frame = ttk.LabelFrame(top, text="Verbindung", padding=6)
        conn_frame.pack(side="left", fill="y", padx=(0, 8))

        ttk.Label(conn_frame, text="COM-Port:").grid(row=0, column=0, padx=4)
        self.cmb_port = ttk.Combobox(conn_frame, width=26, state="readonly")
        self.cmb_port.grid(row=0, column=1, padx=4)

        ttk.Button(conn_frame, text="↻", width=3, command=self._refresh_ports).grid(row=0, column=2, padx=2)
        ttk.Button(conn_frame, text="Auto-Finden", command=self._on_auto_detect).grid(row=0, column=3, padx=4)
        self.btn_connect = ttk.Button(conn_frame, text="Verbinden", command=self._on_toggle_connect)
        self.btn_connect.grid(row=0, column=4, padx=4)

        # Telemetry badges
        stat_frame = ttk.LabelFrame(top, text="Live-Status", padding=6)
        stat_frame.pack(side="left", fill="both", expand=True, padx=(0, 8))

        self.lbl_temp = ttk.Label(stat_frame, text="--- °C", font=("Segoe UI", 22, "bold"), foreground="#b22222")
        self.lbl_temp.pack(side="left", padx=(6, 18))

        info_grid = ttk.Frame(stat_frame)
        info_grid.pack(side="left", fill="both", expand=True)

        self.lbl_lh = ttk.Label(info_grid, text="L.H.: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_lh.grid(row=0, column=0, sticky="w", padx=4)
        self.lbl_uh = ttk.Label(info_grid, text="U.H.: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_uh.grid(row=0, column=1, sticky="w", padx=4)
        self.lbl_mode = ttk.Label(info_grid, text="Modus: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_mode.grid(row=1, column=0, sticky="w", padx=4)
        self.lbl_fan = ttk.Label(info_grid, text="Lüfter: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_fan.grid(row=1, column=1, sticky="w", padx=4)

        self.lbl_phase = ttk.Label(stat_frame, text="Phase: Bereit", font=("Segoe UI", 10), foreground="#1f4e79")
        self.lbl_phase.pack(side="right", padx=8)

        # Emergency Stop button
        self.btn_estop = tk.Button(
            top,
            text="NOT-AUS\n(HEIZER AUS)",
            bg="#cc0000",
            fg="white",
            activebackground="#990000",
            activeforeground="white",
            font=("Segoe UI", 11, "bold"),
            width=14,
            command=self._on_emergency_stop,
        )
        self.btn_estop.pack(side="right", fill="y")

        # Main split pane
        main_pane = ttk.PanedWindow(self, orient="horizontal")
        main_pane.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        left_frame = ttk.Frame(main_pane, width=480)
        right_frame = ttk.Frame(main_pane)
        main_pane.add(left_frame, weight=1)
        main_pane.add(right_frame, weight=2)

        # Left Notebook Tabs
        self.notebook = ttk.Notebook(left_frame)
        self.notebook.pack(fill="both", expand=True)

        self._build_simple_tab()
        self._build_curve_tab()
        self._build_manual_tab()

        # Right side: Live Plot + Log
        plot_frame = ttk.LabelFrame(right_frame, text="Temperaturverlauf (Soll vs. Ist)", padding=6)
        plot_frame.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(plot_frame, bg="#ffffff", highlightthickness=1, highlightbackground="#cccccc")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._redraw_chart())

        plot_btns = ttk.Frame(plot_frame)
        plot_btns.pack(fill="x", pady=(6, 0))
        ttk.Button(plot_btns, text="Graph leeren", command=self._on_clear_graph).pack(side="left", padx=4)
        ttk.Button(plot_btns, text="CSV exportieren...", command=self._on_export_csv).pack(side="left", padx=4)
        self.lbl_delta = ttk.Label(plot_btns, text="Soll/Ist: ---", font=("Segoe UI", 9, "bold"), foreground="#444444")
        self.lbl_delta.pack(side="left", padx=12)
        ttk.Label(plot_btns, text="Legende:  — Ist (T/C)   - - Soll   ░ Korridor", foreground="#444444").pack(side="right", padx=6)

        log_frame = ttk.LabelFrame(right_frame, text="Protokoll / Meldungen", padding=4)
        log_frame.pack(fill="x", pady=(6, 0))
        self.txt_log = tk.Text(log_frame, height=8, state="disabled", font=("Consolas", 9), wrap="word")
        scroll_log = ttk.Scrollbar(log_frame, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll_log.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        scroll_log.pack(side="right", fill="y")

    def _build_simple_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Einfaches Programm")

        self.var_simple_heater = tk.StringVar(value="LH_ONLY")
        hf = ttk.LabelFrame(tab, text="Aktive Heizer", padding=8)
        hf.pack(fill="x", pady=(0, 8))
        ttk.Radiobutton(hf, text="Nur Unterhitze (L.H.)", variable=self.var_simple_heater, value="LH_ONLY").pack(anchor="w")
        ttk.Radiobutton(hf, text="Nur Oberhitze (U.H.)", variable=self.var_simple_heater, value="UH_ONLY").pack(anchor="w")
        ttk.Radiobutton(hf, text="Beides (Unterhitze + Oberhitze)", variable=self.var_simple_heater, value="BOTH").pack(anchor="w")

        pf = ttk.LabelFrame(tab, text="Parameter", padding=8)
        pf.pack(fill="x", pady=(0, 8))

        ttk.Label(pf, text="Zieltemperatur X (°C):").grid(row=0, column=0, sticky="w", pady=3)
        self.var_simple_target = tk.DoubleVar(value=120.0)
        ttk.Spinbox(pf, from_=30, to=280, increment=5, textvariable=self.var_simple_target, width=10).grid(row=0, column=1, sticky="w", padx=6)

        ttk.Label(pf, text="Max. Unterhitze-Stufe:").grid(row=1, column=0, sticky="w", pady=3)
        self.var_simple_lh = tk.StringVar(value="REFLOW")
        ttk.Combobox(pf, textvariable=self.var_simple_lh, values=["PREHEAT", "REFLOW", "FAST REFLOW"], state="readonly", width=14).grid(row=1, column=1, sticky="w", padx=6)

        ttk.Label(pf, text="Max. Oberhitze-Stufe:").grid(row=2, column=0, sticky="w", pady=3)
        self.var_simple_uh = tk.StringVar(value="REFLOW")
        ttk.Combobox(pf, textvariable=self.var_simple_uh, values=["REFLOW", "FAST REFLOW"], state="readonly", width=14).grid(row=2, column=1, sticky="w", padx=6)

        ttk.Label(pf, text="Haltezeit (Sek., 0 = unbegrenzt):").grid(row=3, column=0, sticky="w", pady=3)
        self.var_simple_hold = tk.IntVar(value=120)
        ttk.Spinbox(pf, from_=0, to=3600, increment=10, textvariable=self.var_simple_hold, width=10).grid(row=3, column=1, sticky="w", padx=6)

        ttk.Label(pf, text="Regel-Hysterese (°C):").grid(row=4, column=0, sticky="w", pady=3)
        self.var_simple_hyst = tk.DoubleVar(value=2.0)
        ttk.Spinbox(pf, from_=0.5, to=15.0, increment=0.5, textvariable=self.var_simple_hyst, width=10).grid(row=4, column=1, sticky="w", padx=6)

        self.var_simple_cool = tk.BooleanVar(value=False)
        ttk.Checkbutton(pf, text="Nach Haltezeit auf 60°C abkühlen (Lüfter im Park Mode)", variable=self.var_simple_cool).grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 2))

        bf = ttk.Frame(tab)
        bf.pack(fill="x", pady=6)
        ttk.Button(bf, text="▶ Einfaches Programm starten", command=self._on_start_simple).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(bf, text="■ Stoppen", command=self._on_stop_program).pack(side="left", expand=True, fill="x", padx=(4, 0))

        hint = (
            "Hinweis: Da die RE-7500 nur feste Heizstufen kennt, schaltet die Software "
            "bei Erreichen der Zieltemperatur X automatisch zwischen AUS und der gewählten "
            "Maximal-Stufe um (Zweipunkt-Regelung)."
        )
        ttk.Label(tab, text=hint, wraplength=420, foreground="#555555").pack(anchor="w", pady=(8, 0))

    def _build_curve_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Kurven-Editor")

        # AppData Profiles + Load/Save JSON
        top_row = ttk.Frame(tab)
        top_row.pack(fill="x", pady=(0, 4))
        ttk.Label(top_row, text="Profil (%APPDATA%):").pack(side="left")
        self.var_preset = tk.StringVar()
        self.cmb_profiles = ttk.Combobox(top_row, textvariable=self.var_preset, state="readonly", width=26)
        self.cmb_profiles.pack(side="left", padx=4)
        ttk.Button(top_row, text="Laden", command=self._on_load_preset).pack(side="left", padx=2)
        ttk.Button(top_row, text="↻", width=3, command=self._refresh_saved_profiles).pack(side="left", padx=2)

        name_row = ttk.Frame(tab)
        name_row.pack(fill="x", pady=(0, 4))
        ttk.Label(name_row, text="Profilname:").pack(side="left")
        self.var_curve_name = tk.StringVar(value=self._active_curve.name)
        ttk.Entry(name_row, textvariable=self.var_curve_name, width=26).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(name_row, text="In AppData speichern", command=self._on_save_appdata_profile).pack(side="right", padx=2)

        file_row = ttk.Frame(tab)
        file_row.pack(fill="x", pady=(0, 6))
        ttk.Button(file_row, text="Neu", width=5, command=self._on_new_curve).pack(side="left", padx=(0, 2))
        ttk.Button(file_row, text="Öffnen...", command=self._on_open_curve_json).pack(side="left", padx=2)
        ttk.Button(file_row, text="Speichern...", command=self._on_save_curve_json).pack(side="left", padx=2)
        ttk.Button(file_row, text="Ordner", command=self._on_open_profiles_dir).pack(side="left", padx=2)

        param_row = ttk.Frame(tab)
        param_row.pack(fill="x", pady=(0, 6))
        ttk.Label(param_row, text="Hysterese (°C):").pack(side="left")
        self.var_curve_hyst = tk.DoubleVar(value=2.0)
        ttk.Spinbox(param_row, from_=0.5, to=15.0, increment=0.5, textvariable=self.var_curve_hyst, width=5).pack(side="left", padx=(4, 12))
        ttk.Label(param_row, text="Toleranz-Korridor (±°C):").pack(side="left")
        self.var_curve_corridor = tk.DoubleVar(value=5.0)
        sb_corr = ttk.Spinbox(param_row, from_=1.0, to=30.0, increment=1.0, textvariable=self.var_curve_corridor, width=5, command=self._on_corridor_changed)
        sb_corr.pack(side="left", padx=4)
        sb_corr.bind("<FocusOut>", lambda _e: self._on_corridor_changed())

        # Segment table
        cols = ("name", "dur", "temp", "lh", "uh", "fan")
        self.tree_curve = ttk.Treeview(tab, columns=cols, show="headings", height=7)
        self.tree_curve.heading("name", text="Segment")
        self.tree_curve.heading("dur", text="Dauer(s)")
        self.tree_curve.heading("temp", text="Ziel(°C)")
        self.tree_curve.heading("lh", text="L.H.")
        self.tree_curve.heading("uh", text="U.H.")
        self.tree_curve.heading("fan", text="Lüfter")
        self.tree_curve.column("name", width=130)
        self.tree_curve.column("dur", width=55, anchor="center")
        self.tree_curve.column("temp", width=55, anchor="center")
        self.tree_curve.column("lh", width=75, anchor="center")
        self.tree_curve.column("uh", width=75, anchor="center")
        self.tree_curve.column("fan", width=45, anchor="center")
        self.tree_curve.pack(fill="both", expand=True, pady=(0, 6))
        self.tree_curve.bind("<<TreeviewSelect>>", self._on_select_segment)

        # Segment editor fields
        ed = ttk.LabelFrame(tab, text="Segment bearbeiten", padding=6)
        ed.pack(fill="x", pady=(0, 6))

        self.var_seg_name = tk.StringVar(value="Segment")
        self.var_seg_dur = tk.IntVar(value=60)
        self.var_seg_temp = tk.DoubleVar(value=150.0)
        self.var_seg_lh = tk.StringVar(value="REFLOW")
        self.var_seg_uh = tk.StringVar(value="OFF")
        self.var_seg_fan = tk.BooleanVar(value=False)

        ttk.Label(ed, text="Name:").grid(row=0, column=0, sticky="w")
        ttk.Entry(ed, textvariable=self.var_seg_name, width=18).grid(row=0, column=1, padx=4, pady=2, sticky="w")
        ttk.Label(ed, text="Dauer (s):").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(ed, from_=5, to=3600, increment=5, textvariable=self.var_seg_dur, width=7).grid(row=0, column=3, padx=4, pady=2, sticky="w")

        ttk.Label(ed, text="Ziel (°C):").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(ed, from_=20, to=280, increment=5, textvariable=self.var_seg_temp, width=7).grid(row=1, column=1, padx=4, pady=2, sticky="w")
        ttk.Checkbutton(ed, text="Kühllüfter AN (Heizer AUS)", variable=self.var_seg_fan).grid(row=1, column=2, columnspan=2, sticky="w")

        ttk.Label(ed, text="L.H. Max:").grid(row=2, column=0, sticky="w")
        ttk.Combobox(ed, textvariable=self.var_seg_lh, values=["OFF", "PREHEAT", "REFLOW", "FAST REFLOW"], state="readonly", width=12).grid(row=2, column=1, padx=4, pady=2, sticky="w")
        ttk.Label(ed, text="U.H. Max:").grid(row=2, column=2, sticky="w")
        ttk.Combobox(ed, textvariable=self.var_seg_uh, values=["OFF", "REFLOW", "FAST REFLOW"], state="readonly", width=12).grid(row=2, column=3, padx=4, pady=2, sticky="w")

        eb = ttk.Frame(ed)
        eb.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        ttk.Button(eb, text="+ Neu", command=self._on_add_segment).pack(side="left", padx=2)
        ttk.Button(eb, text="Übernehmen", command=self._on_update_segment).pack(side="left", padx=2)
        ttk.Button(eb, text="Löschen", command=self._on_delete_segment).pack(side="left", padx=2)
        ttk.Button(eb, text="▲", width=3, command=lambda: self._on_move_segment(-1)).pack(side="right", padx=2)
        ttk.Button(eb, text="▼", width=3, command=lambda: self._on_move_segment(1)).pack(side="right", padx=2)

        run_row = ttk.Frame(tab)
        run_row.pack(fill="x")
        ttk.Button(run_row, text="▶ Kurvenprofil starten", command=self._on_start_curve).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(run_row, text="■ Stoppen", command=self._on_stop_program).pack(side="left", expand=True, fill="x", padx=(4, 0))

    def _build_manual_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Manuell & Sicherheit")

        lhf = ttk.LabelFrame(tab, text="Unterhitze (Lower Heater) direkt schalten", padding=8)
        lhf.pack(fill="x", pady=(0, 8))
        for lvl, name in LH_NAMES.items():
            ttk.Button(lhf, text=name, command=lambda l=lvl: self._on_manual_lh(l)).pack(side="left", expand=True, fill="x", padx=2)

        uhf = ttk.LabelFrame(tab, text="Oberhitze (Upper Heater) direkt schalten (nur NORMAL MODE)", padding=8)
        uhf.pack(fill="x", pady=(0, 8))
        for lvl, name in UH_NAMES.items():
            ttk.Button(uhf, text=name, command=lambda l=lvl: self._on_manual_uh(l)).pack(side="left", expand=True, fill="x", padx=2)

        misc = ttk.LabelFrame(tab, text="Lüfter & Hardware-Funktionen", padding=8)
        misc.pack(fill="x", pady=(0, 8))
        ttk.Button(misc, text="Kühllüfter Umschalten (Park Mode)", command=self._on_manual_fan).pack(fill="x", pady=2)
        ttk.Button(misc, text="Buzzer Piep", command=self._on_manual_buzzer).pack(fill="x", pady=2)
        ttk.Button(misc, text="Hardware Cancel (AA F6 01 F5)", command=self._on_manual_cancel).pack(fill="x", pady=2)

        saf = ttk.LabelFrame(tab, text="Sicherheit", padding=8)
        saf.pack(fill="x")
        ttk.Label(saf, text="Max. Sicherheits-Temperatur (°C):").grid(row=0, column=0, sticky="w")
        self.var_safety_max = tk.DoubleVar(value=260.0)
        sb = ttk.Spinbox(saf, from_=100, to=320, increment=5, textvariable=self.var_safety_max, width=8, command=self._on_safety_changed)
        sb.grid(row=0, column=1, padx=6)
        sb.bind("<FocusOut>", lambda _e: self._on_safety_changed())

    # ------------------------------------------------------------------
    # Connection & Polling
    # ------------------------------------------------------------------
    def _refresh_ports(self) -> None:
        ports = list_serial_ports()
        items = [f"{dev} - {desc}" for dev, desc in ports]
        self.cmb_port["values"] = items
        if items and not self.cmb_port.get():
            self.cmb_port.current(0)

    def _select_port_in_combo(self, port_name: str) -> None:
        self._refresh_ports()
        for idx, val in enumerate(self.cmb_port["values"]):
            if val.startswith(port_name + " "):
                self.cmb_port.current(idx)
                return

    def _on_auto_detect(self) -> None:
        if self.station.is_connected:
            return
        self._append_log("Suche Jovy RE-7500 auf allen COM-Ports...")

        def worker() -> None:
            port = auto_detect_jovy_port()
            self._ui_queue.put(("auto_found", port))

        threading.Thread(target=worker, daemon=True).start()

    def _on_toggle_connect(self) -> None:
        if self.station.is_connected:
            self._disconnect()
        else:
            sel = self.cmb_port.get()
            if not sel:
                messagebox.showinfo("Port wählen", "Bitte einen COM-Port auswählen.")
                return
            port = sel.split(" - ", 1)[0].strip()
            self._connect_port(port)

    def _connect_port(self, port: str) -> None:
        try:
            status = self.station.connect(port)
            self.btn_connect.configure(text="Trennen")
            self._handle_status_update(status)
            self._start_polling()
        except Exception as exc:
            messagebox.showerror("Verbindungsfehler", f"Konnte nicht mit {port} verbinden:\n{exc}")

    def _disconnect(self) -> None:
        if self.controller.running:
            self.controller.stop("Verbindung getrennt")
        self._poll_stop.set()
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        self.station.disconnect()
        self._set_disconnected_ui()
        self._append_log("Verbindung getrennt.")

    def _set_disconnected_ui(self) -> None:
        self.btn_connect.configure(text="Verbinden")
        self.lbl_temp.configure(text="--- °C")
        self.lbl_lh.configure(text="L.H.: ---")
        self.lbl_uh.configure(text="U.H.: ---")
        self.lbl_mode.configure(text="Modus: ---")
        self.lbl_fan.configure(text="Lüfter: ---")

    def _start_polling(self) -> None:
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _poll_loop(self) -> None:
        while not self._poll_stop.is_set() and self.station.is_connected:
            try:
                status = self.station.read_status()
                alert = self.controller.step(status)
                self._ui_queue.put(("status", status))
                if alert:
                    self._ui_queue.put(("alert", alert))
            except Exception as exc:
                self._ui_queue.put(("conn_err", str(exc)))
                break
            self._poll_stop.wait(0.5)

    def _handle_status_update(self, status: JovyStatus) -> None:
        self._last_status = status
        if status.temp_c is None:
            self.lbl_temp.configure(text="TC N.C", foreground="#cc0000")
        else:
            self.lbl_temp.configure(text=f"{status.temp_c} °C", foreground="#b22222")

        self.lbl_lh.configure(text=f"L.H.: {status.lh_name}")
        self.lbl_uh.configure(text=f"U.H.: {status.uh_name}")
        self.lbl_mode.configure(
            text=f"Modus: {status.mode_name}",
            foreground="#006400" if status.machine_mode == MODE_NORMAL else "#666666",
        )
        self.lbl_fan.configure(text=f"Lüfter: {'AN' if status.fan_on else 'AUS'}")
        self.lbl_phase.configure(text=f"Phase: {self.controller.current_phase_name}")

        # Update Soll / Ist / Corridor Delta display
        tgt = self.controller.current_target_c
        if tgt is not None and status.temp_c is not None:
            delta = float(status.temp_c) - tgt
            corr = (
                self._active_curve.corridor_c
                if self.controller.mode == "CURVE"
                else float(self.var_simple_hyst.get())
            )
            in_corr = abs(delta) <= corr
            tag = "Im Korridor" if in_corr else "AUSSERHALB!"
            self.lbl_delta.configure(
                text=f"Soll: {tgt:.1f}°C | Ist: {status.temp_c}°C | Δ: {delta:+.1f}°C ({tag})",
                foreground="#007700" if in_corr else "#cc3300",
            )
        else:
            self.lbl_delta.configure(text="Soll/Ist: ---", foreground="#444444")

        if self._plot_start_ts is None:
            self._plot_start_ts = status.timestamp
        elapsed = status.timestamp - self._plot_start_ts
        self._samples.append(
            TelemetrySample(
                elapsed_s=elapsed,
                temp_c=status.temp_c,
                target_temp_c=self.controller.current_target_c,
                lh_status=status.lh_status,
                uh_status=status.uh_status,
                machine_mode=status.machine_mode,
                fan_on=status.fan_on,
                phase_name=self.controller.current_phase_name,
            )
        )
        # Keep memory bounded (e.g. 2 hours at 2 Hz = 14400 samples)
        if len(self._samples) > 14400:
            self._samples = self._samples[-14400:]
        self._redraw_chart()

    # ------------------------------------------------------------------
    # Actions: Simple, Curve, Manual, E-Stop
    # ------------------------------------------------------------------
    def _on_safety_changed(self) -> None:
        try:
            self.controller.safety_max_temp_c = float(self.var_safety_max.get())
        except tk.TclError:
            pass

    def _on_emergency_stop(self) -> None:
        self.controller.stop("NOT-AUS ausgelöst!", cool_fan_if_park=True)

    def _on_stop_program(self) -> None:
        self.controller.stop("Vom Benutzer gestoppt")

    def _on_start_simple(self) -> None:
        if not self.station.is_connected or self._last_status is None:
            messagebox.showinfo("Nicht verbunden", "Bitte zuerst mit der Jovy RE-7500 verbinden.")
            return
        cfg = SimpleProgramConfig(
            heater_mode=self.var_simple_heater.get(),
            lh_max_level=LH_LABEL_TO_ID[self.var_simple_lh.get()],
            uh_max_level=UH_LABEL_TO_ID[self.var_simple_uh.get()],
            target_temp_c=float(self.var_simple_target.get()),
            hold_seconds=int(self.var_simple_hold.get()),
            hysteresis_c=float(self.var_simple_hyst.get()),
            cooldown_fan=bool(self.var_simple_cool.get()),
        )
        try:
            self._reset_plot_origin()
            self.controller.start_simple(cfg, self._last_status)
        except Exception as exc:
            messagebox.showerror("Start fehlgeschlagen", str(exc))

    def _on_start_curve(self) -> None:
        if not self.station.is_connected or self._last_status is None:
            messagebox.showinfo("Nicht verbunden", "Bitte zuerst mit der Jovy RE-7500 verbinden.")
            return
        try:
            self._active_curve.name = self.var_curve_name.get().strip() or "Unbenannt"
            self._active_curve.hysteresis_c = float(self.var_curve_hyst.get())
            self._active_curve.corridor_c = float(self.var_curve_corridor.get())
            self._reset_plot_origin()
            self.controller.start_curve(self._active_curve, self._last_status)
        except Exception as exc:
            messagebox.showerror("Start fehlgeschlagen", str(exc))

    def _on_manual_lh(self, lvl: int) -> None:
        if self.controller.running:
            messagebox.showwarning("Programm aktiv", "Bitte zuerst das laufende Programm stoppen.")
            return
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(lambda: self.station.set_lh_level(lvl)), daemon=True).start()

    def _on_manual_uh(self, lvl: int) -> None:
        if self.controller.running:
            messagebox.showwarning("Programm aktiv", "Bitte zuerst das laufende Programm stoppen.")
            return
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(lambda: self.station.set_uh_level(lvl)), daemon=True).start()

    def _on_manual_fan(self) -> None:
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(self.station.toggle_cool_fan), daemon=True).start()

    def _on_manual_buzzer(self) -> None:
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(self.station.buzzer), daemon=True).start()

    def _on_manual_cancel(self) -> None:
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(self.station.cancel_process), daemon=True).start()

    def _run_safe(self, fn) -> None:
        try:
            fn()
        except Exception as exc:
            self._ui_queue.put(("alert", str(exc)))

    # ------------------------------------------------------------------
    # Curve Editor Operations
    # ------------------------------------------------------------------
    def _refresh_curve_table(self) -> None:
        self.tree_curve.delete(*self.tree_curve.get_children())
        for idx, seg in enumerate(self._active_curve.segments):
            self.tree_curve.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    seg.name,
                    seg.duration_s,
                    f"{seg.target_temp_c:.0f}",
                    LH_NAMES.get(seg.lh_max_level, "OFF"),
                    UH_NAMES.get(seg.uh_max_level, "OFF"),
                    "AN" if seg.fan_on else "-",
                ),
            )
        self.var_curve_name.set(self._active_curve.name)
        self.var_curve_hyst.set(self._active_curve.hysteresis_c)
        self.var_curve_corridor.set(self._active_curve.corridor_c)
        self._redraw_chart()

    def _refresh_saved_profiles(self, load_first: bool = False) -> None:
        self._saved_profiles = list_saved_profiles()
        names = [name for name, _path in self._saved_profiles]
        self.cmb_profiles["values"] = names
        if names:
            if not self.var_preset.get() or self.var_preset.get() not in names:
                self.cmb_profiles.current(0)
            if load_first:
                self._on_load_preset()

    def _on_corridor_changed(self) -> None:
        try:
            self._active_curve.corridor_c = float(self.var_curve_corridor.get())
            self._redraw_chart()
        except tk.TclError:
            pass

    def _on_new_curve(self) -> None:
        self._active_curve = CurveProfile(
            name="Neues Bauteil-Profil",
            hysteresis_c=2.0,
            corridor_c=5.0,
            segments=[
                CurveSegment("Preheat", duration_s=60, target_temp_c=120.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
            ],
        )
        self._refresh_curve_table()

    def _on_save_appdata_profile(self) -> None:
        try:
            self._active_curve.name = self.var_curve_name.get().strip() or "Unbenannt"
            self._active_curve.hysteresis_c = float(self.var_curve_hyst.get())
            self._active_curve.corridor_c = float(self.var_curve_corridor.get())
            target_path = get_profiles_dir() / f"{_safe_filename(self._active_curve.name)}.json"
            self._active_curve.to_json_file(target_path)
            self._refresh_saved_profiles()
            self.var_preset.set(self._active_curve.name)
            self._append_log(f"Profil in %APPDATA% gespeichert: {target_path}")
        except Exception as exc:
            messagebox.showerror("Fehler beim Speichern", str(exc))

    def _on_open_profiles_dir(self) -> None:
        pdir = get_profiles_dir()
        try:
            os.startfile(str(pdir))
        except Exception as exc:
            messagebox.showinfo("Profilordner", f"Pfad:\n{pdir}\n({exc})")

    def _on_select_segment(self, _event=None) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        seg = self._active_curve.segments[idx]
        self.var_seg_name.set(seg.name)
        self.var_seg_dur.set(seg.duration_s)
        self.var_seg_temp.set(seg.target_temp_c)
        self.var_seg_lh.set(LH_NAMES.get(seg.lh_max_level, "OFF"))
        self.var_seg_uh.set(UH_NAMES.get(seg.uh_max_level, "OFF"))
        self.var_seg_fan.set(seg.fan_on)

    def _read_segment_inputs(self) -> CurveSegment:
        fan_on = bool(self.var_seg_fan.get())
        lh = LH_OFF if fan_on else LH_LABEL_TO_ID[self.var_seg_lh.get()]
        uh = UH_OFF if fan_on else UH_LABEL_TO_ID[self.var_seg_uh.get()]
        return CurveSegment(
            name=self.var_seg_name.get().strip() or "Segment",
            duration_s=max(5, int(self.var_seg_dur.get())),
            target_temp_c=float(self.var_seg_temp.get()),
            lh_max_level=lh,
            uh_max_level=uh,
            fan_on=fan_on,
        )

    def _on_add_segment(self) -> None:
        self._active_curve.segments.append(self._read_segment_inputs())
        self._refresh_curve_table()

    def _on_update_segment(self) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        self._active_curve.segments[idx] = self._read_segment_inputs()
        self._refresh_curve_table()
        self.tree_curve.selection_set(str(idx))

    def _on_delete_segment(self) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        del self._active_curve.segments[idx]
        self._refresh_curve_table()

    def _on_move_segment(self, delta: int) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        new_idx = idx + delta
        if 0 <= new_idx < len(self._active_curve.segments):
            segs = self._active_curve.segments
            segs[idx], segs[new_idx] = segs[new_idx], segs[idx]
            self._refresh_curve_table()
            self.tree_curve.selection_set(str(new_idx))

    def _on_load_preset(self) -> None:
        name = self.var_preset.get()
        for pname, ppath in self._saved_profiles:
            if pname == name:
                try:
                    self._active_curve = CurveProfile.from_json_file(ppath)
                    self._refresh_curve_table()
                    self._append_log(f"Profil geladen: {name}")
                    return
                except Exception as exc:
                    messagebox.showerror("Fehler beim Laden", str(exc))
                    return
        if name in self._presets:
            src = self._presets[name]
            self._active_curve = CurveProfile(
                name=src.name,
                hysteresis_c=src.hysteresis_c,
                corridor_c=src.corridor_c,
                segments=[CurveSegment(**vars(s)) for s in src.segments],
            )
            self._refresh_curve_table()
            self._append_log(f"Vorlage geladen: {name}")

    def _on_open_curve_json(self) -> None:
        path = filedialog.askopenfilename(
            initialdir=str(get_profiles_dir()),
            filetypes=[("JSON Profile", "*.json"), ("Alle Dateien", "*.*")],
        )
        if not path:
            return
        try:
            self._active_curve = CurveProfile.from_json_file(path)
            self._refresh_curve_table()
            self._append_log(f"Profil geladen: {path}")
        except Exception as exc:
            messagebox.showerror("Fehler beim Laden", str(exc))

    def _on_save_curve_json(self) -> None:
        path = filedialog.asksaveasfilename(
            initialdir=str(get_profiles_dir()),
            initialfile=f"{_safe_filename(self.var_curve_name.get())}.json",
            defaultextension=".json",
            filetypes=[("JSON Profile", "*.json")],
        )
        if not path:
            return
        try:
            self._active_curve.name = self.var_curve_name.get().strip() or "Unbenannt"
            self._active_curve.hysteresis_c = float(self.var_curve_hyst.get())
            self._active_curve.corridor_c = float(self.var_curve_corridor.get())
            self._active_curve.to_json_file(path)
            self._refresh_saved_profiles()
            self._append_log(f"Profil gespeichert: {path}")
        except Exception as exc:
            messagebox.showerror("Fehler beim Speichern", str(exc))

    # ------------------------------------------------------------------
    # Charting & CSV Export
    # ------------------------------------------------------------------
    def _reset_plot_origin(self) -> None:
        self._samples.clear()
        self._plot_start_ts = time.time()
        self._redraw_chart()

    def _on_clear_graph(self) -> None:
        self._reset_plot_origin()

    def _on_export_csv(self) -> None:
        if not self._samples:
            messagebox.showinfo("Keine Daten", "Es sind noch keine Messwerte vorhanden.")
            return
        path = filedialog.asksaveasfilename(
            initialdir=str(get_logs_dir()),
            defaultextension=".csv",
            initialfile=f"jovy_log_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            filetypes=[("CSV Dateien", "*.csv")],
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Zeit_s", "Ist_Temp_C", "Soll_Temp_C", "LH", "UH", "Modus", "Luefter", "Phase"])
            for s in self._samples:
                writer.writerow([
                    f"{s.elapsed_s:.1f}",
                    "" if s.temp_c is None else s.temp_c,
                    "" if s.target_temp_c is None else f"{s.target_temp_c:.1f}",
                    LH_NAMES.get(s.lh_status, s.lh_status),
                    UH_NAMES.get(s.uh_status, s.uh_status),
                    "NORMAL" if s.machine_mode == MODE_NORMAL else "PARK",
                    "AN" if s.fan_on else "AUS",
                    s.phase_name,
                ])
        self._append_log(f"CSV exportiert: {path}")

    def _redraw_chart(self) -> None:
        c = self.canvas
        c.delete("all")
        w = max(200, c.winfo_width())
        h = max(150, c.winfo_height())

        pad_l, pad_r, pad_t, pad_b = 48, 18, 16, 30
        pw = w - pad_l - pad_r
        ph = h - pad_t - pad_b
        if pw <= 20 or ph <= 20:
            return

        max_temp = 300.0
        # Determine time span
        max_t = 300.0
        if self._samples:
            max_t = max(max_t, self._samples[-1].elapsed_s * 1.05)
        if self.notebook.index(self.notebook.select()) == 1 and self._active_curve.segments:
            max_t = max(max_t, float(self._active_curve.total_duration_s()))

        def tx(t_val: float) -> float:
            return pad_l + (t_val / max_t) * pw

        def ty(temp_val: float) -> float:
            clamped = max(0.0, min(max_temp, temp_val))
            return pad_t + ph - (clamped / max_temp) * ph

        # Grid lines
        for temp_tick in range(0, 301, 50):
            y = ty(temp_tick)
            c.create_line(pad_l, y, pad_l + pw, y, fill="#e6e6e6")
            c.create_text(pad_l - 6, y, text=f"{temp_tick}°", anchor="e", font=("Segoe UI", 8), fill="#555555")

        step_t = 60 if max_t <= 600 else 120
        for t_tick in range(0, int(max_t) + 1, step_t):
            x = tx(t_tick)
            c.create_line(x, pad_t, x, pad_t + ph, fill="#e6e6e6")
            c.create_text(x, pad_t + ph + 12, text=f"{t_tick}s", anchor="n", font=("Segoe UI", 8), fill="#555555")

        # Axes border
        c.create_rectangle(pad_l, pad_t, pad_l + pw, pad_t + ph, outline="#888888")

        # Preview planned curve & corridor when Curve Editor tab is active or curve is running
        if (self.controller.running and self.controller.mode == "CURVE") or (
            not self.controller.running and self.notebook.index(self.notebook.select()) == 1
        ):
            if self._active_curve.segments:
                start_t = (
                    float(self._last_status.temp_c)
                    if (self._last_status and self._last_status.temp_c is not None and not self.controller.running)
                    else self.controller._initial_temp_c
                )
                corr = max(0.0, self._active_curve.corridor_c)
                pts: list[float] = [tx(0.0), ty(start_t)]
                upper_pts: list[float] = [tx(0.0), ty(start_t + corr)]
                lower_pts_rev: list[float] = [tx(0.0), ty(start_t - corr)]
                acc_t = 0.0
                for seg in self._active_curve.segments:
                    acc_t += max(1, seg.duration_s)
                    x_pt = tx(acc_t)
                    pts.extend([x_pt, ty(seg.target_temp_c)])
                    upper_pts.extend([x_pt, ty(seg.target_temp_c + corr)])
                    lower_pts_rev = [x_pt, ty(seg.target_temp_c - corr)] + lower_pts_rev
                if len(pts) >= 4:
                    if corr > 0:
                        poly = upper_pts + lower_pts_rev
                        c.create_polygon(*poly, fill="#e3f2fd", outline="")
                        c.create_line(*upper_pts, fill="#90caf9", width=1, dash=(2, 3))
                        # Re-reverse lower_pts_rev pairs for line drawing
                        lower_line = []
                        for i in range(len(lower_pts_rev) - 2, -1, -2):
                            lower_line.extend([lower_pts_rev[i], lower_pts_rev[i + 1]])
                        c.create_line(*lower_line, fill="#90caf9", width=1, dash=(2, 3))
                    c.create_line(*pts, fill="#1f77b4", width=2, dash=(5, 4))

        # Recorded target line & corridor (for simple mode)
        target_pts: list[float] = []
        upper_simple: list[float] = []
        lower_simple_rev: list[float] = []
        actual_pts: list[float] = []
        simple_corr = max(0.0, float(self.var_simple_hyst.get()))
        for s in self._samples:
            x = tx(s.elapsed_s)
            if s.target_temp_c is not None:
                target_pts.extend([x, ty(s.target_temp_c)])
                upper_simple.extend([x, ty(s.target_temp_c + simple_corr)])
                lower_simple_rev = [x, ty(s.target_temp_c - simple_corr)] + lower_simple_rev
            if s.temp_c is not None:
                actual_pts.extend([x, ty(float(s.temp_c))])

        if len(target_pts) >= 4 and not (self.controller.running and self.controller.mode == "CURVE"):
            if simple_corr > 0:
                c.create_polygon(*(upper_simple + lower_simple_rev), fill="#e3f2fd", outline="")
            c.create_line(*target_pts, fill="#1f77b4", width=2, dash=(4, 4))
        if len(actual_pts) >= 4:
            c.create_line(*actual_pts, fill="#d62728", width=2.5)

    def _on_close(self) -> None:
        if self.controller.running:
            if not messagebox.askyesno("Beenden?", "Es läuft noch ein Heizprogramm. Heizer ausschalten und beenden?"):
                return
            self.controller.stop("Anwendung beendet")
        self._disconnect()
        self.destroy()
