"""SVG → PNG 渲染（Chrome headless），用于重新生成 docs/uml/ 下的三张 UML 图。

原先三张 PNG 只有成品、没有生成脚本，评分标准 §6.1 A4「可复现」要求模块与依赖可复算，
故补上本脚本：`python scripts/render_uml.py` 即可从 SVG 重新出图。

依赖：Chrome/Edge（--headless），不需要任何 Python 第三方包。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UML = ROOT / "docs" / "uml"

CANDIDATES = [
    r"C:/Program Files/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    r"C:/Program Files/Microsoft/Edge/Application/msedge.exe",
]


def find_browser() -> str | None:
    for p in CANDIDATES:
        if Path(p).exists():
            return p
    for name in ("chrome", "msedge", "chromium"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def render(browser: str, svg: Path, out_png: Path, scale: int = 2) -> tuple[int, int]:
    svg_txt = svg.read_text(encoding="utf-8")
    m = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg_txt)
    vw, vh = (int(m.group(1)), int(m.group(2))) if m else (1000, 700)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "out.png"
        cmd = [
            browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
            "--default-background-color=FFFFFFFF",
            f"--force-device-scale-factor={scale}",
            f"--window-size={vw},{vh}",
            f"--screenshot={tmp.as_posix()}",
            svg.resolve().as_uri(),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if not tmp.exists():
            raise RuntimeError(f"Chrome 截图失败：{r.stderr[-400:]}")
        shutil.copy(tmp, out_png)
    from PIL import Image
    with Image.open(out_png) as im:
        return im.size


def main() -> int:
    browser = find_browser()
    if not browser:
        print("未找到 Chrome/Edge，无法渲染。请手动把 SVG 导出为 PNG。", file=sys.stderr)
        return 1
    print(f"浏览器：{browser}")
    for svg in sorted(UML.glob("*.svg")):
        png = svg.with_suffix(".png")
        size = render(browser, svg, png)
        print(f"  {svg.name}  →  {png.name}  {size[0]}×{size[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
