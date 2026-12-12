"""Control loop, soft-PID/hysteresis regulation, and curve execution for Jovy RE-7500."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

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
)


@dataclass
class SimpleProgramConfig:
    """Configuration for simple single/dual-heater temperature programs."""

    heater_mode: str = "LH_ONLY"  # "LH_ONLY", "UH_ONLY", "BOTH"
    lh_max_level: int = LH_REFLOW
    uh_max_level: int = UH_REFLOW
    target_temp_c: float = 120.0
    hold_seconds: int = 0  # 0 = unbegrenzt halten bis Stopp
    hysteresis_c: float = 2.0
    cooldown_fan: bool = False


@dataclass
class CurveSegment:
    """One segment of a multi-stage temperature curve."""

    name: str
    duration_s: int
    target_temp_c: float
    lh_max_level: int = LH_REFLOW
    uh_max_level: int = UH_OFF
    fan_on: bool = False
    pickup: bool = False


@dataclass
class CurveProfile:
    """Named multi-segment temperature profile."""

    name: str
    hysteresis_c: float = 2.0
    corridor_c: float = 5.0
    pickup_start_s: Optional[int] = None
    pickup_end_s: Optional[int] = None
    pickup_max_hold_s: int = 30
    preheat_start_temp_c: float = 50.0
    wait_for_target: bool = True
    segments: list[CurveSegment] = field(default_factory=list)

    def total_duration_s(self) -> int:
        return sum(max(1, s.duration_s) for s in self.segments)

    def effective_pickup_window(self) -> tuple[Optional[int], Optional[int]]:
        """Return (start_s, end_s) from explicit corridor or first pickup-marked phase."""
        if (
            self.pickup_start_s is not None
            and self.pickup_end_s is not None
            and self.pickup_end_s > self.pickup_start_s
        ):
            return self.pickup_start_s, self.pickup_end_s
        acc = 0
        for seg in self.segments:
            dur = max(1, seg.duration_s)
            if seg.pickup:
                return acc, acc + dur
            acc += dur
        return None, None

    def setpoint_at(self, elapsed_s: float, initial_temp_c: float) -> tuple[Optional[CurveSegment], int, float, float]:
        """Return (current_segment, seg_index, seg_elapsed_s, target_temp_c) at elapsed_s."""
        if not self.segments:
            return None, -1, 0.0, initial_temp_c

        t = 0.0
        prev_target = initial_temp_c
        for idx, seg in enumerate(self.segments):
            dur = max(1, seg.duration_s)
            if elapsed_s <= t + dur or idx == len(self.segments) - 1:
                seg_elapsed = max(0.0, min(float(dur), elapsed_s - t))
                frac = seg_elapsed / float(dur)
                target = prev_target + (seg.target_temp_c - prev_target) * frac
                return seg, idx, seg_elapsed, target
            t += dur
            prev_target = seg.target_temp_c

        last = self.segments[-1]
        return last, len(self.segments) - 1, float(last.duration_s), last.target_temp_c

    def to_json_file(self, path: str | Path) -> None:
        data = {
            "name": self.name,
            "hysteresis_c": self.hysteresis_c,
            "corridor_c": self.corridor_c,
            "pickup_start_s": self.pickup_start_s,
            "pickup_end_s": self.pickup_end_s,
            "pickup_max_hold_s": self.pickup_max_hold_s,
            "preheat_start_temp_c": self.preheat_start_temp_c,
            "wait_for_target": self.wait_for_target,
            "segments": [asdict(s) for s in self.segments],
        }
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def from_json_file(cls, path: str | Path) -> "CurveProfile":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        segs = [CurveSegment(**s) for s in raw.get("segments", [])]
        p_start = raw.get("pickup_start_s")
        p_end = raw.get("pickup_end_s")
        return cls(
            name=raw.get("name", "Unbenannt"),
            hysteresis_c=float(raw.get("hysteresis_c", 2.0)),
            corridor_c=float(raw.get("corridor_c", 5.0)),
            pickup_start_s=int(p_start) if p_start is not None else None,
            pickup_end_s=int(p_end) if p_end is not None else None,
            pickup_max_hold_s=max(5, int(raw.get("pickup_max_hold_s", 30))),
            preheat_start_temp_c=float(raw.get("preheat_start_temp_c", 50.0)),
            wait_for_target=bool(raw.get("wait_for_target", True)),
            segments=segs,
        )


def get_appdata_dir() -> Path:
    """Return %APPDATA%/JovyRE7500Control and ensure it exists."""
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    d = Path(base) / "JovyRE7500Control"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_profiles_dir() -> Path:
    d = get_appdata_dir() / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_logs_dir() -> Path:
    d = get_appdata_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_filename(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in ("-", "_", " ") else "_" for c in name)
    return keep.strip().replace(" ", "_") or "profil"


def ensure_default_profiles() -> Path:
    """Write built-in presets into %APPDATA%/JovyRE7500Control/profiles if folder is empty."""
    pdir = get_profiles_dir()
    if not any(pdir.glob("*.json")):
        for name, prof in get_builtin_presets().items():
            prof.to_json_file(pdir / f"{_safe_filename(name)}.json")
    return pdir


def list_saved_profiles() -> list[tuple[str, Path]]:
    """Return sorted list of (profile_name, json_path) from %APPDATA% profiles dir."""
    pdir = ensure_default_profiles()
    items: list[tuple[str, Path]] = []
    for fp in sorted(pdir.glob("*.json")):
        try:
            prof = CurveProfile.from_json_file(fp)
            items.append((prof.name, fp))
        except Exception:
            items.append((fp.stem, fp))
    return items


def get_builtin_presets() -> dict[str, CurveProfile]:
    """Return useful built-in rework/preheat curve presets."""
    return {
        "Pre-Profile 60°C (Nur Unterhitze)": CurveProfile(
            name="Pre-Profile 60°C (Nur Unterhitze)",
            hysteresis_c=2.0,
            preheat_start_temp_c=0.0,
            segments=[
                CurveSegment("Vorwärmen bis 60°C", duration_s=90, target_temp_c=60.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
                CurveSegment("Halten 60°C", duration_s=30, target_temp_c=60.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_OFF),
            ],
        ),
        "Bleifrei Reflow (SnAgCu ~225°C)": CurveProfile(
            name="Bleifrei Reflow (SnAgCu ~225°C)",
            hysteresis_c=2.0,
            pickup_start_s=275,
            pickup_end_s=290,
            segments=[
                CurveSegment("Preheat (Rampe)", duration_s=120, target_temp_c=130.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Soak (Aktivierung)", duration_s=80, target_temp_c=175.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Reflow (Peak)", duration_s=75, target_temp_c=225.0, lh_max_level=LH_REFLOW, uh_max_level=UH_FAST_REFLOW),
                CurveSegment("Peak Halten", duration_s=15, target_temp_c=225.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW, pickup=True),
                CurveSegment("Abkühlen (Park Mode)", duration_s=90, target_temp_c=60.0, lh_max_level=LH_OFF, uh_max_level=UH_OFF, fan_on=True),
            ],
        ),
        "Verbleit Reflow (SnPb ~200°C)": CurveProfile(
            name="Verbleit Reflow (SnPb ~200°C)",
            hysteresis_c=2.0,
            pickup_start_s=225,
            pickup_end_s=240,
            segments=[
                CurveSegment("Preheat (Rampe)", duration_s=100, target_temp_c=120.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Soak", duration_s=60, target_temp_c=155.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Reflow (Peak)", duration_s=65, target_temp_c=200.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Peak Halten", duration_s=15, target_temp_c=200.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_REFLOW, pickup=True),
                CurveSegment("Abkühlen (Park Mode)", duration_s=90, target_temp_c=60.0, lh_max_level=LH_OFF, uh_max_level=UH_OFF, fan_on=True),
            ],
        ),
    }


@dataclass
class TelemetrySample:
    """Single logged sample for plotting and CSV export."""

    elapsed_s: float
    temp_c: Optional[int]
    target_temp_c: Optional[float]
    lh_status: int
    uh_status: int
    machine_mode: int
    fan_on: bool
    phase_name: str


class ProgramController:
    """Executes simple or curve programs on top of JovyStation."""

    PLAUS_MIN_RISE_C: float = 3.0
    PLAUS_WARN_SECONDS: float = 60.0
    PLAUS_ABORT_SECONDS: float = 120.0
    CORRIDOR_RESUME_DELAY_S: float = 5.0

    def __init__(
        self,
        station: JovyStation,
        log_cb: Callable[[str], None],
        safety_max_temp_c: float = 260.0,
        pickup_cb: Optional[Callable[[float, int], None]] = None,
        pickup_close_cb: Optional[Callable[[], None]] = None,
        tc_plaus_cb: Optional[Callable[[str, float, float, int], None]] = None,
    ) -> None:
        self.station = station
        self.log = log_cb
        self.safety_max_temp_c = safety_max_temp_c
        self.pickup_cb = pickup_cb
        self.pickup_close_cb = pickup_close_cb
        self.tc_plaus_cb = tc_plaus_cb

        self.mode: str = "IDLE"  # "IDLE", "SIMPLE", "CURVE"
        self.running: bool = False
        self.start_time: float = 0.0
        self.simple_cfg: Optional[SimpleProgramConfig] = None
        self.curve_profile: Optional[CurveProfile] = None

        self._initial_temp_c: float = 25.0
        self._hold_started_at: Optional[float] = None
        self._cooling_stage: bool = False
        self._heating_active: bool = True
        self._last_park_warn_ts: float = 0.0
        self._pickup_hold_active: bool = False
        self._pickup_prompt_done: bool = False
        self._preheating_to_start: bool = False
        self._curve_elapsed_s: float = 0.0
        self._last_curve_step_ts: Optional[float] = None
        self._waiting_for_target_logged_idx: Optional[int] = None
        self._waiting_for_corridor: bool = False
        self._corridor_resume_at: Optional[float] = None
        self._pickup_hold_started_at: float = 0.0
        self._pickup_hold_temp_c: float = 0.0
        self._pickup_hold_lh: int = LH_REFLOW
        self._pickup_hold_uh: int = UH_REFLOW
        self._plaus_verified: bool = False
        self._plaus_ignored: bool = False
        self._plaus_warned: bool = False
        self._plaus_base_temp_c: Optional[float] = None
        self._plaus_heat_elapsed_s: float = 0.0
        self._plaus_last_ts: Optional[float] = None
        self._plaus_heaters_wanted: bool = False
        self.current_target_c: Optional[float] = None
        self.current_phase_name: str = "Bereit"

    def _reset_plausibility(self) -> None:
        self._plaus_verified = False
        self._plaus_ignored = False
        self._plaus_warned = False
        self._plaus_base_temp_c = None
        self._plaus_heat_elapsed_s = 0.0
        self._plaus_last_ts = None
        self._plaus_heaters_wanted = False

    def ignore_tc_plausibility_warning(self) -> None:
        """Allow the current run to continue without further T/C plausibility aborts."""
        self._plaus_ignored = True
        self.log("Thermoelement-Plausibilitätswarnung vom Benutzer ignoriert – Programm läuft weiter.")

    def start_simple(self, cfg: SimpleProgramConfig, current_status: JovyStatus) -> None:
        if current_status.temp_c is None:
            raise RuntimeError("Thermoelement nicht angeschlossen (TC N.C)!")
        if cfg.heater_mode in ("UH_ONLY", "BOTH") and current_status.machine_mode != MODE_NORMAL:
            raise RuntimeError(
                "Für Oberhitze muss der Heizarm über dem Board stehen (NORMAL MODE)."
            )
        self.mode = "SIMPLE"
        self.simple_cfg = cfg
        self.curve_profile = None
        self.running = True
        self.start_time = time.time()
        self._initial_temp_c = float(current_status.temp_c)
        self._hold_started_at = None
        self._cooling_stage = False
        self._heating_active = True
        self._pickup_hold_active = False
        self._pickup_prompt_done = False
        self._preheating_to_start = False
        self._waiting_for_corridor = False
        self._corridor_resume_at = None
        self._reset_plausibility()
        self.current_target_c = cfg.target_temp_c
        self.current_phase_name = f"Einfach ({cfg.heater_mode} → {cfg.target_temp_c:.0f}°C)"
        self.log(f"Start: {self.current_phase_name}")

    def start_curve(self, profile: CurveProfile, current_status: JovyStatus) -> None:
        if not profile.segments:
            raise RuntimeError("Das Kurvenprofil enthält keine Segmente.")
        if current_status.temp_c is None:
            raise RuntimeError("Thermoelement nicht angeschlossen (TC N.C)!")
        self.mode = "CURVE"
        self.curve_profile = profile
        self.simple_cfg = None
        self.running = True
        self.start_time = time.time()
        self._initial_temp_c = float(current_status.temp_c)
        self._hold_started_at = None
        self._cooling_stage = False
        self._heating_active = True
        self._pickup_hold_active = False
        self._pickup_prompt_done = False
        self._curve_elapsed_s = 0.0
        self._last_curve_step_ts = self.start_time
        self._waiting_for_target_logged_idx = None
        self._waiting_for_corridor = False
        self._corridor_resume_at = None
        self._reset_plausibility()
        if profile.preheat_start_temp_c > 0 and self._initial_temp_c < profile.preheat_start_temp_c:
            self._preheating_to_start = True
            self.current_target_c = profile.preheat_start_temp_c
            self.current_phase_name = f"Vorwärmen auf {profile.preheat_start_temp_c:.0f}°C"
            self.log(
                f"Start Kurve: '{profile.name}' – wärme zuerst mit Unterhitze auf "
                f"{profile.preheat_start_temp_c:.0f}°C vor (aktuell {self._initial_temp_c:.0f}°C)..."
            )
        else:
            self._preheating_to_start = False
            self.current_target_c = self._initial_temp_c
            self.current_phase_name = profile.segments[0].name
            self.log(f"Start Kurve: '{profile.name}' ({profile.total_duration_s()} s)")

    def stop(self, reason: str = "Manuell gestoppt", cool_fan_if_park: bool = False) -> None:
        was_running = self.running
        was_pickup = self._pickup_hold_active
        self.running = False
        self.mode = "IDLE"
        self._pickup_hold_active = False
        self._preheating_to_start = False
        self._waiting_for_corridor = False
        self._corridor_resume_at = None
        self.current_target_c = None
        self.current_phase_name = "Gestoppt"
        if was_pickup and self.pickup_close_cb:
            self.pickup_close_cb()
        self.station.emergency_stop(cool_fan_if_park=cool_fan_if_park)
        if was_running:
            self.log(f"Programm beendet: {reason}")

    def confirm_pickup(self) -> None:
        """User confirmed chip is floating/lifted: end hold and start cooling phase."""
        if not self.running or not self._pickup_hold_active:
            return
        self._pickup_hold_active = False
        self.log("Chip-Abheben bestätigt – starte Abkühlphase.")
        self._jump_to_cooling_or_stop(None, time.time())

    def restart_pickup_hold(self) -> int:
        """Reset the pickup hold countdown timer back to pickup_max_hold_s."""
        if not self.running or not self._pickup_hold_active or self.curve_profile is None:
            return 0
        self._pickup_hold_started_at = time.time()
        max_s = max(5, int(self.curve_profile.pickup_max_hold_s))
        self.log(f"Abhebe-Timer neu gestartet ({max_s} s).")
        return max_s

    def pickup_remaining_s(self) -> Optional[int]:
        """Return remaining seconds in pickup hold, or None if not holding."""
        if not self._pickup_hold_active or self.curve_profile is None:
            return None
        rem = self.curve_profile.pickup_max_hold_s - (time.time() - self._pickup_hold_started_at)
        return max(0, int(round(rem)))

    def _jump_to_cooling_or_stop(self, status: Optional[JovyStatus], now: float) -> None:
        prof = self.curve_profile
        if prof is not None:
            acc = 0.0
            for seg in prof.segments:
                if seg.fan_on:
                    self.start_time = now - acc
                    self._curve_elapsed_s = acc
                    self._last_curve_step_ts = now
                    self._waiting_for_target_logged_idx = None
                    self._waiting_for_corridor = False
                    self._corridor_resume_at = None
                    if status is not None:
                        self._apply_heaters(status, LH_OFF, UH_OFF)
                    return
                acc += max(1, seg.duration_s)
        self.stop("Chip abgehoben – Abkühlung (kein Kühlsegment im Profil).", cool_fan_if_park=True)

    def step(self, status: JovyStatus) -> Optional[str]:
        """Run one control tick. Returns alert string if a safety stop occurred."""
        # Global safety check even when idle if heaters are somehow on
        if status.temp_c is None:
            if self.running or status.lh_status > LH_OFF or status.uh_status > UH_OFF:
                self.stop("SICHERHEITS-STOPP: Thermoelement abgefallen (TC N.C)!")
                return "SICHERHEITS-STOPP: Thermoelement nicht angeschlossen (TC N.C)!"
            return None

        if status.temp_c >= self.safety_max_temp_c:
            if self.running or status.lh_status > LH_OFF or status.uh_status > UH_OFF:
                msg = f"SICHERHEITS-STOPP: Übertemperatur ({status.temp_c}°C >= {self.safety_max_temp_c:.0f}°C)!"
                self.stop(msg, cool_fan_if_park=True)
                try:
                    self.station.buzzer()
                except Exception:
                    pass
                return msg

        if not self.running:
            return None

        now = time.time()
        if self.mode == "SIMPLE" and self.simple_cfg is not None:
            self._step_simple(status, now)
        elif self.mode == "CURVE" and self.curve_profile is not None:
            self._step_curve(status, now)
        if self.running and not self._preheating_to_start:
            self._check_tc_plausibility(status, now)
        return None

    def _check_tc_plausibility(self, status: JovyStatus, now: float) -> None:
        if (
            self._plaus_verified
            or self._plaus_ignored
            or not self.running
            or status.temp_c is None
            or self._waiting_for_corridor
        ):
            self._plaus_last_ts = now
            return
        heating = self._plaus_heaters_wanted or status.lh_status > LH_OFF or status.uh_status > UH_OFF
        if not heating:
            self._plaus_last_ts = now
            return

        temp = float(status.temp_c)
        if self._plaus_base_temp_c is None:
            self._plaus_base_temp_c = temp
            self._plaus_last_ts = now
            return

        dt = max(0.0, now - (self._plaus_last_ts if self._plaus_last_ts is not None else now))
        self._plaus_last_ts = now
        self._plaus_heat_elapsed_s += dt
        rise = temp - self._plaus_base_temp_c

        if rise >= self.PLAUS_MIN_RISE_C:
            self._plaus_verified = True
            return

        if not self._plaus_warned and self._plaus_heat_elapsed_s >= self.PLAUS_WARN_SECONDS:
            self._plaus_warned = True
            self.log(
                f"WARNUNG: Thermoelement-Plausibilität – nach {self._plaus_heat_elapsed_s:.0f} s "
                f"Heizen nur +{rise:.1f}°C Anstieg (nicht angelegt?)."
            )
            try:
                self.station.buzzer()
            except Exception:
                pass
            if self.tc_plaus_cb:
                self.tc_plaus_cb("warn", temp, rise, int(self._plaus_heat_elapsed_s))
        elif self._plaus_heat_elapsed_s >= self.PLAUS_ABORT_SECONDS:
            msg = (
                f"Thermoelement-Plausibilität: nach {self._plaus_heat_elapsed_s:.0f} s Heizen "
                f"nur +{rise:.1f}°C Anstieg – Programm abgebrochen!"
            )
            try:
                self.station.buzzer()
            except Exception:
                pass
            self.stop(msg, cool_fan_if_park=True)
            if self.tc_plaus_cb:
                self.tc_plaus_cb("abort", temp, rise, int(self._plaus_heat_elapsed_s))

    def _apply_heaters(self, status: JovyStatus, want_lh: int, want_uh: int) -> None:
        self._plaus_heaters_wanted = want_lh > LH_OFF or (
            want_uh > UH_OFF and status.machine_mode == MODE_NORMAL
        )
        if status.lh_status != want_lh:
            new_st = self.station.set_lh_level(want_lh)
            if new_st.lh_status != want_lh:
                self.log(f"Warnung: LOWER konnte nicht auf {LH_NAMES.get(want_lh)} geschaltet werden (ist {new_st.lh_name}).")
        if want_uh > UH_OFF and status.machine_mode != MODE_NORMAL:
            now = time.time()
            if now - self._last_park_warn_ts > 5.0:
                self._last_park_warn_ts = now
                self.log("Hinweis: Arm ist im PARK MODE – Oberhitze wartet auf NORMAL MODE.")
            if status.uh_status != UH_OFF:
                self.station.set_uh_level(UH_OFF)
        elif status.uh_status != want_uh:
            new_st = self.station.set_uh_level(want_uh)
            if new_st.uh_status != want_uh:
                self.log(f"Warnung: UPPER konnte nicht auf {UH_NAMES.get(want_uh)} geschaltet werden (ist {new_st.uh_name}).")

    def _step_simple(self, status: JovyStatus, now: float) -> None:
        cfg = self.simple_cfg
        assert cfg is not None
        temp = float(status.temp_c)

        if self._cooling_stage:
            self.current_target_c = 60.0
            self.current_phase_name = "Abkühlen (<60°C)"
            self._apply_heaters(status, LH_OFF, UH_OFF)
            if status.machine_mode == MODE_PARK and not status.fan_on:
                self.station.set_fan(True)
            if temp <= 60.0:
                if status.machine_mode == MODE_PARK and status.fan_on:
                    self.station.set_fan(False)
                try:
                    self.station.buzzer()
                except Exception:
                    pass
                self.stop("Abkühlung abgeschlossen (<= 60°C).")
            return

        # Check hold timer
        if self._hold_started_at is None and temp >= (cfg.target_temp_c - cfg.hysteresis_c):
            self._hold_started_at = now
            self.log(f"Zieltemperatur {cfg.target_temp_c:.0f}°C erreicht – Haltephase gestartet.")
            try:
                self.station.buzzer()
            except Exception:
                pass

        if self._hold_started_at is not None and cfg.hold_seconds > 0:
            held = now - self._hold_started_at
            rem = max(0, int(cfg.hold_seconds - held))
            self.current_phase_name = f"Halten {cfg.target_temp_c:.0f}°C (noch {rem}s)"
            if held >= cfg.hold_seconds:
                if cfg.cooldown_fan:
                    self._cooling_stage = True
                    self.log("Haltezeit abgelaufen – starte Abkühlung.")
                    return
                try:
                    self.station.buzzer()
                except Exception:
                    pass
                self.stop("Haltezeit abgeschlossen.")
                return
        elif self._hold_started_at is not None:
            held = int(now - self._hold_started_at)
            self.current_phase_name = f"Halten {cfg.target_temp_c:.0f}°C ({held}s)"
        else:
            self.current_phase_name = f"Aufheizen → {cfg.target_temp_c:.0f}°C"

        # Hysteresis regulation
        if temp >= cfg.target_temp_c:
            self._heating_active = False
        elif temp <= (cfg.target_temp_c - cfg.hysteresis_c):
            self._heating_active = True

        if self._heating_active:
            want_lh = cfg.lh_max_level if cfg.heater_mode in ("LH_ONLY", "BOTH") else LH_OFF
            want_uh = cfg.uh_max_level if cfg.heater_mode in ("UH_ONLY", "BOTH") else UH_OFF
        else:
            want_lh = LH_OFF
            want_uh = UH_OFF

        self._apply_heaters(status, want_lh, want_uh)

    def _step_curve(self, status: JovyStatus, now: float) -> None:
        prof = self.curve_profile
        assert prof is not None

        if self._preheating_to_start:
            temp = float(status.temp_c)
            if temp >= prof.preheat_start_temp_c:
                self._preheating_to_start = False
                self.start_time = now
                self._curve_elapsed_s = 0.0
                self._last_curve_step_ts = now
                self._waiting_for_target_logged_idx = None
                self._waiting_for_corridor = False
                self._corridor_resume_at = None
                self._initial_temp_c = temp
                self._reset_plausibility()
                self.log(f"Starttemperatur {prof.preheat_start_temp_c:.0f}°C erreicht – Kurvenprofil startet jetzt!")
                try:
                    self.station.buzzer()
                except Exception:
                    pass
            else:
                self.current_target_c = prof.preheat_start_temp_c
                self.current_phase_name = f"Vorwärmen auf {prof.preheat_start_temp_c:.0f}°C ({temp:.0f}°C)"
                self._apply_heaters(status, LH_REFLOW, UH_OFF)
                return

        if self._pickup_hold_active:
            self._last_curve_step_ts = now
            max_s = max(5, int(prof.pickup_max_hold_s))
            rem = max_s - (now - self._pickup_hold_started_at)
            if rem <= 0:
                self._pickup_hold_active = False
                self.log(f"Abhebe-Maximalzeit ({max_s} s) abgelaufen – starte Abkühlung.")
                try:
                    self.station.buzzer()
                except Exception:
                    pass
                self._jump_to_cooling_or_stop(status, now)
                if self.pickup_close_cb:
                    self.pickup_close_cb()
                return
            self.current_target_c = self._pickup_hold_temp_c
            self.current_phase_name = f"Chip-Prüfung (Halten {self._pickup_hold_temp_c:.0f}°C, noch {int(rem) + 1}s)"
            temp = float(status.temp_c)
            if temp >= self._pickup_hold_temp_c:
                self._heating_active = False
            elif temp <= (self._pickup_hold_temp_c - prof.hysteresis_c):
                self._heating_active = True
            if self._heating_active:
                self._apply_heaters(status, self._pickup_hold_lh, self._pickup_hold_uh)
            else:
                self._apply_heaters(status, LH_OFF, UH_OFF)
            return

        dt = max(0.0, now - self._last_curve_step_ts) if self._last_curve_step_ts is not None else 0.0
        self._last_curve_step_ts = now

        p_start, p_end = prof.effective_pickup_window()
        before_pickup = (
            not self._pickup_prompt_done
            and (p_start is None or self._curve_elapsed_s < p_start)
        )
        waiting_for_target = False
        if prof.wait_for_target and before_pickup:
            cur_seg, cur_idx, _se, cur_target = prof.setpoint_at(self._curve_elapsed_s, self._initial_temp_c)
            if cur_seg is not None and not cur_seg.fan_on and not cur_seg.pickup:
                prev_target = (
                    self._initial_temp_c
                    if cur_idx == 0
                    else prof.segments[cur_idx - 1].target_temp_c
                )
                seg_end_s = sum(max(1, s.duration_s) for s in prof.segments[: cur_idx + 1])
                tol = prof.corridor_c if prof.corridor_c > 0 else prof.hysteresis_c
                cur_temp = float(status.temp_c)
                if cur_temp < (cur_target - tol):
                    waiting_for_target = True
                    self._corridor_resume_at = None
                    self.start_time = now - self._curve_elapsed_s
                    if not self._waiting_for_corridor:
                        self.log(
                            f"Phase '{cur_seg.name}': Temperatur ({status.temp_c}°C) unter Korridor "
                            f"(Soll {cur_target:.0f}°C - {tol:.0f}°C) – Kurve pausiert."
                        )
                elif self._waiting_for_corridor:
                    if self._corridor_resume_at is None:
                        self._corridor_resume_at = now + self.CORRIDOR_RESUME_DELAY_S
                        self.log(
                            f"Temperatur ({status.temp_c}°C) wieder im Korridor – halte noch "
                            f"{self.CORRIDOR_RESUME_DELAY_S:.0f} s inne vor Fortsetzung."
                        )
                    if now < self._corridor_resume_at:
                        waiting_for_target = True
                        self.start_time = now - self._curve_elapsed_s
                elif (
                    cur_seg.target_temp_c > prev_target
                    and self._curve_elapsed_s + dt >= seg_end_s
                    and cur_temp < (cur_seg.target_temp_c - tol)
                ):
                    self._curve_elapsed_s = float(seg_end_s)
                    self.start_time = now - self._curve_elapsed_s
                    waiting_for_target = True
                    if self._waiting_for_target_logged_idx != cur_idx:
                        self._waiting_for_target_logged_idx = cur_idx
                        self.log(
                            f"Phase '{cur_seg.name}' erreicht Zeitende bei {status.temp_c}°C "
                            f"(Ziel {cur_seg.target_temp_c:.0f}°C) – warte auf Temperaturanstieg."
                        )

        if not waiting_for_target:
            if self._waiting_for_corridor:
                self.log(f"Temperatur ({status.temp_c}°C) stabil im Korridor – Kurve läuft weiter.")
            self._corridor_resume_at = None
            self._curve_elapsed_s += dt
            self._waiting_for_target_logged_idx = None

        self._waiting_for_corridor = waiting_for_target

        elapsed = self._curve_elapsed_s
        total = prof.total_duration_s()

        if (
            not self._pickup_prompt_done
            and p_start is not None
            and p_end is not None
            and p_end > p_start
            and elapsed >= p_start
        ):
            seg, _idx, _se, target = prof.setpoint_at(float(p_start), self._initial_temp_c)
            max_s = max(5, int(prof.pickup_max_hold_s))
            self._pickup_prompt_done = True
            self._pickup_hold_active = True
            self._pickup_hold_started_at = now
            self._pickup_hold_temp_c = target
            self._pickup_hold_lh = seg.lh_max_level if seg and not seg.fan_on else LH_REFLOW
            self._pickup_hold_uh = seg.uh_max_level if seg and not seg.fan_on else UH_REFLOW
            self.current_target_c = target
            self.current_phase_name = f"Chip-Prüfung (Halten {target:.0f}°C, noch {max_s}s)"
            self.log(f"Abhebe-Korridor erreicht ({target:.0f}°C) – warte auf Schwimm-Test (max. {max_s} s).")
            try:
                self.station.buzzer()
            except Exception:
                pass
            if self.pickup_cb:
                self.pickup_cb(target, max_s)
            return

        if elapsed >= total:
            if status.machine_mode == MODE_PARK and status.fan_on:
                self.station.set_fan(False)
            try:
                self.station.buzzer()
            except Exception:
                pass
            self.stop("Kurvenprofil vollständig abgeschlossen.")
            return

        seg, idx, seg_elapsed, target = prof.setpoint_at(elapsed, self._initial_temp_c)
        assert seg is not None
        self.current_target_c = target
        rem = max(0, int(seg.duration_s - seg_elapsed))
        if waiting_for_target:
            self.current_phase_name = (
                f"{idx + 1}/{len(prof.segments)}: {seg.name} (Warte auf {seg.target_temp_c:.0f}°C)"
            )
        else:
            self.current_phase_name = f"{idx + 1}/{len(prof.segments)}: {seg.name} (noch {rem}s)"

        if seg.fan_on:
            self._apply_heaters(status, LH_OFF, UH_OFF)
            if status.machine_mode == MODE_PARK and not status.fan_on:
                self.station.set_fan(True)
            elif status.machine_mode != MODE_PARK and (now - self._last_park_warn_ts > 5.0):
                self._last_park_warn_ts = now
                self.log("Hinweis: Für den Kühllüfter Arm in PARK MODE schwenken.")
            return

        if status.machine_mode == MODE_PARK and status.fan_on:
            self.station.set_fan(False)

        temp = float(status.temp_c)
        if temp >= target:
            self._heating_active = False
        elif temp <= (target - prof.hysteresis_c):
            self._heating_active = True

        if self._heating_active:
            self._apply_heaters(status, seg.lh_max_level, seg.uh_max_level)
        else:
            self._apply_heaters(status, LH_OFF, UH_OFF)
