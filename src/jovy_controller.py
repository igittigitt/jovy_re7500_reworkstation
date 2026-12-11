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
    LH_OFF,
    LH_PREHEAT,
    LH_REFLOW,
    MODE_NORMAL,
    MODE_PARK,
    UH_FAST_REFLOW,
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


@dataclass
class CurveProfile:
    """Named multi-segment temperature profile."""

    name: str
    hysteresis_c: float = 2.0
    corridor_c: float = 5.0
    segments: list[CurveSegment] = field(default_factory=list)

    def total_duration_s(self) -> int:
        return sum(max(1, s.duration_s) for s in self.segments)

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
            "segments": [asdict(s) for s in self.segments],
        }
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def from_json_file(cls, path: str | Path) -> "CurveProfile":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        segs = [CurveSegment(**s) for s in raw.get("segments", [])]
        return cls(
            name=raw.get("name", "Unbenannt"),
            hysteresis_c=float(raw.get("hysteresis_c", 2.0)),
            corridor_c=float(raw.get("corridor_c", 5.0)),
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
            segments=[
                CurveSegment("Vorwärmen bis 60°C", duration_s=90, target_temp_c=60.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
                CurveSegment("Halten 60°C", duration_s=30, target_temp_c=60.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_OFF),
            ],
        ),
        "Bleifrei Reflow (SnAgCu ~225°C)": CurveProfile(
            name="Bleifrei Reflow (SnAgCu ~225°C)",
            hysteresis_c=2.0,
            segments=[
                CurveSegment("Preheat (Rampe)", duration_s=90, target_temp_c=130.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
                CurveSegment("Soak (Aktivierung)", duration_s=90, target_temp_c=175.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Reflow (Peak)", duration_s=60, target_temp_c=225.0, lh_max_level=LH_REFLOW, uh_max_level=UH_FAST_REFLOW),
                CurveSegment("Peak Halten", duration_s=15, target_temp_c=225.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_REFLOW),
                CurveSegment("Abkühlen (Park Mode)", duration_s=90, target_temp_c=60.0, lh_max_level=LH_OFF, uh_max_level=UH_OFF, fan_on=True),
            ],
        ),
        "Verbleit Reflow (SnPb ~200°C)": CurveProfile(
            name="Verbleit Reflow (SnPb ~200°C)",
            hysteresis_c=2.0,
            segments=[
                CurveSegment("Preheat (Rampe)", duration_s=75, target_temp_c=120.0, lh_max_level=LH_REFLOW, uh_max_level=UH_OFF),
                CurveSegment("Soak", duration_s=60, target_temp_c=155.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_REFLOW),
                CurveSegment("Reflow (Peak)", duration_s=50, target_temp_c=200.0, lh_max_level=LH_REFLOW, uh_max_level=UH_REFLOW),
                CurveSegment("Peak Halten", duration_s=15, target_temp_c=200.0, lh_max_level=LH_PREHEAT, uh_max_level=UH_REFLOW),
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

    def __init__(
        self,
        station: JovyStation,
        log_cb: Callable[[str], None],
        safety_max_temp_c: float = 260.0,
    ) -> None:
        self.station = station
        self.log = log_cb
        self.safety_max_temp_c = safety_max_temp_c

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
        self.current_target_c: Optional[float] = None
        self.current_phase_name: str = "Bereit"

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
        self.current_target_c = self._initial_temp_c
        self.current_phase_name = profile.segments[0].name
        self.log(f"Start Kurve: '{profile.name}' ({profile.total_duration_s()} s)")

    def stop(self, reason: str = "Manuell gestoppt", cool_fan_if_park: bool = False) -> None:
        was_running = self.running
        self.running = False
        self.mode = "IDLE"
        self.current_target_c = None
        self.current_phase_name = "Gestoppt"
        self.station.emergency_stop(cool_fan_if_park=cool_fan_if_park)
        if was_running:
            self.log(f"Programm beendet: {reason}")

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
        return None

    def _apply_heaters(self, status: JovyStatus, want_lh: int, want_uh: int) -> None:
        if status.lh_status != want_lh:
            self.station.set_lh_level(want_lh)
        if want_uh > UH_OFF and status.machine_mode != MODE_NORMAL:
            now = time.time()
            if now - self._last_park_warn_ts > 5.0:
                self._last_park_warn_ts = now
                self.log("Hinweis: Arm ist im PARK MODE – Oberhitze wartet auf NORMAL MODE.")
            if status.uh_status != UH_OFF:
                self.station.set_uh_level(UH_OFF)
        elif status.uh_status != want_uh:
            self.station.set_uh_level(want_uh)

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
        elapsed = now - self.start_time
        total = prof.total_duration_s()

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
