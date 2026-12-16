"""
UI grounding with Windows UI Automation ("Set-of-Mark" prompting).

Small vision models are bad at guessing exact pixels. Windows already knows where every
button, link and text box is, so we list the visible interactive elements of the active
window + taskbar, draw a numbered box on each in the screenshot, and let the model answer
{"action": "click", "element": 12}. Pixel coordinates still work as a fallback for
things UIA can't see (games, canvas apps, some Electron apps).
"""

import re
import time

from PIL import ImageDraw, ImageFont

try:
    import uiautomation as auto
except ImportError:   # grounding is optional
    auto = None

INTERACTIVE = {
    "ButtonControl", "SplitButtonControl", "HyperlinkControl", "EditControl",
    "ComboBoxControl", "CheckBoxControl", "RadioButtonControl", "ListItemControl",
    "MenuItemControl", "TabItemControl", "TreeItemControl", "DataItemControl",
    "SliderControl", "SpinnerControl", "DocumentControl",
}
EDITABLE = {"EditControl", "DocumentControl", "ComboBoxControl"}
SKIP_NAMES = {"vertical small decrease", "vertical small increase", "vertical large decrease",
              "vertical large increase", "horizontal small decrease", "horizontal small increase",
              "horizontal large decrease", "horizontal large increase", "line up", "line down",
              "page up", "page down"}
COLORS = ["#ff2d55", "#00c853", "#2979ff", "#ff9100", "#d500f9", "#00b8d4"]


class Element:
    __slots__ = ("id", "kind", "name", "rect")

    def __init__(self, id, kind, name, rect):
        self.id, self.kind, self.name, self.rect = id, kind, name, rect

    @property
    def center(self):
        l, t, r, b = self.rect
        return (l + r) / 2, (t + b) / 2

    def label(self):
        kind = self.kind.replace("Control", "").lower()
        return f"[{self.id}] {kind} {self.name!r}" if self.name else f"[{self.id}] {kind}"


def clean(name):
    """Collapse whitespace, drop icon-font glyphs (private use area) and invisible marks."""
    name = re.sub(r"[-​-‏‪-‮]", "", name or "")
    name = re.sub(r"\s+", " ", name).strip()
    return name[:50]


def _walk(root, screen, out, seen, deadline, max_elems, max_depth=30):
    sw, sh = screen
    stack = [(root, 0)]
    while stack and len(out) < max_elems and time.time() < deadline:
        ctrl, depth = stack.pop()
        try:
            kind = ctrl.ControlTypeName
            r = ctrl.BoundingRectangle
            l, t, rr, b = r.left, r.top, r.right, r.bottom
        except Exception:
            continue
        w, h = rr - l, b - t
        visible = w > 3 and h > 3 and rr > 0 and b > 0 and l < sw and t < sh
        if not visible and depth > 0:
            continue   # children of an invisible element are invisible too
        if kind in INTERACTIVE and visible:
            try:
                name = clean(ctrl.Name)
            except Exception:
                name = ""
            big = w * h > 0.4 * sw * sh
            key = (l // 4, t // 4, rr // 4, b // 4)
            junk = name.lower() in SKIP_NAMES or (kind == "DocumentControl" and not name)
            if key not in seen and not junk and not (big and kind not in ("EditControl", "DocumentControl")):
                seen.add(key)
                out.append(Element(len(out) + 1, kind, name, (max(l, 0), max(t, 0), min(rr, sw), min(b, sh))))
        if depth < max_depth:
            try:
                kids = ctrl.GetChildren()
            except Exception:
                kids = []
            # reversed so the stack pops them in reading order
            stack.extend((k, depth + 1) for k in reversed(kids))


def collect(hwnd=None, screen=(1920, 1080), max_elems=70, budget=1.5, only_taskbar=False):
    """Visible interactive elements of the window `hwnd` (or the foreground one) + taskbar."""
    if auto is None:
        return []
    out, seen = [], set()
    deadline = time.time() + budget
    if not only_taskbar:
        try:
            win = auto.ControlFromHandle(hwnd) if hwnd else auto.GetForegroundControl()
            if win is not None and win.ClassName not in ("Progman", "WorkerW", "Shell_TrayWnd"):
                _walk(win, screen, out, seen, deadline, max_elems - 15)
        except Exception:
            pass
    try:
        bar = auto.PaneControl(ClassName="Shell_TrayWnd", searchDepth=1)
        if bar.Exists(0, 0):
            _walk(bar, screen, out, seen, time.time() + 0.5, max_elems)
    except Exception:
        pass
    return out


def draw_marks(img, elements):
    """Draw numbered boxes on a full-resolution PIL image (in place)."""
    d = ImageDraw.Draw(img)
    size = max(12, img.width // 110)
    try:
        font = ImageFont.truetype("arialbd.ttf", size)
    except OSError:
        font = ImageFont.load_default()
    for e in elements:
        c = COLORS[e.id % len(COLORS)]
        l, t, r, b = e.rect
        d.rectangle([l, t, r, b], outline=c, width=2)
        txt = str(e.id)
        tw = d.textlength(txt, font=font)
        lx, ly = l, max(t - size - 2, 0) if t > size + 2 else t
        d.rectangle([lx, ly, lx + tw + 4, ly + size + 2], fill=c)
        d.text((lx + 2, ly), txt, fill="white", font=font)
    return img


def listing(elements):
    return "\n".join(e.label() for e in elements)
