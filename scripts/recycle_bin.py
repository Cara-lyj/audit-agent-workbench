"""把指定目录移入 Windows 回收站（可恢复），不永久删除。

用 ctypes 直接调 shell32.SHFileOperationW，FO_DELETE(3) + FOF_ALLOWUNDO(0x40)。
"""
import ctypes
import sys
from ctypes import wintypes
from pathlib import Path


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_void_p),
    ]


def recycle(paths):
    paths = [str(p) for p in paths]
    if not paths:
        print("没有待处理路径")
        return
    buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
    op = SHFILEOPSTRUCTW(None, 3, ctypes.addressof(buf), None,
                         0x0040 | 0x0010 | 0x0004, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    print("SHFileOperation rc=", rc, "aborted=", op.fAnyOperationsAborted)
    for p in paths:
        state = "REMOVED" if not Path(p).exists() else "STILL_EXISTS"
        print(state, p)


if __name__ == "__main__":
    recycle([Path(x) for x in sys.argv[1:]])
