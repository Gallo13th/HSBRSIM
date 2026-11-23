"""Windows desktop/window-station probes for the live driver.

Windows input and screenshots are scoped to a desktop.  A hidden
``CreateDesktop`` window will not receive ``SendInput`` while another desktop
is active; this module only reports the current facts so the operator can
choose an isolated RDP session, VM, or a deliberate desktop switch.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Optional

_UOI_NAME = 2
_DESKTOP_READOBJECTS = 0x0001
_DESKTOP_SWITCHDESKTOP = 0x0100


def _name_from_handle(user32, handle) -> Optional[str]:
    if not handle:
        return None
    need = wintypes.DWORD(0)
    user32.GetUserObjectInformationW(handle, _UOI_NAME, None, 0, ctypes.byref(need))
    if not need.value:
        return None
    buf = ctypes.create_unicode_buffer(need.value // ctypes.sizeof(ctypes.c_wchar) + 1)
    if not user32.GetUserObjectInformationW(handle, _UOI_NAME, buf, ctypes.sizeof(buf),
                                            ctypes.byref(need)):
        return None
    return buf.value


def desktop_info() -> dict:
    """Return current thread desktop and active input desktop names (best effort)."""
    if not hasattr(ctypes, "windll"):
        return {"available": False, "reason": "not Windows"}
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetThreadDesktop.restype = wintypes.HANDLE
    user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    tid = kernel32.GetCurrentThreadId()
    thread_desk = user32.GetThreadDesktop(tid)
    input_desk = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS | _DESKTOP_SWITCHDESKTOP)
    cur = _name_from_handle(user32, thread_desk)
    inp = _name_from_handle(user32, input_desk)
    if input_desk:
        user32.CloseDesktop(input_desk)
    return {"available": True, "thread_desktop": cur, "input_desktop": inp,
            "same_desktop": bool(cur and inp and cur == inp)}


def main() -> int:
    import json
    print(json.dumps(desktop_info(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
