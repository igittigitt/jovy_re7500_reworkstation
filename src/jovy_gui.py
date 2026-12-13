"""Tkinter GUI for Jovy Systems RE-7500 Control & Profiling."""

from __future__ import annotations

import ctypes
import csv
import datetime as dt
import os
import queue
import struct
import sys
import threading
import time
import tkinter as tk
import webbrowser
import zlib
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional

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
from jovy_i18n import TRANSLATIONS, load_settings, save_settings
from version import __version__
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


def _get_asset_path(filename: str) -> Path:
    """Return path to a bundled asset, supporting both source and PyInstaller."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "assets" / filename  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "assets" / filename


def _capture_hwnd_dib(hwnd: int) -> tuple[int, int, int, bytes, bytes]:
    """Capture a Win32 window's client area via PrintWindow as a 24-bit bottom-up BGR DIB."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int

    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError("Fenstergröße konnte nicht ermittelt werden.")
    w = max(1, rect.right - rect.left)
    h = max(1, rect.bottom - rect.top)

    hdc_win = user32.GetDC(hwnd)
    if not hdc_win:
        raise RuntimeError("Gerätekontext (DC) konnte nicht geöffnet werden.")

    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        if not hdc_mem or not hbmp:
            raise RuntimeError("Bitmap für Canvas-Erfassung konnte nicht erstellt werden.")

        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        pw_renderfullcontent = 2
        if not user32.PrintWindow(hwnd, hdc_mem, pw_renderfullcontent):
            if not user32.PrintWindow(hwnd, hdc_mem, 0):
                raise RuntimeError("PrintWindow-Erfassung des Diagramms fehlgeschlagen.")
        gdi32.SelectObject(hdc_mem, old_obj)
        old_obj = None

        stride = ((w * 3 + 3) // 4) * 4
        buf_size = stride * h
        bmi_header = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, buf_size, 0, 0, 0, 0)
        pixel_buf = ctypes.create_string_buffer(buf_size)
        if gdi32.GetDIBits(hdc_mem, hbmp, 0, h, pixel_buf, bmi_header, 0) != h:
            raise RuntimeError("Bitmap-Pixel konnten nicht ausgelesen werden.")
        return w, h, stride, bmi_header, pixel_buf.raw
    finally:
        if old_obj and hdc_mem:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


def _encode_png_from_bgr_dib(w: int, h: int, stride: int, raw_bgr: bytes) -> bytes:
    """Encode a 24-bit bottom-up BGR DIB pixel buffer as PNG bytes."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = []
    row_bytes = w * 3
    for row_idx in range(h - 1, -1, -1):
        start = row_idx * stride
        bgr_row = raw_bgr[start : start + row_bytes]
        rgb_row = bytearray(row_bytes)
        rgb_row[0::3] = bgr_row[2::3]
        rgb_row[1::3] = bgr_row[1::3]
        rgb_row[2::3] = bgr_row[0::3]
        rows.append(b"\x00" + bytes(rgb_row))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"".join(rows), 6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _copy_dib_to_clipboard(hwnd: int, dib_bytes: bytes) -> None:
    """Place a packed BITMAPINFOHEADER + pixel buffer onto the Windows clipboard as CF_DIB."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    gmem_moveable = 0x0002
    cf_dib = 8

    hmem = kernel32.GlobalAlloc(gmem_moveable, len(dib_bytes))
    if not hmem:
        raise RuntimeError("Speicher für Zwischenablage konnte nicht reserviert werden.")

    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise RuntimeError("Speicher für Zwischenablage konnte nicht gesperrt werden.")

    try:
        ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
    finally:
        kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(hwnd):
        kernel32.GlobalFree(hmem)
        raise RuntimeError("Zwischenablage konnte nicht geöffnet werden.")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(cf_dib, hmem):
            kernel32.GlobalFree(hmem)
            raise RuntimeError("Bild konnte nicht in die Zwischenablage kopiert werden.")
    finally:
        user32.CloseClipboard()


class JovyApp(tk.Tk):
    """Main application window."""

    def __init__(self) -> None:
        super().__init__()
        self.title(f"Jovy RE-7500 Control & Profiler v{__version__}")
        self.geometry("1220x780")
        self.minsize(1020, 680)

        self._ui_queue: queue.Queue[tuple] = queue.Queue()
        self.station = JovyStation(log_cb=self.log_threadsafe)
        self.controller = ProgramController(
            self.station,
            log_cb=self.log_threadsafe,
            pickup_cb=self._pickup_cb_threadsafe,
            pickup_close_cb=self._pickup_close_cb_threadsafe,
            tc_plaus_cb=self._tc_plaus_cb_threadsafe,
        )

        self._poll_thread: Optional[threading.Thread] = None
        self._poll_stop = threading.Event()
        self._samples: list[TelemetrySample] = []
        self._plot_start_ts: Optional[float] = None
        self._last_status: Optional[JovyStatus] = None

        self._settings = load_settings()
        self._lang = self._settings.get("language", "de")
        if self._lang not in TRANSLATIONS:
            self._lang = "de"
        self.var_lang = tk.StringVar(value=self._lang)
        self._selected_port: Optional[str] = None
        self._conn_dialog: Optional[tk.Toplevel] = None
        self._about_dialog: Optional[tk.Toplevel] = None
        self._pickup_dialog: Optional[tk.Toplevel] = None
        self._plaus_dialog: Optional[tk.Toplevel] = None
        self._dlg_cmb_port: Optional[ttk.Combobox] = None
        self._dlg_btn_connect: Optional[ttk.Button] = None

        self._presets = get_builtin_presets()
        self._saved_profiles: list[tuple[str, object]] = []
        ensure_default_profiles()
        self._active_curve: CurveProfile = self._presets["Pre-Profile 60°C (Nur Unterhitze)"]
        self._curve_dirty: bool = False
        self._current_profile_selection: str = ""

        self._build_menu()
        self._build_ui()
        self._apply_language()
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

    def _pickup_cb_threadsafe(self, hold_temp_c: float, max_hold_s: int) -> None:
        self._ui_queue.put(("pickup_prompt", hold_temp_c, max_hold_s))

    def _pickup_close_cb_threadsafe(self) -> None:
        self._ui_queue.put(("pickup_close",))

    def _tc_plaus_cb_threadsafe(self, kind: str, temp_c: float, rise_c: float, elapsed_s: int) -> None:
        self._ui_queue.put(("tc_plaus", kind, temp_c, rise_c, elapsed_s))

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
                    if self.controller.running:
                        self.controller.stop("Verbindungsabbruch")
                    self._set_disconnected_ui()
                elif kind == "conn_reconnecting":
                    self._set_conn_badge("reconnecting")
                elif kind == "conn_reconnected":
                    self._set_conn_badge("connected", port=str(item[1]))
                elif kind == "auto_found":
                    port = item[1]
                    if port:
                        self._append_log(f"Jovy RE-7500 automatisch an {port} gefunden.")
                        self._selected_port = port
                        if self._dlg_cmb_port is not None:
                            self._select_port_in_combo(port)
                        self._connect_port(port)
                    else:
                        self._append_log("Keine Jovy RE-7500 automatisch gefunden. Bitte Port manuell wählen.")
                elif kind == "pickup_prompt":
                    self._show_pickup_check_dialog(float(item[1]), int(item[2]))
                elif kind == "pickup_close":
                    self._close_pickup_check_dialog()
                elif kind == "tc_plaus":
                    self._show_tc_plausibility_dialog(str(item[1]), float(item[2]), float(item[3]), int(item[4]))
        except queue.Empty:
            pass
        if (
            self.controller.running
            and self.controller.mode == "CURVE"
            and self.controller._waiting_for_corridor
            and not self.controller._preheating_to_start
        ):
            blink_phase = int(time.time() * 2) % 2
            if blink_phase != getattr(self, "_last_corridor_blink_phase", -1):
                self._last_corridor_blink_phase = blink_phase
                self._redraw_chart()
        self.after(100, self._process_ui_queue)

    # ------------------------------------------------------------------
    # i18n & Menu Bar
    # ------------------------------------------------------------------
    def _t(self, key: str, **kwargs) -> str:
        text = TRANSLATIONS.get(self._lang, TRANSLATIONS["de"]).get(key, key)
        return text.format(**kwargs) if kwargs else text

    def _set_language(self, lang: str) -> None:
        if lang not in TRANSLATIONS:
            return
        self._lang = lang
        self.var_lang.set(lang)
        self._settings["language"] = lang
        save_settings(self._settings)
        self._build_menu()
        self._apply_language()

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label=self._t("menu_load_profile"), command=self._on_open_curve_json)
        file_menu.add_command(label=self._t("menu_save_profile"), command=self._on_save_curve_json)
        file_menu.add_command(label=self._t("menu_open_profiles_dir"), command=self._on_open_profiles_dir)
        file_menu.add_separator()
        file_menu.add_command(label=self._t("menu_connection"), command=self._open_connection_dialog)
        file_menu.add_separator()
        file_menu.add_command(label=self._t("menu_exit"), command=self._on_close)
        menubar.add_cascade(label=self._t("menu_file"), menu=file_menu)

        settings_menu = tk.Menu(menubar, tearoff=0)
        lang_menu = tk.Menu(settings_menu, tearoff=0)
        lang_menu.add_radiobutton(
            label=self._t("lang_de"),
            variable=self.var_lang,
            value="de",
            command=lambda: self._set_language("de"),
        )
        lang_menu.add_radiobutton(
            label=self._t("lang_en"),
            variable=self.var_lang,
            value="en",
            command=lambda: self._set_language("en"),
        )
        settings_menu.add_cascade(label=self._t("menu_language"), menu=lang_menu)
        menubar.add_cascade(label=self._t("menu_settings"), menu=settings_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label=self._t("menu_about"), command=self._open_about_dialog)
        menubar.add_cascade(label=self._t("menu_help"), menu=help_menu)

        self.config(menu=menubar)

    def _open_about_dialog(self) -> None:
        if self._about_dialog is not None and self._about_dialog.winfo_exists():
            self._about_dialog.lift()
            self._about_dialog.focus_force()
            return

        repo_url = "https://github.com/igittigitt/jovy_re7500_reworkstation"
        dlg = tk.Toplevel(self)
        dlg.title(self._t("about_title"))
        dlg.resizable(False, False)
        dlg.transient(self)
        self._about_dialog = dlg

        frame = ttk.Frame(dlg, padding=18)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=f"{self._t('app_title')} v{__version__}",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        ttk.Label(frame, text=self._t("about_desc"), wraplength=380, justify="left").pack(
            anchor="w", pady=(0, 10)
        )

        ttk.Label(frame, text="(c) 2026 by igittigitt", font=("Segoe UI", 9, "bold")).pack(
            anchor="w", pady=(0, 6)
        )

        link_row = ttk.Frame(frame)
        link_row.pack(anchor="w", pady=(0, 14))
        ttk.Label(link_row, text=self._t("about_repo")).pack(side="left", padx=(0, 6))
        link_lbl = tk.Label(
            link_row,
            text=repo_url,
            fg="#0066cc",
            cursor="hand2",
            font=("Segoe UI", 9, "underline"),
        )
        link_lbl.pack(side="left")
        link_lbl.bind("<Button-1>", lambda _e: webbrowser.open_new_tab(repo_url))

        ttk.Button(frame, text=self._t("about_close"), command=dlg.destroy).pack(anchor="e")

        dlg.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - dlg.winfo_width()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - dlg.winfo_height()) // 2)
        dlg.geometry(f"+{x}+{y}")

    def _open_connection_dialog(self) -> None:
        if self._conn_dialog is not None and self._conn_dialog.winfo_exists():
            self._conn_dialog.lift()
            self._conn_dialog.focus_force()
            return

        dlg = tk.Toplevel(self)
        dlg.title(self._t("conn_dialog_title"))
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        self._conn_dialog = dlg

        frame = ttk.Frame(dlg, padding=12)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=self._t("conn_port")).grid(row=0, column=0, padx=(0, 6), pady=4, sticky="w")
        cmb = ttk.Combobox(frame, width=32, state="readonly")
        cmb.grid(row=0, column=1, padx=4, pady=4)
        self._dlg_cmb_port = cmb

        ttk.Button(frame, text="↻", width=3, command=self._refresh_ports).grid(row=0, column=2, padx=4, pady=4)

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Button(btn_row, text=self._t("conn_auto"), command=self._on_auto_detect).pack(side="left", padx=(0, 6))
        btn_conn = ttk.Button(
            btn_row,
            text=self._t("conn_disconnect") if self.station.is_connected else self._t("conn_connect"),
            command=self._on_toggle_connect,
        )
        btn_conn.pack(side="left", padx=4)
        self._dlg_btn_connect = btn_conn
        ttk.Button(btn_row, text=self._t("conn_close"), command=dlg.destroy).pack(side="right")

        self._refresh_ports()
        if self._selected_port:
            self._select_port_in_combo(self._selected_port)

    def _show_tc_guide_dialog(self, on_confirm: Optional[Callable[[], None]] = None) -> None:
        """Show dialog illustrating correct thermocouple (T/C) positioning."""
        dlg = tk.Toplevel(self)
        dlg.title(self._t("tc_guide_title"))
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        frame = ttk.Frame(dlg, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=self._t("tc_guide_text"),
            justify="left",
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(0, 10))

        img_path = _get_asset_path("tc_positioning.png")
        if img_path.exists():
            img = tk.PhotoImage(file=str(img_path))
            dlg._tc_img = img  # type: ignore[attr-defined]
            ttk.Label(frame, image=img, relief="solid", borderwidth=1).pack(pady=(0, 12))

        def _confirm() -> None:
            dlg.destroy()
            if on_confirm is not None:
                on_confirm()

        btn_ok = ttk.Button(frame, text="OK", width=14, command=_confirm)
        btn_ok.pack(pady=(2, 0))
        btn_ok.focus_set()

        dlg.bind("<Return>", lambda _e: _confirm())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(0, px)}+{max(0, py)}")

    def _close_tc_plausibility_dialog(self) -> None:
        if self._plaus_dialog is not None and self._plaus_dialog.winfo_exists():
            self._plaus_dialog.destroy()
        self._plaus_dialog = None

    def _show_tc_plausibility_dialog(self, kind: str, temp_c: float, rise_c: float, elapsed_s: int) -> None:
        """Show warning or abort dialog when T/C temperature fails to rise during heating."""
        self._close_tc_plausibility_dialog()
        is_abort = kind == "abort"
        if is_abort:
            self._set_running_ui(False)

        dlg = tk.Toplevel(self)
        dlg.title(self._t("plaus_abort_title" if is_abort else "plaus_warn_title"))
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        self._plaus_dialog = dlg

        frame = ttk.Frame(dlg, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=self._t("plaus_abort_text" if is_abort else "plaus_warn_text", temp=temp_c, rise=rise_c, sec=elapsed_s),
            justify="left",
            font=("Segoe UI", 10),
            foreground="#b71c1c" if is_abort else "#e65100",
        ).pack(anchor="w", pady=(0, 14))

        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x")

        if is_abort:
            btn_ok = ttk.Button(btn_row, text=self._t("plaus_btn_ok"), width=14, command=self._close_tc_plausibility_dialog)
            btn_ok.pack(side="right")
            btn_ok.focus_set()
        else:
            def _on_ignore() -> None:
                self.controller.ignore_tc_plausibility_warning()
                self._close_tc_plausibility_dialog()

            def _on_abort() -> None:
                self.controller.stop("Vom Benutzer nach Plausibilitätswarnung abgebrochen", cool_fan_if_park=True)
                self._set_running_ui(False)
                self._close_tc_plausibility_dialog()

            ttk.Button(btn_row, text=self._t("plaus_btn_ignore"), command=_on_ignore).pack(side="left", padx=(0, 8))
            ttk.Button(btn_row, text=self._t("plaus_btn_stop"), command=_on_abort).pack(side="left")
            btn_ok = ttk.Button(btn_row, text=self._t("plaus_btn_ok"), width=10, command=self._close_tc_plausibility_dialog)
            btn_ok.pack(side="right")
            btn_ok.focus_set()

        dlg.bind("<Escape>", lambda _e: self._close_tc_plausibility_dialog())
        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(0, px)}+{max(0, py)}")

    def _close_pickup_check_dialog(self) -> None:
        if self._pickup_dialog is not None and self._pickup_dialog.winfo_exists():
            self._pickup_dialog.destroy()
        self._pickup_dialog = None

    def _show_pickup_check_dialog(self, hold_temp_c: float, max_hold_s: int) -> None:
        """Show chip float-test dialog with live countdown, Restart, and OK buttons."""
        self._close_pickup_check_dialog()
        dlg = tk.Toplevel(self)
        dlg.title(self._t("pickup_dlg_title"))
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)
        self._pickup_dialog = dlg

        frame = ttk.Frame(dlg, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=self._t("pickup_dlg_text", temp=hold_temp_c),
            justify="left",
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(0, 10))

        img_path = _get_asset_path("chip_nudge_test.png")
        if img_path.exists():
            img = tk.PhotoImage(file=str(img_path))
            dlg._nudge_img = img  # type: ignore[attr-defined]
            ttk.Label(frame, image=img, relief="solid", borderwidth=1).pack(pady=(0, 10))

        lbl_timer = ttk.Label(
            frame,
            text=self._t("pickup_dlg_timer", sec=max_hold_s),
            font=("Segoe UI", 12, "bold"),
            foreground="#1b5e20",
        )
        lbl_timer.pack(pady=(0, 12))

        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x")

        def _on_restart() -> None:
            new_sec = self.controller.restart_pickup_hold()
            lbl_timer.configure(text=self._t("pickup_dlg_timer", sec=new_sec), foreground="#1b5e20")

        def _on_ok() -> None:
            self.controller.confirm_pickup()
            self._close_pickup_check_dialog()

        ttk.Button(btn_row, text=self._t("pickup_btn_restart"), command=_on_restart).pack(side="left", padx=(0, 8))
        btn_ok = ttk.Button(btn_row, text=self._t("pickup_btn_ok"), command=_on_ok)
        btn_ok.pack(side="right")
        btn_ok.focus_set()

        def _tick_timer() -> None:
            if not dlg.winfo_exists():
                return
            rem = self.controller.pickup_remaining_s()
            if rem is None:
                self._close_pickup_check_dialog()
                return
            color = "#c62828" if rem <= 5 else "#1b5e20"
            lbl_timer.configure(text=self._t("pickup_dlg_timer", sec=rem), foreground=color)
            dlg.after(250, _tick_timer)

        dlg.after(250, _tick_timer)

        dlg.update_idletasks()
        px = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        py = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(0, px)}+{max(0, py)}")

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        # Top live status bar + Emergency Stop (Connection moved to File -> Connection...)
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")

        self.stat_frame = ttk.LabelFrame(top, text=self._t("live_status"), padding=6)
        self.stat_frame.pack(side="left", fill="both", expand=True, padx=(0, 8))

        self.lbl_temp = ttk.Label(self.stat_frame, text="--- °C", font=("Segoe UI", 22, "bold"), foreground="#b22222")
        self.lbl_temp.pack(side="left", padx=(6, 18))

        info_grid = ttk.Frame(self.stat_frame)
        info_grid.pack(side="left", fill="both", expand=True)

        self.lbl_lh = ttk.Label(info_grid, text="LOWER: ---", font=("Segoe UI", 10, "bold"), width=20)
        self.lbl_lh.grid(row=0, column=0, sticky="w", padx=4)
        self.lbl_uh = ttk.Label(info_grid, text="UPPER: ---", font=("Segoe UI", 10, "bold"), width=20)
        self.lbl_uh.grid(row=0, column=1, sticky="w", padx=4)
        self.lbl_mode = ttk.Label(info_grid, text="Modus: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_mode.grid(row=1, column=0, sticky="w", padx=4)
        self.lbl_fan = ttk.Label(info_grid, text="Lüfter: ---", font=("Segoe UI", 10, "bold"), width=18)
        self.lbl_fan.grid(row=1, column=1, sticky="w", padx=4)

        right_status = ttk.Frame(self.stat_frame)
        right_status.pack(side="right", padx=8)
        self.lbl_conn_badge = tk.Label(
            right_status,
            text=self._t("conn_status_disconnected"),
            font=("Segoe UI", 10, "bold"),
            bg="#ffebee",
            fg="#b71c1c",
            padx=10,
            pady=3,
            relief="groove",
            bd=1,
            cursor="hand2",
        )
        self.lbl_conn_badge.pack(anchor="e", pady=(0, 3))
        self.lbl_conn_badge.bind("<Button-1>", lambda _e: self._open_connection_dialog())
        self.lbl_phase = ttk.Label(right_status, text="Phase: Bereit", font=("Segoe UI", 10), foreground="#1f4e79")
        self.lbl_phase.pack(anchor="e")

        # Emergency Stop button
        self.btn_estop = tk.Button(
            top,
            text=self._t("estop"),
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
        self.notebook.bind("<<NotebookTabChanged>>", lambda _e: self._redraw_chart())

        self._build_simple_tab()
        self._build_curve_tab()
        self._build_manual_tab()

        # Right side: Live Plot + Log
        self.plot_frame = ttk.LabelFrame(right_frame, text=self._t("plot_title"), padding=6)
        self.plot_frame.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(self.plot_frame, bg="#ffffff", highlightthickness=1, highlightbackground="#cccccc")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._redraw_chart())

        plot_btns = ttk.Frame(self.plot_frame)
        plot_btns.pack(fill="x", pady=(6, 0))
        self.btn_clear_graph = ttk.Button(plot_btns, text=self._t("btn_clear_graph"), command=self._on_clear_graph)
        self.btn_clear_graph.pack(side="left", padx=4)
        self.btn_export_csv = ttk.Button(plot_btns, text=self._t("btn_export_csv"), command=self._on_export_csv)
        self.btn_export_csv.pack(side="left", padx=4)
        self.btn_save_png = ttk.Button(plot_btns, text=self._t("btn_save_png"), command=self._on_save_chart_png)
        self.btn_save_png.pack(side="left", padx=4)
        self.btn_copy_chart = ttk.Button(plot_btns, text=self._t("btn_copy_chart"), command=self._on_copy_chart)
        self.btn_copy_chart.pack(side="left", padx=4)
        self.lbl_delta = ttk.Label(plot_btns, text=self._t("soll_ist_none"), font=("Segoe UI", 9, "bold"), foreground="#444444")
        self.lbl_delta.pack(side="left", padx=12)
        self.lbl_legend = ttk.Label(plot_btns, text=self._t("legend"), foreground="#444444")
        self.lbl_legend.pack(side="right", padx=6)

        self.log_frame = ttk.LabelFrame(right_frame, text=self._t("log_title"), padding=4)
        self.log_frame.pack(fill="x", pady=(6, 0))
        self.txt_log = tk.Text(self.log_frame, height=8, state="disabled", font=("Consolas", 9), wrap="word")
        scroll_log = ttk.Scrollbar(self.log_frame, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll_log.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        scroll_log.pack(side="right", fill="y")

    def _build_simple_tab(self) -> None:
        self.tab_simple = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_simple, text=self._t("tab_simple"))

        self.var_simple_heater = tk.StringVar(value="LH_ONLY")
        self.hf_simple = ttk.LabelFrame(self.tab_simple, text=self._t("simple_heaters"), padding=8)
        self.hf_simple.pack(fill="x", pady=(0, 8))
        self.rb_lh_only = ttk.Radiobutton(self.hf_simple, text=self._t("simple_lh_only"), variable=self.var_simple_heater, value="LH_ONLY")
        self.rb_lh_only.pack(anchor="w")
        self.rb_uh_only = ttk.Radiobutton(self.hf_simple, text=self._t("simple_uh_only"), variable=self.var_simple_heater, value="UH_ONLY")
        self.rb_uh_only.pack(anchor="w")
        self.rb_both = ttk.Radiobutton(self.hf_simple, text=self._t("simple_both"), variable=self.var_simple_heater, value="BOTH")
        self.rb_both.pack(anchor="w")

        self.pf_simple = ttk.LabelFrame(self.tab_simple, text=self._t("simple_params"), padding=8)
        self.pf_simple.pack(fill="x", pady=(0, 8))

        self.lbl_s_target = ttk.Label(self.pf_simple, text=self._t("simple_target"))
        self.lbl_s_target.grid(row=0, column=0, sticky="w", pady=3)
        self.var_simple_target = tk.DoubleVar(value=120.0)
        ttk.Spinbox(self.pf_simple, from_=30, to=280, increment=5, textvariable=self.var_simple_target, width=10).grid(row=0, column=1, sticky="w", padx=6)

        self.lbl_s_lh = ttk.Label(self.pf_simple, text=self._t("simple_lh_max"))
        self.lbl_s_lh.grid(row=1, column=0, sticky="w", pady=3)
        self.var_simple_lh = tk.StringVar(value="REFLOW")
        ttk.Combobox(self.pf_simple, textvariable=self.var_simple_lh, values=["PREHEAT", "REFLOW", "FAST REFLOW"], state="readonly", width=14).grid(row=1, column=1, sticky="w", padx=6)

        self.lbl_s_uh = ttk.Label(self.pf_simple, text=self._t("simple_uh_max"))
        self.lbl_s_uh.grid(row=2, column=0, sticky="w", pady=3)
        self.var_simple_uh = tk.StringVar(value="REFLOW")
        ttk.Combobox(self.pf_simple, textvariable=self.var_simple_uh, values=["REFLOW", "FAST REFLOW"], state="readonly", width=14).grid(row=2, column=1, sticky="w", padx=6)

        self.lbl_s_hold = ttk.Label(self.pf_simple, text=self._t("simple_hold"))
        self.lbl_s_hold.grid(row=3, column=0, sticky="w", pady=3)
        self.var_simple_hold = tk.IntVar(value=120)
        ttk.Spinbox(self.pf_simple, from_=0, to=3600, increment=10, textvariable=self.var_simple_hold, width=10).grid(row=3, column=1, sticky="w", padx=6)

        self.lbl_s_hyst = ttk.Label(self.pf_simple, text=self._t("simple_hyst"))
        self.lbl_s_hyst.grid(row=4, column=0, sticky="w", pady=3)
        self.var_simple_hyst = tk.DoubleVar(value=2.0)
        ttk.Spinbox(self.pf_simple, from_=0.5, to=15.0, increment=0.5, textvariable=self.var_simple_hyst, width=10).grid(row=4, column=1, sticky="w", padx=6)

        self.var_simple_cool = tk.BooleanVar(value=False)
        self.chk_s_cool = ttk.Checkbutton(self.pf_simple, text=self._t("simple_cool"), variable=self.var_simple_cool)
        self.chk_s_cool.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 2))

        bf = ttk.Frame(self.tab_simple)
        bf.pack(fill="x", pady=6)
        self.btn_start_simple = self._create_run_toggle_button(bf, self._t("btn_start_simple"), self._on_start_simple)
        self.btn_start_simple.pack(fill="x")

        self.lbl_s_hint = ttk.Label(self.tab_simple, text=self._t("simple_hint"), wraplength=420, foreground="#555555")
        self.lbl_s_hint.pack(anchor="w", pady=(8, 0))

    def _build_curve_tab(self) -> None:
        self.tab_curve = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_curve, text=self._t("tab_curve"))

        # Profiles dropdown (switches immediately on selection)
        top_row = ttk.Frame(self.tab_curve)
        top_row.pack(fill="x", pady=(0, 4))
        self.lbl_c_prof = ttk.Label(top_row, text=self._t("curve_profile_lbl"))
        self.lbl_c_prof.pack(side="left")
        self.var_preset = tk.StringVar()
        self.cmb_profiles = ttk.Combobox(top_row, textvariable=self.var_preset, state="readonly", width=34)
        self.cmb_profiles.pack(side="left", padx=4, fill="x", expand=True)
        self.cmb_profiles.bind("<<ComboboxSelected>>", self._on_profile_selected)

        name_row = ttk.Frame(self.tab_curve)
        name_row.pack(fill="x", pady=(0, 4))
        self.lbl_c_name = ttk.Label(name_row, text=self._t("curve_name_lbl"))
        self.lbl_c_name.pack(side="left")
        self.var_curve_name = tk.StringVar(value=self._active_curve.name)
        ent_cname = ttk.Entry(name_row, textvariable=self.var_curve_name, width=26)
        ent_cname.pack(side="left", padx=4, fill="x", expand=True)
        ent_cname.bind("<KeyRelease>", lambda _e: self._mark_curve_dirty())
        self.btn_c_save_app = ttk.Button(name_row, text=self._t("btn_save_appdata"), command=self._on_save_appdata_profile)
        self.btn_c_save_app.pack(side="right", padx=2)

        file_row = ttk.Frame(self.tab_curve)
        file_row.pack(fill="x", pady=(0, 6))
        self.btn_c_new = ttk.Button(file_row, text=self._t("btn_new"), width=5, command=self._on_new_curve)
        self.btn_c_new.pack(side="left", padx=(0, 2))
        self.btn_c_open = ttk.Button(file_row, text=self._t("btn_open"), command=self._on_open_curve_json)
        self.btn_c_open.pack(side="left", padx=2)
        self.btn_c_save = ttk.Button(file_row, text=self._t("btn_save"), command=self._on_save_curve_json)
        self.btn_c_save.pack(side="left", padx=2)
        self.btn_c_dir = ttk.Button(file_row, text=self._t("btn_folder"), command=self._on_open_profiles_dir)
        self.btn_c_dir.pack(side="left", padx=2)

        param_row = ttk.Frame(self.tab_curve)
        param_row.pack(fill="x", pady=(0, 6))
        self.lbl_c_hyst = ttk.Label(param_row, text=self._t("curve_hyst_lbl"))
        self.lbl_c_hyst.pack(side="left")
        self.var_curve_hyst = tk.DoubleVar(value=2.0)
        sb_hyst = ttk.Spinbox(param_row, from_=0.5, to=15.0, increment=0.5, textvariable=self.var_curve_hyst, width=5, command=self._mark_curve_dirty)
        sb_hyst.pack(side="left", padx=(4, 12))
        sb_hyst.bind("<KeyRelease>", lambda _e: self._mark_curve_dirty())
        self.lbl_c_corr = ttk.Label(param_row, text=self._t("curve_corr_lbl"))
        self.lbl_c_corr.pack(side="left")
        self.var_curve_corridor = tk.DoubleVar(value=5.0)
        sb_corr = ttk.Spinbox(param_row, from_=1.0, to=30.0, increment=1.0, textvariable=self.var_curve_corridor, width=5, command=self._on_corridor_changed)
        sb_corr.pack(side="left", padx=(4, 10))
        sb_corr.bind("<FocusOut>", lambda _e: self._on_corridor_changed())
        self.lbl_c_preheat = ttk.Label(param_row, text=self._t("curve_preheat_lbl"))
        self.lbl_c_preheat.pack(side="left")
        self.var_curve_preheat = tk.DoubleVar(value=50.0)
        sb_pre = ttk.Spinbox(param_row, from_=0.0, to=150.0, increment=5.0, textvariable=self.var_curve_preheat, width=5, command=self._mark_curve_dirty)
        sb_pre.pack(side="left", padx=4)
        sb_pre.bind("<KeyRelease>", lambda _e: self._mark_curve_dirty())

        helper_row = ttk.Frame(self.tab_curve)
        helper_row.pack(fill="x", pady=(0, 6))
        self.var_wait_for_target = tk.BooleanVar(value=True)
        self.chk_corridor_helper = ttk.Checkbutton(
            helper_row,
            text=self._t("corridor_helper_chk"),
            variable=self.var_wait_for_target,
            command=self._on_corridor_helper_changed,
        )
        self.chk_corridor_helper.pack(side="left")

        pickup_row = ttk.Frame(self.tab_curve)
        pickup_row.pack(fill="x", pady=(0, 6))
        self.var_pickup_enabled = tk.BooleanVar(value=False)
        self.chk_pickup = ttk.Checkbutton(
            pickup_row,
            text=self._t("pickup_chk"),
            variable=self.var_pickup_enabled,
            command=self._on_pickup_changed,
        )
        self.chk_pickup.pack(side="left")
        self.var_pickup_start = tk.IntVar(value=0)
        self.sb_pickup_start = ttk.Spinbox(
            pickup_row, from_=0, to=3600, increment=5, textvariable=self.var_pickup_start, width=5, command=self._on_pickup_changed
        )
        self.sb_pickup_start.pack(side="left", padx=(4, 4))
        self.sb_pickup_start.bind("<FocusOut>", lambda _e: self._on_pickup_changed())
        self.sb_pickup_start.bind("<KeyRelease>", lambda _e: self._on_pickup_changed())
        self.lbl_pickup_to = ttk.Label(pickup_row, text=self._t("pickup_to"))
        self.lbl_pickup_to.pack(side="left")
        self.var_pickup_end = tk.IntVar(value=0)
        self.sb_pickup_end = ttk.Spinbox(
            pickup_row, from_=0, to=3600, increment=5, textvariable=self.var_pickup_end, width=5, command=self._on_pickup_changed
        )
        self.sb_pickup_end.pack(side="left", padx=(4, 10))
        self.sb_pickup_end.bind("<FocusOut>", lambda _e: self._on_pickup_changed())
        self.sb_pickup_end.bind("<KeyRelease>", lambda _e: self._on_pickup_changed())
        self.lbl_pickup_max = ttk.Label(pickup_row, text=self._t("pickup_max_lbl"))
        self.lbl_pickup_max.pack(side="left")
        self.var_pickup_max = tk.IntVar(value=30)
        self.sb_pickup_max = ttk.Spinbox(
            pickup_row, from_=5, to=300, increment=5, textvariable=self.var_pickup_max, width=5, command=self._on_pickup_changed
        )
        self.sb_pickup_max.pack(side="left", padx=(4, 0))
        self.sb_pickup_max.bind("<FocusOut>", lambda _e: self._on_pickup_changed())
        self.sb_pickup_max.bind("<KeyRelease>", lambda _e: self._on_pickup_changed())

        # Segment table
        cols = ("name", "dur", "temp", "lh", "uh", "fan", "pickup")
        self.tree_curve = ttk.Treeview(self.tab_curve, columns=cols, show="headings", height=7)
        self.tree_curve.column("name", width=200, minwidth=140)
        self.tree_curve.column("dur", width=50, anchor="center")
        self.tree_curve.column("temp", width=50, anchor="center")
        self.tree_curve.column("lh", width=70, anchor="center")
        self.tree_curve.column("uh", width=70, anchor="center")
        self.tree_curve.column("fan", width=42, anchor="center")
        self.tree_curve.column("pickup", width=48, anchor="center")
        self.tree_curve.pack(fill="both", expand=True, pady=(0, 6))
        self.tree_curve.bind("<<TreeviewSelect>>", self._on_select_segment)

        # Segment editor fields
        self.ed_frame = ttk.LabelFrame(self.tab_curve, text=self._t("seg_edit_title"), padding=6)
        self.ed_frame.pack(fill="x", pady=(0, 6))

        self.var_seg_name = tk.StringVar(value="Phase")
        self.var_seg_dur = tk.IntVar(value=60)
        self.var_seg_temp = tk.DoubleVar(value=150.0)
        self.var_seg_lh = tk.StringVar(value="REFLOW")
        self.var_seg_uh = tk.StringVar(value="OFF")
        self.var_seg_fan = tk.BooleanVar(value=False)
        self.var_seg_pickup = tk.BooleanVar(value=False)

        self.lbl_seg_name = ttk.Label(self.ed_frame, text=self._t("seg_name"))
        self.lbl_seg_name.grid(row=0, column=0, sticky="w")
        ttk.Entry(self.ed_frame, textvariable=self.var_seg_name, width=18).grid(row=0, column=1, padx=4, pady=2, sticky="w")
        self.lbl_seg_dur = ttk.Label(self.ed_frame, text=self._t("seg_dur"))
        self.lbl_seg_dur.grid(row=0, column=2, sticky="w")
        ttk.Spinbox(self.ed_frame, from_=5, to=3600, increment=5, textvariable=self.var_seg_dur, width=7).grid(row=0, column=3, padx=4, pady=2, sticky="w")

        self.lbl_seg_temp = ttk.Label(self.ed_frame, text=self._t("seg_temp"))
        self.lbl_seg_temp.grid(row=1, column=0, sticky="w")
        ttk.Spinbox(self.ed_frame, from_=20, to=280, increment=5, textvariable=self.var_seg_temp, width=7).grid(row=1, column=1, padx=4, pady=2, sticky="w")
        self.chk_seg_fan = ttk.Checkbutton(self.ed_frame, text=self._t("seg_fan"), variable=self.var_seg_fan)
        self.chk_seg_fan.grid(row=1, column=2, columnspan=2, sticky="w")

        self.lbl_seg_lh = ttk.Label(self.ed_frame, text=self._t("seg_lh"))
        self.lbl_seg_lh.grid(row=2, column=0, sticky="w")
        ttk.Combobox(self.ed_frame, textvariable=self.var_seg_lh, values=["OFF", "PREHEAT", "REFLOW", "FAST REFLOW"], state="readonly", width=12).grid(row=2, column=1, padx=4, pady=2, sticky="w")
        self.lbl_seg_uh = ttk.Label(self.ed_frame, text=self._t("seg_uh"))
        self.lbl_seg_uh.grid(row=2, column=2, sticky="w")
        ttk.Combobox(self.ed_frame, textvariable=self.var_seg_uh, values=["OFF", "REFLOW", "FAST REFLOW"], state="readonly", width=12).grid(row=2, column=3, padx=4, pady=2, sticky="w")

        self.chk_seg_pickup = ttk.Checkbutton(
            self.ed_frame,
            text=self._t("seg_pickup"),
            variable=self.var_seg_pickup,
            command=self._on_seg_pickup_toggled,
        )
        self.chk_seg_pickup.grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 0))

        eb = ttk.Frame(self.ed_frame)
        eb.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.btn_seg_add = ttk.Button(eb, text=self._t("btn_seg_add"), command=self._on_add_segment)
        self.btn_seg_add.pack(side="left", padx=2)
        self.btn_seg_apply = ttk.Button(eb, text=self._t("btn_seg_apply"), command=self._on_update_segment)
        self.btn_seg_apply.pack(side="left", padx=2)
        self.btn_seg_del = ttk.Button(eb, text=self._t("btn_seg_del"), command=self._on_delete_segment)
        self.btn_seg_del.pack(side="left", padx=2)
        ttk.Button(eb, text="▲", width=3, command=lambda: self._on_move_segment(-1)).pack(side="right", padx=2)
        ttk.Button(eb, text="▼", width=3, command=lambda: self._on_move_segment(1)).pack(side="right", padx=2)

        run_row = ttk.Frame(self.tab_curve)
        run_row.pack(fill="x", pady=(4, 2))
        self.btn_start_curve = self._create_run_toggle_button(run_row, self._t("btn_start_curve"), self._on_start_curve)
        self.btn_start_curve.pack(fill="x")

    def _build_manual_tab(self) -> None:
        self.tab_manual = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_manual, text=self._t("tab_manual"))

        self.lhf_manual = ttk.LabelFrame(self.tab_manual, text=self._t("man_lh"), padding=8)
        self.lhf_manual.pack(fill="x", pady=(0, 8))
        for lvl, name in LH_NAMES.items():
            ttk.Button(self.lhf_manual, text=name, command=lambda l=lvl: self._on_manual_lh(l)).pack(side="left", expand=True, fill="x", padx=2)

        self.uhf_manual = ttk.LabelFrame(self.tab_manual, text=self._t("man_uh"), padding=8)
        self.uhf_manual.pack(fill="x", pady=(0, 8))
        for lvl, name in UH_NAMES.items():
            ttk.Button(self.uhf_manual, text=name, command=lambda l=lvl: self._on_manual_uh(l)).pack(side="left", expand=True, fill="x", padx=2)

        self.misc_manual = ttk.LabelFrame(self.tab_manual, text=self._t("man_misc"), padding=8)
        self.misc_manual.pack(fill="x", pady=(0, 8))
        self.btn_man_fan = ttk.Button(self.misc_manual, text=self._t("btn_man_fan"), command=self._on_manual_fan)
        self.btn_man_fan.pack(fill="x", pady=2)
        self.btn_man_buzzer = ttk.Button(self.misc_manual, text=self._t("btn_man_buzzer"), command=self._on_manual_buzzer)
        self.btn_man_buzzer.pack(fill="x", pady=2)
        self.btn_man_cancel = ttk.Button(self.misc_manual, text=self._t("btn_man_cancel"), command=self._on_manual_cancel)
        self.btn_man_cancel.pack(fill="x", pady=2)

        self.saf_manual = ttk.LabelFrame(self.tab_manual, text=self._t("man_safety"), padding=8)
        self.saf_manual.pack(fill="x")
        self.lbl_saf_max = ttk.Label(self.saf_manual, text=self._t("man_safety_max"))
        self.lbl_saf_max.grid(row=0, column=0, sticky="w")
        self.var_safety_max = tk.DoubleVar(value=260.0)
        sb = ttk.Spinbox(self.saf_manual, from_=100, to=320, increment=5, textvariable=self.var_safety_max, width=8, command=self._on_safety_changed)
        sb.grid(row=0, column=1, padx=6)
        sb.bind("<FocusOut>", lambda _e: self._on_safety_changed())

    def _apply_language(self) -> None:
        self.title(f"{self._t('app_title')} v{__version__}")
        self.stat_frame.configure(text=self._t("live_status"))
        self.btn_estop.configure(text=self._t("estop"))
        self.plot_frame.configure(text=self._t("plot_title"))
        self.btn_clear_graph.configure(text=self._t("btn_clear_graph"))
        self.btn_export_csv.configure(text=self._t("btn_export_csv"))
        self.btn_save_png.configure(text=self._t("btn_save_png"))
        self.btn_copy_chart.configure(text=self._t("btn_copy_chart"))
        self.lbl_legend.configure(text=self._t("legend"))
        self.log_frame.configure(text=self._t("log_title"))

        self.notebook.tab(self.tab_simple, text=self._t("tab_simple"))
        self.notebook.tab(self.tab_curve, text=self._t("tab_curve"))
        self.notebook.tab(self.tab_manual, text=self._t("tab_manual"))

        self.hf_simple.configure(text=self._t("simple_heaters"))
        self.rb_lh_only.configure(text=self._t("simple_lh_only"))
        self.rb_uh_only.configure(text=self._t("simple_uh_only"))
        self.rb_both.configure(text=self._t("simple_both"))
        self.pf_simple.configure(text=self._t("simple_params"))
        self.lbl_s_target.configure(text=self._t("simple_target"))
        self.lbl_s_lh.configure(text=self._t("simple_lh_max"))
        self.lbl_s_uh.configure(text=self._t("simple_uh_max"))
        self.lbl_s_hold.configure(text=self._t("simple_hold"))
        self.lbl_s_hyst.configure(text=self._t("simple_hyst"))
        self.chk_s_cool.configure(text=self._t("simple_cool"))
        self._set_running_ui(self.controller.running)
        self.lbl_s_hint.configure(text=self._t("simple_hint"))

        self.lbl_c_prof.configure(text=self._t("curve_profile_lbl"))
        self.lbl_c_name.configure(text=self._t("curve_name_lbl"))
        self.btn_c_save_app.configure(text=self._t("btn_save_appdata"))
        self.btn_c_new.configure(text=self._t("btn_new"))
        self.btn_c_open.configure(text=self._t("btn_open"))
        self.btn_c_save.configure(text=self._t("btn_save"))
        self.btn_c_dir.configure(text=self._t("btn_folder"))
        self.lbl_c_hyst.configure(text=self._t("curve_hyst_lbl"))
        self.lbl_c_corr.configure(text=self._t("curve_corr_lbl"))
        self.lbl_c_preheat.configure(text=self._t("curve_preheat_lbl"))
        self.chk_pickup.configure(text=self._t("pickup_chk"))
        self.chk_corridor_helper.configure(text=self._t("corridor_helper_chk"))
        self.lbl_pickup_to.configure(text=self._t("pickup_to"))
        self.lbl_pickup_max.configure(text=self._t("pickup_max_lbl"))

        self.tree_curve.heading("name", text=self._t("col_seg"))
        self.tree_curve.heading("dur", text=self._t("col_dur"))
        self.tree_curve.heading("temp", text=self._t("col_temp"))
        self.tree_curve.heading("lh", text=self._t("col_lh"))
        self.tree_curve.heading("uh", text=self._t("col_uh"))
        self.tree_curve.heading("fan", text=self._t("col_fan"))
        self.tree_curve.heading("pickup", text=self._t("col_pickup"))

        self.ed_frame.configure(text=self._t("seg_edit_title"))
        self.lbl_seg_name.configure(text=self._t("seg_name"))
        self.lbl_seg_dur.configure(text=self._t("seg_dur"))
        self.lbl_seg_temp.configure(text=self._t("seg_temp"))
        self.chk_seg_fan.configure(text=self._t("seg_fan"))
        self.chk_seg_pickup.configure(text=self._t("seg_pickup"))
        self.lbl_seg_lh.configure(text=self._t("seg_lh"))
        self.lbl_seg_uh.configure(text=self._t("seg_uh"))
        self.btn_seg_add.configure(text=self._t("btn_seg_add"))
        self.btn_seg_apply.configure(text=self._t("btn_seg_apply"))
        self.btn_seg_del.configure(text=self._t("btn_seg_del"))
        self._set_running_ui(self.controller.running)

        self.lhf_manual.configure(text=self._t("man_lh"))
        self.uhf_manual.configure(text=self._t("man_uh"))
        self.misc_manual.configure(text=self._t("man_misc"))
        self.btn_man_fan.configure(text=self._t("btn_man_fan"))
        self.btn_man_buzzer.configure(text=self._t("btn_man_buzzer"))
        self.btn_man_cancel.configure(text=self._t("btn_man_cancel"))
        self.saf_manual.configure(text=self._t("man_safety"))
        self.lbl_saf_max.configure(text=self._t("man_safety_max"))

        if self.station.is_connected and self.station.port_name:
            self._set_conn_badge("connected", port=self.station.port_name)
        else:
            self._set_conn_badge("disconnected")

    def _set_conn_badge(self, state: str, port: str = "") -> None:
        if state == "connected":
            self.lbl_conn_badge.configure(
                text=self._t("conn_status_connected", port=port),
                bg="#e8f5e9",
                fg="#1b5e20",
            )
        elif state == "reconnecting":
            self.lbl_conn_badge.configure(
                text=self._t("conn_status_reconnecting"),
                bg="#fff8e1",
                fg="#e65100",
            )
        else:
            self.lbl_conn_badge.configure(
                text=self._t("conn_status_disconnected"),
                bg="#ffebee",
                fg="#b71c1c",
            )

    # ------------------------------------------------------------------
    # Connection & Polling
    # ------------------------------------------------------------------
    def _refresh_ports(self) -> None:
        if self._dlg_cmb_port is None or not self._dlg_cmb_port.winfo_exists():
            return
        ports = list_serial_ports()
        items = [f"{dev} - {desc}" for dev, desc in ports]
        self._dlg_cmb_port["values"] = items
        if items and not self._dlg_cmb_port.get():
            self._dlg_cmb_port.current(0)

    def _select_port_in_combo(self, port_name: str) -> None:
        self._refresh_ports()
        if self._dlg_cmb_port is None or not self._dlg_cmb_port.winfo_exists():
            return
        for idx, val in enumerate(self._dlg_cmb_port["values"]):
            if val.startswith(port_name + " "):
                self._dlg_cmb_port.current(idx)
                return

    def _on_auto_detect(self) -> None:
        if self.station.is_connected:
            self._append_log(f"Bereits mit {self.station.port_name} verbunden.")
            return
        self._append_log("Suche Jovy RE-7500 auf allen COM-Ports...")
        pref = self._settings.get("last_port")

        def worker() -> None:
            port = auto_detect_jovy_port(preferred_port=pref, log_cb=self.log_threadsafe)
            self._ui_queue.put(("auto_found", port))

        threading.Thread(target=worker, daemon=True).start()

    def _on_toggle_connect(self) -> None:
        if self.station.is_connected:
            self._disconnect()
        else:
            if self._dlg_cmb_port is None or not self._dlg_cmb_port.winfo_exists():
                self._open_connection_dialog()
                return
            sel = self._dlg_cmb_port.get()
            if not sel:
                messagebox.showinfo("Port wählen", "Bitte einen COM-Port auswählen.")
                return
            port = sel.split(" - ", 1)[0].strip()
            self._selected_port = port
            self._connect_port(port)

    def _connect_port(self, port: str) -> None:
        try:
            status = self.station.connect(port)
            self._selected_port = port
            self._settings["last_port"] = port
            save_settings(self._settings)
            self._set_conn_badge("connected", port=port)
            if self._dlg_btn_connect is not None and self._dlg_btn_connect.winfo_exists():
                self._dlg_btn_connect.configure(text=self._t("conn_disconnect"))
            self._handle_status_update(status)
            self._start_polling()
        except Exception as exc:
            messagebox.showerror("Verbindungsfehler", f"Konnte nicht mit {port} verbinden:\n{exc}")

    def _disconnect(self) -> None:
        self._set_running_ui(self.controller.running)
        if self.controller.running:
            self.controller.stop("Verbindung getrennt")
        self._poll_stop.set()
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)
        self.station.disconnect()
        self._set_disconnected_ui()
        self._append_log("Verbindung getrennt.")

    def _set_disconnected_ui(self) -> None:
        self._set_conn_badge("disconnected")
        self._set_running_ui(False)
        if self._dlg_btn_connect is not None and self._dlg_btn_connect.winfo_exists():
            self._dlg_btn_connect.configure(text=self._t("conn_connect"))
        self.lbl_temp.configure(text="--- °C")
        self.lbl_lh.configure(text=f"{self._t('lh_prefix')} ---")
        self.lbl_uh.configure(text=f"{self._t('uh_prefix')} ---")
        self.lbl_mode.configure(text=f"{self._t('mode_prefix')} ---")
        self.lbl_fan.configure(text=f"{self._t('fan_prefix')} ---")

    def _start_polling(self) -> None:
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _poll_loop(self) -> None:
        consec_errors = 0
        last_port = self.station.port_name
        while not self._poll_stop.is_set():
            try:
                if not self.station.is_connected:
                    raise ConnectionError("Port geschlossen")
                status = self.station.read_status()
                if consec_errors > 0:
                    consec_errors = 0
                    self._ui_queue.put(("conn_reconnected", self.station.port_name or last_port or ""))
                    self._ui_queue.put(("log", "Verbindung zur Jovy RE-7500 stabilisiert."))
                alert = self.controller.step(status)
                self._ui_queue.put(("status", status))
                if alert:
                    self._ui_queue.put(("alert", alert))
                self._poll_stop.wait(0.5)
            except Exception as exc:
                consec_errors += 1
                if consec_errors == 1:
                    self._ui_queue.put(("log", f"Kurzer Kommunikationsaussetzer ({exc}) – versuche erneut..."))
                    self._ui_queue.put(("conn_reconnecting",))
                    self._poll_stop.wait(0.25)
                    continue
                if consec_errors <= 4:
                    port_try = last_port or self._selected_port
                    if port_try:
                        try:
                            self.station.disconnect()
                            self.station.connect(port_try)
                            last_port = port_try
                            consec_errors = 0
                            self._ui_queue.put(("conn_reconnected", port_try))
                            self._ui_queue.put(("log", f"Verbindung zu {port_try} wiederhergestellt."))
                            continue
                        except Exception:
                            pass
                    self._poll_stop.wait(0.6)
                    continue
                self.station.disconnect()
                self._ui_queue.put(("conn_err", str(exc)))
                break

    def _handle_status_update(self, status: JovyStatus) -> None:
        self._last_status = status
        if status.temp_c is None:
            self.lbl_temp.configure(text="TC N.C", foreground="#cc0000")
        else:
            self.lbl_temp.configure(text=f"{status.temp_c} °C", foreground="#b22222")

        self.lbl_lh.configure(text=f"{self._t('lh_prefix')} {status.lh_name}")
        self.lbl_uh.configure(text=f"{self._t('uh_prefix')} {status.uh_name}")
        self.lbl_mode.configure(
            text=f"{self._t('mode_prefix')} {status.mode_name}",
            foreground="#006400" if status.machine_mode == MODE_NORMAL else "#666666",
        )
        self.lbl_fan.configure(text=f"{self._t('fan_prefix')} {self._t('fan_on') if status.fan_on else self._t('fan_off')}")
        self.lbl_phase.configure(text=f"{self._t('phase_prefix')} {self.controller.current_phase_name}")
        self._set_running_ui(self.controller.running)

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
            tag = self._t("in_corridor") if in_corr else self._t("out_corridor")
            self.lbl_delta.configure(
                text=f"Soll: {tgt:.1f}°C | Ist: {status.temp_c}°C | Δ: {delta:+.1f}°C ({tag})",
                foreground="#007700" if in_corr else "#cc3300",
            )
        else:
            self.lbl_delta.configure(text=self._t("soll_ist_none"), foreground="#444444")

        self._set_running_ui(self.controller.running)
        if self.controller.running:
            if self.controller._preheating_to_start:
                self._plot_start_ts = None
                self._redraw_chart()
                return
            if self.controller.mode == "CURVE":
                elapsed = self.controller._curve_elapsed_s
            else:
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

    @staticmethod
    def _create_run_toggle_button(parent: tk.Widget, text: str, command) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            font=("Segoe UI", 13, "bold"),
            pady=8,
            bg="#e8f5e9",
            fg="#1b5e20",
            activebackground="#c8e6c9",
            activeforeground="#1b5e20",
            relief="raised",
            bd=2,
            cursor="hand2",
        )

    def _set_running_ui(self, is_running: bool) -> None:
        self.cmb_profiles.configure(state="disabled" if is_running else "readonly")
        self.btn_c_new.configure(state="disabled" if is_running else "normal")
        self.btn_c_open.configure(state="disabled" if is_running else "normal")
        for btn, start_key, start_cmd in (
            (self.btn_start_simple, "btn_start_simple", self._on_start_simple),
            (self.btn_start_curve, "btn_start_curve", self._on_start_curve),
        ):
            if is_running:
                btn.configure(
                    text=self._t("btn_stop"),
                    bg="#ffebee",
                    fg="#b71c1c",
                    activebackground="#ffcdd2",
                    activeforeground="#b71c1c",
                    command=self._on_stop_program,
                )
            else:
                btn.configure(
                    text=self._t(start_key),
                    bg="#e8f5e9",
                    fg="#1b5e20",
                    activebackground="#c8e6c9",
                    activeforeground="#1b5e20",
                    command=start_cmd,
                )

    def _on_emergency_stop(self) -> None:
        self.controller.stop("NOT-AUS ausgelöst!", cool_fan_if_park=True)
        self._set_running_ui(False)

    def _on_stop_program(self) -> None:
        self.controller.stop("Vom Benutzer gestoppt")
        self._set_running_ui(False)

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
        def _do_start() -> None:
            if not self.station.is_connected or self._last_status is None:
                return
            try:
                self._reset_plot_origin()
                self.controller.start_simple(cfg, self._last_status)
                self._set_running_ui(True)
            except Exception as exc:
                messagebox.showerror("Start fehlgeschlagen", str(exc))

        self._show_tc_guide_dialog(on_confirm=_do_start)

    def _on_start_curve(self) -> None:
        if not self.station.is_connected or self._last_status is None:
            messagebox.showinfo("Nicht verbunden", "Bitte zuerst mit der Jovy RE-7500 verbinden.")
            return
        if not self._active_curve.segments:
            messagebox.showerror("Start fehlgeschlagen", "Das Kurvenprofil enthält keine Phasen.")
            return

        def _do_start() -> None:
            if not self.station.is_connected or self._last_status is None:
                return
            try:
                self._sync_curve_params_from_ui()
                self._reset_plot_origin()
                self.controller.start_curve(self._active_curve, self._last_status)
                self._set_running_ui(True)
                self._redraw_chart()
            except Exception as exc:
                messagebox.showerror("Start fehlgeschlagen", str(exc))

        self._show_tc_guide_dialog(on_confirm=_do_start)

    def _on_manual_lh(self, lvl: int) -> None:
        self._set_running_ui(self.controller.running)
        if self.controller.running:
            messagebox.showwarning("Programm aktiv", "Bitte zuerst das laufende Programm stoppen.")
            return
        if not self.station.is_connected:
            return
        threading.Thread(target=lambda: self._run_safe(lambda: self.station.set_lh_level(lvl)), daemon=True).start()

    def _on_manual_uh(self, lvl: int) -> None:
        self._set_running_ui(self.controller.running)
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
                    "⬆" if seg.pickup else "-",
                ),
            )
        self.var_curve_name.set(self._active_curve.name)
        self.var_curve_hyst.set(self._active_curve.hysteresis_c)
        self.var_curve_corridor.set(self._active_curve.corridor_c)
        self.var_curve_preheat.set(self._active_curve.preheat_start_temp_c)
        self.var_wait_for_target.set(self._active_curve.wait_for_target)
        has_pickup = (
            self._active_curve.pickup_start_s is not None
            and self._active_curve.pickup_end_s is not None
        )
        self.var_pickup_enabled.set(has_pickup)
        self.var_pickup_start.set(self._active_curve.pickup_start_s or 0)
        self.var_pickup_end.set(self._active_curve.pickup_end_s or 0)
        self.var_pickup_max.set(self._active_curve.pickup_max_hold_s)
        state = "normal" if has_pickup else "disabled"
        self.sb_pickup_start.configure(state=state)
        self.sb_pickup_end.configure(state=state)
        self.sb_pickup_max.configure(state=state)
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

    def _mark_curve_dirty(self) -> None:
        self._curve_dirty = True

    def _on_corridor_changed(self) -> None:
        try:
            self._active_curve.corridor_c = float(self.var_curve_corridor.get())
            self._curve_dirty = True
            self._redraw_chart()
        except tk.TclError:
            pass

    def _on_corridor_helper_changed(self) -> None:
        self._active_curve.wait_for_target = bool(self.var_wait_for_target.get())
        self._curve_dirty = True

    def _on_pickup_changed(self) -> None:
        enabled = self.var_pickup_enabled.get()
        state = "normal" if enabled else "disabled"
        self.sb_pickup_start.configure(state=state)
        self.sb_pickup_end.configure(state=state)
        self.sb_pickup_max.configure(state=state)
        if not enabled:
            self._active_curve.pickup_start_s = None
            self._active_curve.pickup_end_s = None
        else:
            try:
                self._active_curve.pickup_start_s = int(self.var_pickup_start.get())
                self._active_curve.pickup_end_s = int(self.var_pickup_end.get())
                self._active_curve.pickup_max_hold_s = max(5, int(self.var_pickup_max.get()))
            except tk.TclError:
                return
        self._curve_dirty = True
        self._redraw_chart()

    def _sync_curve_params_from_ui(self) -> None:
        self._active_curve.name = self.var_curve_name.get().strip() or "Unbenannt"
        self._active_curve.hysteresis_c = float(self.var_curve_hyst.get())
        self._active_curve.corridor_c = float(self.var_curve_corridor.get())
        self._active_curve.preheat_start_temp_c = max(0.0, float(self.var_curve_preheat.get()))
        self._active_curve.wait_for_target = bool(self.var_wait_for_target.get())
        if self.var_pickup_enabled.get():
            self._active_curve.pickup_start_s = int(self.var_pickup_start.get())
            self._active_curve.pickup_end_s = int(self.var_pickup_end.get())
            self._active_curve.pickup_max_hold_s = max(5, int(self.var_pickup_max.get()))
        else:
            self._active_curve.pickup_start_s = None
            self._active_curve.pickup_end_s = None
        sel = self.tree_curve.selection()
        if sel:
            try:
                idx = int(sel[0])
                if 0 <= idx < len(self._active_curve.segments):
                    self._active_curve.segments[idx] = self._read_segment_inputs()
            except ValueError:
                pass

    def _on_profile_selected(self, _event=None) -> None:
        target_name = self.var_preset.get()
        if self.controller.running:
            self.var_preset.set(self._current_profile_selection)
            return
        if target_name == self._current_profile_selection:
            return
        if self._curve_dirty:
            ans = messagebox.askyesnocancel(
                self._t("unsaved_title"),
                self._t("unsaved_msg", name=self._active_curve.name),
            )
            if ans is None:
                self.var_preset.set(self._current_profile_selection)
                return
            if ans is True:
                self._on_save_appdata_profile()
                self.var_preset.set(target_name)
        self._on_load_preset()

    def _on_new_curve(self) -> None:
        if self.controller.running:
            return
        if self._curve_dirty:
            ans = messagebox.askyesnocancel(
                self._t("unsaved_title"),
                self._t("unsaved_msg", name=self._active_curve.name),
            )
            if ans is None:
                return
            if ans is True:
                self._on_save_appdata_profile()
        self._active_curve = CurveProfile(
            name="Neues Bauteil-Profil",
            hysteresis_c=2.0,
            corridor_c=5.0,
            segments=[
                CurveSegment("Preheat", duration_s=60, target_temp_c=120.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
            ],
        )
        self._curve_dirty = False
        self._refresh_curve_table()

    def _on_save_appdata_profile(self) -> None:
        try:
            self._sync_curve_params_from_ui()
            target_path = get_profiles_dir() / f"{_safe_filename(self._active_curve.name)}.json"
            self._active_curve.to_json_file(target_path)
            self._curve_dirty = False
            self._refresh_saved_profiles()
            self.var_preset.set(self._active_curve.name)
            self._current_profile_selection = self._active_curve.name
            self._append_log(f"Profil gespeichert: {target_path}")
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
        self.var_seg_pickup.set(seg.pickup)
        self._redraw_chart()

    def _on_seg_pickup_toggled(self) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        if not (0 <= idx < len(self._active_curve.segments)):
            return
        seg = self._active_curve.segments[idx]
        seg.pickup = False if seg.fan_on else bool(self.var_seg_pickup.get())
        self.var_seg_pickup.set(seg.pickup)
        self._curve_dirty = True
        self._refresh_curve_table()
        self.tree_curve.selection_set(str(idx))
        self._redraw_chart()

    def _read_segment_inputs(self) -> CurveSegment:
        fan_on = bool(self.var_seg_fan.get())
        lh = LH_OFF if fan_on else LH_LABEL_TO_ID[self.var_seg_lh.get()]
        uh = UH_OFF if fan_on else UH_LABEL_TO_ID[self.var_seg_uh.get()]
        return CurveSegment(
            name=self.var_seg_name.get().strip() or "Phase",
            duration_s=max(5, int(self.var_seg_dur.get())),
            target_temp_c=float(self.var_seg_temp.get()),
            lh_max_level=lh,
            uh_max_level=uh,
            fan_on=fan_on,
            pickup=(False if fan_on else bool(self.var_seg_pickup.get())),
        )

    def _on_add_segment(self) -> None:
        self._active_curve.segments.append(self._read_segment_inputs())
        self._curve_dirty = True
        self._refresh_curve_table()

    def _on_update_segment(self) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        self._active_curve.segments[idx] = self._read_segment_inputs()
        self._curve_dirty = True
        self._refresh_curve_table()
        self.tree_curve.selection_set(str(idx))

    def _on_delete_segment(self) -> None:
        sel = self.tree_curve.selection()
        if not sel:
            return
        idx = int(sel[0])
        del self._active_curve.segments[idx]
        self._curve_dirty = True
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
            self._curve_dirty = True
            self._refresh_curve_table()
            self.tree_curve.selection_set(str(new_idx))

    def _on_load_preset(self) -> None:
        name = self.var_preset.get()
        for pname, ppath in self._saved_profiles:
            if pname == name:
                try:
                    self._active_curve = CurveProfile.from_json_file(ppath)
                    self._curve_dirty = False
                    self._current_profile_selection = name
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
                pickup_start_s=src.pickup_start_s,
                pickup_end_s=src.pickup_end_s,
                pickup_max_hold_s=src.pickup_max_hold_s,
                preheat_start_temp_c=src.preheat_start_temp_c,
                wait_for_target=src.wait_for_target,
                segments=[CurveSegment(**vars(s)) for s in src.segments],
            )
            self._curve_dirty = False
            self._current_profile_selection = name
            self._refresh_curve_table()
            self._append_log(f"Vorlage geladen: {name}")

    def _on_open_curve_json(self) -> None:
        if self.controller.running:
            return
        path = filedialog.askopenfilename(
            initialdir=str(get_profiles_dir()),
            filetypes=[("JSON Profile", "*.json"), ("Alle Dateien", "*.*")],
        )
        if not path:
            return
        try:
            self._active_curve = CurveProfile.from_json_file(path)
            self._curve_dirty = False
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
            self._sync_curve_params_from_ui()
            self._active_curve.to_json_file(path)
            self._curve_dirty = False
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

    def _capture_canvas_windows(self, save_path: Optional[str] = None, copy_clipboard: bool = False) -> None:
        """Capture the chart canvas directly via Win32 PrintWindow to PNG and/or clipboard."""
        self.update()
        hwnd = self.canvas.winfo_id()
        w, h, stride, bmi_header, raw_bgr = _capture_hwnd_dib(hwnd)

        if save_path:
            png_bytes = _encode_png_from_bgr_dib(w, h, stride, raw_bgr)
            Path(save_path).write_bytes(png_bytes)

        if copy_clipboard:
            _copy_dib_to_clipboard(hwnd, bmi_header + raw_bgr)

    def _on_save_chart_png(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".png",
            initialfile=f"jovy_kurve_{dt.datetime.now():%Y%m%d_%H%M%S}.png",
            filetypes=[("PNG Bild", "*.png")],
        )
        if not path:
            return
        try:
            self._capture_canvas_windows(save_path=path)
            self._append_log(f"Grafik gespeichert: {path}")
        except Exception as exc:
            messagebox.showerror("Fehler", str(exc))

    def _on_copy_chart(self) -> None:
        try:
            self._capture_canvas_windows(copy_clipboard=True)
            self._append_log("Grafik in die Zwischenablage kopiert.")
        except Exception as exc:
            messagebox.showerror("Fehler", str(exc))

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

        is_curve_editor_modeling = (not self.controller.running) and (
            self.notebook.index(self.notebook.select()) == 1
        )
        show_curve_overlay = (self.controller.running and self.controller.mode == "CURVE") or is_curve_editor_modeling

        active_idx = -1
        if (
            self.controller.running
            and not self.controller._preheating_to_start
            and self.controller.mode == "CURVE"
            and self._active_curve.segments
        ):
            if self.controller._pickup_hold_active and self._active_curve.pickup_start_s is not None:
                elapsed_for_phase = float(self._active_curve.pickup_start_s)
            else:
                elapsed_for_phase = max(0.0, time.time() - self.controller.start_time)
            _, active_idx, _, _ = self._active_curve.setpoint_at(
                elapsed_for_phase, self.controller._initial_temp_c
            )
        elif is_curve_editor_modeling and self._active_curve.segments:
            sel = self.tree_curve.selection()
            if sel:
                try:
                    active_idx = int(sel[0])
                except ValueError:
                    active_idx = -1

        # Background highlights (Pickup phases & selected/active phase, then explicit pickup corridor)
        if show_curve_overlay and self._active_curve.segments:
            acc_t = 0.0
            for idx, seg in enumerate(self._active_curve.segments):
                dur = max(1, seg.duration_s)
                x1 = max(float(pad_l), min(float(pad_l + pw), tx(acc_t)))
                x2 = max(float(pad_l), min(float(pad_l + pw), tx(acc_t + dur)))
                is_active = idx == active_idx
                if x2 > x1:
                    if seg.pickup and is_active:
                        c.create_rectangle(x1, pad_t, x2, pad_t + ph, fill="#b2dfdb", outline="")
                    elif seg.pickup:
                        c.create_rectangle(x1, pad_t, x2, pad_t + ph, fill="#e0f2f1", outline="")
                    elif is_active:
                        c.create_rectangle(x1, pad_t, x2, pad_t + ph, fill="#fff8e1", outline="")
                acc_t += dur

        if show_curve_overlay:
            p_start = self._active_curve.pickup_start_s
            p_end = self._active_curve.pickup_end_s
            if p_start is not None and p_end is not None and p_end > p_start:
                x1 = max(float(pad_l), min(float(pad_l + pw), tx(float(p_start))))
                x2 = max(float(pad_l), min(float(pad_l + pw), tx(float(p_end))))
                if x2 > x1:
                    c.create_rectangle(x1, pad_t, x2, pad_t + ph, fill="#e8f5e9", outline="")
                    c.create_line(x1, pad_t, x1, pad_t + ph, fill="#2e7d32", width=1.5, dash=(4, 3))
                    c.create_line(x2, pad_t, x2, pad_t + ph, fill="#2e7d32", width=1.5, dash=(4, 3))
                    c.create_text(
                        (x1 + x2) / 2.0,
                        pad_t + ph - 6,
                        text=f"{self._t('pickup_band_lbl')}\n({p_start}–{p_end}s)",
                        anchor="s",
                        justify="center",
                        font=("Segoe UI", 8, "bold"),
                        fill="#1b5e20",
                    )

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

        # Phase divider lines & top titles
        if show_curve_overlay and self._active_curve.segments:
            acc_t = 0.0
            for idx, seg in enumerate(self._active_curve.segments):
                dur = max(1, seg.duration_s)
                x1 = max(float(pad_l), min(float(pad_l + pw), tx(acc_t)))
                x2 = max(float(pad_l), min(float(pad_l + pw), tx(acc_t + dur)))
                if x2 > float(pad_l) and x2 < float(pad_l + pw):
                    c.create_line(x2, pad_t, x2, pad_t + ph, fill="#9e9e9e", width=1, dash=(3, 4))
                span_px = x2 - x1
                if span_px >= 24:
                    max_chars = max(3, int((span_px - 6) / 6))
                    label = seg.name if len(seg.name) <= max_chars else seg.name[: max_chars - 1] + "…"
                    is_active = idx == active_idx
                    c.create_text(
                        (x1 + x2) / 2.0,
                        pad_t + 4,
                        text=label,
                        anchor="n",
                        font=("Segoe UI", 8, "bold" if (is_active or seg.pickup) else "normal"),
                        fill="#e65100" if is_active else ("#00695c" if seg.pickup else "#555555"),
                    )
                if seg.pickup and span_px >= 10:
                    cx = (x1 + x2) / 2.0
                    cy = pad_t + 26
                    # Drawn vacuum pickup icon (suction cup + upward arrow)
                    c.create_line(cx, cy + 5, cx, cy - 6, fill="#00695c", width=2, arrow=tk.FIRST)
                    c.create_polygon(cx - 6, cy + 10, cx + 6, cy + 10, cx + 3, cy + 6, cx - 3, cy + 6, fill="#00695c", outline="")
                acc_t += dur

        # Axes border
        c.create_rectangle(pad_l, pad_t, pad_l + pw, pad_t + ph, outline="#888888")

        # Preview planned curve & corridor when Curve Editor tab is active or curve is running
        if show_curve_overlay:
            if self._active_curve.segments:
                if is_curve_editor_modeling:
                    start_t = 25.0
                elif self.controller._preheating_to_start:
                    start_t = self._active_curve.preheat_start_temp_c
                else:
                    start_t = self.controller._initial_temp_c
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

        # Recorded target line & corridor (for simple mode / non-curve-overlay runs)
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

        if len(target_pts) >= 4 and not show_curve_overlay:
            if simple_corr > 0:
                c.create_polygon(*(upper_simple + lower_simple_rev), fill="#e3f2fd", outline="")
            c.create_line(*target_pts, fill="#1f77b4", width=2, dash=(4, 4))
        if len(actual_pts) >= 4:
            c.create_line(*actual_pts, fill="#d62728", width=2.5)

        if self.controller.running and self.controller.mode == "CURVE" and self.controller._preheating_to_start:
            target_start = (
                self.controller.curve_profile.preheat_start_temp_c
                if self.controller.curve_profile is not None
                else self._active_curve.preheat_start_temp_c
            )
            cur_temp_str = (
                f"{float(self._last_status.temp_c):.0f}° C"
                if self._last_status is not None and self._last_status.temp_c is not None
                else "---"
            )
            c.create_rectangle(pad_l, pad_t, pad_l + pw, pad_t + ph, fill="#ffffff", stipple="gray50", outline="")
            cx = pad_l + pw / 2.0
            cy = pad_t + ph / 2.0
            box = c.create_rectangle(0, 0, 0, 0, fill="#fff8e1", outline="#ef6c00", width=2)
            t1 = c.create_text(
                cx,
                cy - 12,
                text=f"Preheat started until start temperature '{target_start:.0f}° C' reached...",
                anchor="center",
                font=("Segoe UI", 10, "bold"),
                fill="#bf360c",
            )
            t2 = c.create_text(
                cx,
                cy + 12,
                text=f"Current temperature: {cur_temp_str}",
                anchor="center",
                font=("Segoe UI", 10),
                fill="#333333",
            )
            b1 = c.bbox(t1)
            b2 = c.bbox(t2)
            if b1 and b2:
                c.coords(
                    box,
                    min(b1[0], b2[0]) - 18,
                    min(b1[1], b2[1]) - 12,
                    max(b1[2], b2[2]) + 18,
                    max(b1[3], b2[3]) + 12,
                )
        elif (
            self.controller.running
            and self.controller.mode == "CURVE"
            and self.controller._waiting_for_corridor
        ):
            blink_on = (int(time.time() * 2) % 2) == 0
            if blink_on:
                cur_temp_str = (
                    f"{float(self._last_status.temp_c):.0f}° C"
                    if self._last_status is not None and self._last_status.temp_c is not None
                    else "---"
                )
                tgt = self.controller.current_target_c
                prof = self.controller.curve_profile
                tol = (prof.corridor_c if prof.corridor_c > 0 else prof.hysteresis_c) if prof else 5.0
                tgt_info = (
                    self._t("corridor_wait_info", cur=cur_temp_str, min_tgt=tgt - tol, tgt=tgt)
                    if tgt is not None
                    else self._t("corridor_wait_info_notgt", cur=cur_temp_str)
                )
                cx = pad_l + pw / 2.0
                cy = pad_t + 44.0
                box = c.create_rectangle(0, 0, 0, 0, fill="#ffebee", outline="#d32f2f", width=2)
                t1 = c.create_text(
                    cx,
                    cy - 10,
                    text=self._t("corridor_wait_title"),
                    anchor="center",
                    font=("Segoe UI", 10, "bold"),
                    fill="#b71c1c",
                )
                t2 = c.create_text(
                    cx,
                    cy + 10,
                    text=tgt_info,
                    anchor="center",
                    font=("Segoe UI", 9),
                    fill="#333333",
                )
                b1 = c.bbox(t1)
                b2 = c.bbox(t2)
                if b1 and b2:
                    c.coords(
                        box,
                        min(b1[0], b2[0]) - 16,
                        min(b1[1], b2[1]) - 10,
                        max(b1[2], b2[2]) + 16,
                        max(b1[3], b2[3]) + 10,
                    )

    def _on_close(self) -> None:
        self._set_running_ui(self.controller.running)
        if self.controller.running:
            if not messagebox.askyesno("Beenden?", "Es läuft noch ein Heizprogramm. Heizer ausschalten und beenden?"):
                return
            self.controller.stop("Anwendung beendet")
        self._disconnect()
        self.destroy()
