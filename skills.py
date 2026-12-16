"""
Fast paths for common commands, done without the vision model.

Real assistants don't make an LLM click through the Start menu to open Notepad. If the
goal starts with something we can do deterministically ("open X", "search X",
"play X on YouTube"), do it instantly and hand only the rest of the goal to the agent.

    plan("open notepad and type hello")  -> (open notepad,   rest="type hello")
    plan("play lofi music on youtube")   -> (open youtube search, rest="play the first video ...")
"""

import re
import time
import urllib.request
from urllib.parse import quote_plus

SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com",
    "google": "https://www.google.com", "github": "https://github.com",
    "linkedin": "https://www.linkedin.com", "instagram": "https://www.instagram.com",
    "twitter": "https://x.com", "x": "https://x.com", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "whatsapp web": "https://web.whatsapp.com",
    "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com",
    "netflix": "https://www.netflix.com", "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com", "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com", "calendar": "https://calendar.google.com",
    "wikipedia": "https://www.wikipedia.org", "reddit": "https://www.reddit.com",
}
# spoken name -> what Windows can launch (os.startfile name or Start-menu search text)
APPS = {
    "notepad": "notepad", "calculator": "calc", "calc": "calc", "paint": "mspaint",
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "browser": "chrome",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "settings": "ms-settings:", "task manager": "taskmgr", "terminal": "wt",
    "command prompt": "cmd", "cmd": "cmd", "powershell": "powershell",
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook",
    "spotify": "spotify", "whatsapp": "whatsapp", "camera": "microsoft.windows.camera:",
    "snipping tool": "snippingtool", "control panel": "control",
}

_AND = r"(?:\s*(?:,|\band\b|\bthen\b|\band then\b)\s+(?P<rest>.+))?$"
OPEN_RE = re.compile(r"^(?:please\s+)?(?:open|launch|start|run|go to)\s+(?:the\s+)?(?P<what>.+?)" + _AND, re.I)
SEARCH_RE = re.compile(
    r"^(?:please\s+)?(?:search|google|look up)\s+(?:for\s+|about\s+)?(?P<q>.+?)"
    r"(?:\s+on\s+(?:google|the web|internet))?" + _AND, re.I)
YT_RE = re.compile(
    r"^(?:please\s+)?(?:play|put on|search)\s+(?P<q>.+?)\s+(?:on|in)\s+youtube" + _AND, re.I)
YT_SEARCH_IN_RE = re.compile(  # "open youtube and search lofi" / "open youtube and play lofi"
    r"^(?:search|play)\s+(?:for\s+)?(?P<q>.+?)" + _AND, re.I)


class Plan:
    def __init__(self, target, label, rest="", play=None):
        self.target, self.label, self.rest = target, label, (rest or "").strip(" .")
        self.play = play   # YouTube query to auto-play (resolved by finalize())


_VIDEO_RE = re.compile(r'"videoRenderer":\{"videoId":"([\w-]{11})"')


def youtube_first_video(query, deadline=10):
    """Watch URL of the top YouTube result, or None. Streams the page and stops early.
    Gives up after `deadline` seconds (slow network): the caller falls back to the results page."""
    url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
    end = time.time() + deadline
    try:
        with urllib.request.urlopen(req, timeout=deadline) as r:
            buf = ""
            while time.time() < end and (chunk := r.read(65536)):
                buf += chunk.decode("utf-8", "replace")
                m = _VIDEO_RE.search(buf)
                if m:
                    return f"https://www.youtube.com/watch?v={m.group(1)}"
                if len(buf) > 3_000_000:
                    break
    except Exception:
        return None
    return None


def finalize(p):
    """Network lookups for a plan (kept out of plan() so tests stay offline)."""
    if p and p.play:
        watch = youtube_first_video(p.play)
        if watch:
            p.target, p.label = watch, f"play {p.play!r} on YouTube"
            p.rest = re.sub(r"^click the first video[^,]*(, then )?", "", p.rest)
    return p


def _clean(s):
    return s.strip().strip(".!?").strip()


def _resolve(what):
    """'youtube' -> url, 'notepad' -> app, 'iitp.ac.in' -> url. None if unsure."""
    w = _clean(what).lower()
    w = re.sub(r"\s+(app|application|website|site|browser window)$", "", w)
    if w in SITES:
        return SITES[w]
    if w in APPS:
        return APPS[w]
    if re.fullmatch(r"(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?", w):
        return w if w.startswith("http") else "https://" + w
    return None


def plan(goal):
    """Return a Plan for the deterministic first step, or None."""
    g = _clean(goal)
    m = YT_RE.match(g)
    if m:
        q = _clean(m["q"])
        rest = "click the first video in the YouTube search results to play it"
        if m["rest"]:
            rest += ", then " + m["rest"]
        return Plan(f"https://www.youtube.com/results?search_query={quote_plus(q)}",
                    f"YouTube search for {q!r}", rest, play=q)
    m = OPEN_RE.match(g)
    if m:
        target = _resolve(m["what"])
        if target is None:
            return None   # unknown thing: let the agent figure it out
        rest = m["rest"] or ""
        # "open youtube and search/play X" -> straight to the results page
        if target == SITES["youtube"] and rest:
            s = YT_SEARCH_IN_RE.match(rest)
            if s:
                q = _clean(s["q"])
                play = rest.lower().startswith("play")
                more = "click the first video to play it" if play else ""
                if s["rest"]:
                    more = (more + ", then " if more else "") + s["rest"]
                return Plan(f"https://www.youtube.com/results?search_query={quote_plus(q)}",
                            f"YouTube search for {q!r}", more, play=q if play else None)
        if target in (APPS["chrome"], SITES["google"]) and rest:
            s = YT_SEARCH_IN_RE.match(rest)
            if s and rest.lower().startswith("search"):
                q = _clean(s["q"])
                return Plan(f"https://www.google.com/search?q={quote_plus(q)}",
                            f"Google search for {q!r}", s["rest"] or "")
        return Plan(target, f"open {_clean(m['what'])}", rest)
    m = SEARCH_RE.match(g)
    if m and "youtube" not in g.lower():
        q = _clean(m["q"])
        return Plan(f"https://www.google.com/search?q={quote_plus(q)}", f"Google search for {q!r}",
                    m["rest"] or "")
    return None
