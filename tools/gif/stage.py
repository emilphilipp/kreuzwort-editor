"""Records a web page as a captioned GIF.

Nothing is filmed in real time: the page is photographed whenever it changes, and the
cursor, the camera and the captions are drawn on top, frame by frame. Every run looks the
same and text stays sharp when the camera zooms in.
"""

import base64
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
WIN_W, WIN_H = 1116, 612   # visible area of the window in stage.html
STEP = 0.06                # seconds per frame while something moves


def ease(t):
    return t * t * (3 - 2 * t)


class Stage:
    def __init__(self, browser, app, total):
        self.app, self.total, self.step = app, total, 0
        self.w = app.viewport_size["width"]
        self.h = app.viewport_size["height"]
        self.page = browser.new_page(viewport={"width": 1200, "height": 760})
        self.page.goto((HERE / "stage.html").as_uri())
        self.cam = self.full()
        self.cur = None
        self.frames = []

    def full(self):
        z = WIN_W / self.w
        return (0, 0, z)

    def around(self, x, y, w, h):
        """Camera that shows the given page area as large as possible."""
        z = min(WIN_W / w, WIN_H / h)
        vw, vh = WIN_W / z, WIN_H / z
        return (min(max(0, x + w / 2 - vw / 2), max(0, self.w - vw)), min(max(0, y + h / 2 - vh / 2), max(0, self.h - vh)), z)

    # ----- frames -----
    def draw(self, sec, down=False):
        cx, cy = self.cur or (None, None)
        self.page.evaluate("a => view(...a)", [*self.cam, cx, cy, down])
        png = self.page.screenshot()
        if self.frames and self.frames[-1][0] == png:
            self.frames[-1][1] += sec
        else:
            self.frames.append([png, sec])

    def snap(self, sec=0.0, wait=0):
        """Photograph the page and show it for `sec` seconds."""
        if wait:
            self.app.wait_for_timeout(wait)
        png = base64.b64encode(self.app.screenshot()).decode()
        self.page.evaluate("a => shot(...a)", ["data:image/png;base64," + png, self.w])
        if sec:
            self.draw(sec)

    def caption(self, title, sub):
        self.step += 1
        self.page.evaluate("a => caption(...a)", [self.step, self.total, title, sub])

    def tween(self, sec, cam=None, cur=None):
        cam0, cur0 = self.cam, self.cur
        n = max(1, round(sec / STEP))
        for i in range(1, n + 1):
            t = ease(i / n)
            if cam:
                # zoom geometrically, so the speed looks constant
                z = cam0[2] * (cam[2] / cam0[2]) ** t
                k = t if abs(cam[2] - cam0[2]) < 1e-6 else (1 / z - 1 / cam0[2]) / (1 / cam[2] - 1 / cam0[2])
                self.cam = (cam0[0] + (cam[0] - cam0[0]) * k, cam0[1] + (cam[1] - cam0[1]) * k, z)
            if cur:
                self.cur = (cur0[0] + (cur[0] - cur0[0]) * t, cur0[1] + (cur[1] - cur0[1]) * t) if cur0 else cur
            self.draw(STEP)

    def zoom(self, *area, sec=0.6):
        self.tween(sec, cam=self.around(*area) if area else self.full())

    # ----- interaction -----
    def center(self, target):
        if isinstance(target, tuple):
            return target
        loc = self.app.locator(target).first
        loc.scroll_into_view_if_needed()
        b = loc.bounding_box()
        return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2

    def click(self, target, wait=150, hold=0.25, modifiers=()):
        xy = self.center(target)
        self.tween(0.42, cur=xy)
        self.draw(0.12, down=True)
        for m in modifiers:
            self.app.keyboard.down(m)
        self.app.mouse.click(*xy)
        for m in modifiers:
            self.app.keyboard.up(m)
        self.snap(hold, wait)

    def type(self, text, sec=0.13, wait=30):
        for ch in text:
            if ch.isascii():
                self.app.keyboard.press(ch)
            else:   # Playwright's US keyboard has no umlaut keys
                self.app.evaluate("k => document.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true}))", ch)
            self.snap(sec, wait)

    def save(self, path, colors=128):
        with tempfile.TemporaryDirectory() as d:
            lines = []
            for i, (png, sec) in enumerate(self.frames):
                f = Path(d) / f"{i:05d}.png"
                f.write_bytes(png)
                lines += [f"file '{f}'", f"duration {sec:.3f}"]
            lines.append(f"file '{f}'")
            (Path(d) / "list.txt").write_text("\n".join(lines))
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{d}/list.txt", "-vf",
                            f"split[a][b];[a]palettegen=max_colors={colors}:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                            "-fps_mode", "vfr", str(path)], check=True)
        sec = sum(s for _, s in self.frames)
        print(f"{path}: {len(self.frames)} frames, {sec:.0f} s, {Path(path).stat().st_size / 1e6:.1f} MB")
