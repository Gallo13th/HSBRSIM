"""Optional HearthMirror state bridge for the live driver.

HearthMirror is a read-only .NET reflection bridge used by HDT.  It is launched
through Windows PowerShell because the game and the DLL are .NET Framework/WPF
assemblies.  It exposes board/hero/lobby/match/choice state, but **not** hand,
shop, gold, tier or turn; those still require Power.log or HDT's watchers.

Set ``HSBRSIM_HDT_RIZLING`` to the unpacked HDT-Rizling directory, or pass
``assembly_dir`` explicitly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "hearthmirror_state.ps1"


def _powershell() -> Optional[str]:
    for name in ("powershell.exe", "powershell"):
        p = shutil.which(name)
        if p:
            return p
    return None


def read_hearthmirror_state(
    assembly_dir: str | os.PathLike | None = None,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Return HearthMirror's JSON state or ``{"ok": False, "error": ...}``."""
    asm = str(assembly_dir or os.environ.get("HSBRSIM_HDT_RIZLING") or "")
    if not asm or not Path(asm, "HearthMirror.dll").exists():
        return {"ok": False, "error": "HearthMirror.dll not found; set HSBRSIM_HDT_RIZLING"}
    ps = _powershell()
    if not ps:
        return {"ok": False, "error": "PowerShell not available"}
    try:
        cp = subprocess.run(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
             "-AssemblyDir", asm],
            capture_output=True, text=True, timeout=float(timeout_s),
            encoding="utf-8", errors="replace",
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    out = (cp.stdout or "").strip()
    if not out:
        return {"ok": False, "error": (cp.stderr or "empty HearthMirror output").strip()[:500]}
    try:
        data = json.loads(out)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": out[:500]}
    data["ok"] = True
    return data


def infer_phase(state: dict[str, Any]) -> str:
    """Best-effort phase from HearthMirror fields (no hand/shop/gold)."""
    if not state.get("ok"):
        return "unknown"
    if state.get("game_over"):
        return "game_over"
    if state.get("mulligan"):
        return "mulligan"
    if state.get("friendly_board"):
        return "recruit_or_combat"
    if state.get("match"):
        return "in_game"
    if state.get("lobby"):
        return "lobby"
    return "menu"


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--assembly-dir", default=None)
    args = ap.parse_args()
    st = read_hearthmirror_state(args.assembly_dir)
    st["phase_hint"] = infer_phase(st)
    print(json.dumps(st, ensure_ascii=False, indent=2))
