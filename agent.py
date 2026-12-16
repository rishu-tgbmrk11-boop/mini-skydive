"""
mini-skydive agent: goal -> screenshot -> vision model decides -> pyautogui acts -> repeat.
Backends: "gemini" (cloud baseline) or "local" (open-weight model served by Ollama).
Run in regular Windows Python (not WSL). For voice control use skydive.py.

    python agent.py                          # Gemini, typed goal
    python agent.py --backend local          # default local model
    python agent.py --backend local --confirm risky "open notepad and type hello"

Safety:
- Press Esc at any time to stop the agent.
- Slam the mouse into any screen corner to abort (pyautogui FAILSAFE).
- --confirm all (default): Enter before every action. risky: only for actions the
  model or a keyword check flags as risky (delete, send, buy...). none: never.
"""

import argparse
import base64
import ctypes
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

import mss
import pyautogui
import pyperclip
from PIL import Image

import skills
import ui

# Windows consoles default to cp1252: printing Hindi / emoji window titles would crash.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

# ---------------------------------------------------------------- config

GEMINI_MODEL = "gemini-3.5-flash-lite"   # 2.5-flash is retired for new users
LOCAL_URL = "http://localhost:11434/v1/chat/completions"   # Ollama's OpenAI-compatible API
DEFAULT_LOCAL_MODEL = "qwen3-vl:4b-instruct"

# Per-model quirks. "scale": the coordinate range the model was trained on
# (Qwen3-VL uses 0-1000, MAI-UI uses 0-999). "json_mode": ask the server to force JSON.
LOCAL_MODELS = {
    "qwen3-vl:4b-instruct": {"scale": 1000, "json_mode": True},
    "qwen3-vl:2b-instruct": {"scale": 1000, "json_mode": True},
    "ahmadwaqar/mai-ui:2b": {"scale": 999, "json_mode": False},
}

MAX_STEPS = 15
USE_MARKS = True         # Set-of-Mark: numbered boxes on UI elements (see ui.py)
MAX_VERIFY_REJECTS = 2   # how many times the verifier may say "not done yet"
SHOT_WIDTH = {"gemini": 1280, "local": 1024}   # smaller image = fewer tokens = faster locally
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "runs.jsonl")

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.3

SYSTEM = """You control a Windows computer to complete the user's goal.
Each step you get a fresh screenshot, taken AFTER all previous actions.
Clickable elements may have numbered colored boxes, listed as "[N] kind 'name'" in the message.
Reply with ONLY one JSON object, no markdown. Possible actions:
{"action": "open", "target": "https://example.com or an app name like notepad", "why": "..."}
{"action": "click", "element": <N>, "why": "..."}
{"action": "click", "x": <0-1000>, "y": <0-1000>, "why": "..."}
{"action": "double_click", "element": <N>, "why": "..."}
{"action": "right_click", "element": <N>, "why": "..."}
{"action": "scroll", "x": <0-1000>, "y": <0-1000>, "amount": -5, "why": "negative = down"}
{"action": "type", "text": "...", "element": <N, optional: click this field first>, "why": "..."}
{"action": "key", "keys": ["ctrl", "l"], "why": "..."}
{"action": "wait", "seconds": 2, "why": "..."}
{"action": "done", "evidence": "what in the screenshot proves the goal is met", "say": "short reply to the user"}
Prefer "element" when the target has a box; use x and y only when it has none.
x and y are normalized: 0 = left/top edge, 1000 = right/bottom edge.
Add "risky": true to any action that deletes, sends, posts, buys, pays, submits a form,
closes unsaved work, installs software or changes system settings.
Rules:
- One action per reply.
- To open a website or web search, use "open" with the full URL,
  e.g. https://www.google.com/search?q=IIT+Patna or https://www.youtube.com/results?search_query=lofi
- To open an app, use "open" with its name.
- Prefer ONE "type" over many clicks: e.g. in Calculator type "12*7=" instead of clicking
  buttons; in a search box type the whole query ending with \\n.
- If the app you need is already open and in front, don't click its taskbar icon.
- End "text" with \\n to press Enter after typing.
- Reply "done" only when the CURRENT screenshot shows the goal is complete.
  Having typed or clicked something is NOT proof; look at the screen.
- Never do extra steps after the goal is met.
- If the goal is a question you can answer from the screenshot, do NOT click anything:
  reply {"action": "done", "evidence": "...", "say": "<the answer>"}."""

# Same prompt without the numbered-box parts, for --no-marks or when UIA finds nothing.
SYSTEM_PIXELS = "\n".join(
    line.replace(', "element": <N, optional: click this field first>', "")
    for line in SYSTEM.splitlines()
    if '"element": <N>' not in line and "numbered colored boxes" not in line
    and not line.startswith('Prefer "element"'))

PLAN = """You plan how a computer agent will finish a goal on a Windows PC.
Look at the screenshot (boxed elements are listed in the message) and write the
remaining UI steps, in order, as short imperative lines (max 8), e.g.
"click 'One'", "click 'Multiply by'", "type 'hello' into the text editor".
Prefer typing over many clicks when the app accepts keyboard input.
Reply with ONLY JSON: {"plan": ["step 1", "step 2", ...]}"""

ANSWER = """You look at a screenshot of the user's Windows screen and answer their question.
Be short (1-2 sentences, it will be spoken aloud). Reply with ONLY JSON: {"say": "<answer>"}"""

# Questions about the screen skip the action loop: small models tend to "act" on them.
QUESTION_RE = re.compile(
    r"^\s*(what|what's|whats|which|who|where|when|how many|how much|is there|are there|"
    r"do i have|tell me|read|describe|summari[sz]e|explain)\b", re.I)

VERIFY = """You check whether a computer agent finished its goal.
Goal: {goal}
Actions taken: {history}
Look ONLY at the screenshot. Is the goal fully complete right now?
Reply with ONLY JSON: {{"complete": true}} or {{"complete": false, "missing": "what still needs doing"}}"""

SENSITIVE_TITLE = re.compile(
    r"\.env|secret|credential|password|passwd|\.pem|\.key\b|wallet|bank|upi|paytm|phonepe", re.I)

RISKY_WORDS = re.compile(
    r"\b(delete|remove|erase|format|uninstall|install|send|post|publish|buy|purchase|pay|"
    r"checkout|order|submit|transfer|shutdown|shut down|restart|sign out|log out|empty recycle)\b",
    re.I)

# ---------------------------------------------------------------- window focus + Esc

# The confirm prompt pulls focus back to this terminal, so remember the window
# the agent was working in and bring it back before each screenshot/action.
# Otherwise "type"/"key" actions land in the terminal instead of Chrome.
user32 = ctypes.windll.user32
console_hwnd = None
target_hwnd = None


def force_foreground(hwnd):
    """Windows refuses SetForegroundWindow from background processes. Attaching to the
    foreground thread's input usually gets around it without sending any keys (tapping
    Alt, the common trick, puts apps like Notepad into menu mode and eats the next paste)."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)   # SW_RESTORE
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return
    me = ctypes.windll.kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None)
    attached = other and other != me and user32.AttachThreadInput(me, other, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)
    if user32.GetForegroundWindow() != hwnd:
        pyautogui.press("f15")   # a key no app uses: counts as "user input" for Windows
        user32.SetForegroundWindow(hwnd)


def focus_target():
    if target_hwnd and user32.IsWindow(target_hwnd):
        force_foreground(target_hwnd)
        time.sleep(0.3)


_EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


def top_windows():
    """Visible, titled top-level windows."""
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
        return True
    user32.EnumWindows(_EnumProc(cb), 0)
    return found


def remember_target():
    global target_hwnd
    hwnd = user32.GetForegroundWindow()
    if hwnd and hwnd != console_hwnd:
        target_hwnd = hwnd


class Stopped(Exception):
    pass


class EscWatcher:
    """Global Esc key watch (works whatever window has focus)."""
    VK_ESCAPE = 0x1B

    def __init__(self):
        self.pressed = threading.Event()
        self._on = threading.Event()
        threading.Thread(target=self._poll, daemon=True).start()

    def _poll(self):
        while True:
            if self._on.is_set() and user32.GetAsyncKeyState(self.VK_ESCAPE) & 0x8000:
                self.pressed.set()
            time.sleep(0.05)

    def arm(self):
        self.pressed.clear()
        self._on.set()

    def disarm(self):
        self._on.clear()

    def check(self):
        if self.pressed.is_set():
            raise Stopped("Esc pressed")

    def sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.check()
            time.sleep(0.05)


esc = EscWatcher()

# ---------------------------------------------------------------- screen


def screenshot(width, marks=False):
    """Returns (jpeg bytes, monitor, elements). With marks, UI elements get numbered boxes."""
    with mss.MSS() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
    elements = []
    if marks:
        hwnd = target_hwnd or user32.GetForegroundWindow()
        if hwnd == console_hwnd:
            hwnd = None   # don't offer our own terminal's buttons; taskbar only
        elements = ui.collect(hwnd, screen=(mon["width"], mon["height"]), only_taskbar=hwnd is None)
        # UIA rects are absolute; make them relative to this monitor
        for e in elements:
            l, t, r, b = e.rect
            e.rect = (l - mon["left"], t - mon["top"], r - mon["left"], b - mon["top"])
        ui.draw_marks(img, elements)
    img = img.resize((width, int(img.height * width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue(), mon, elements

# ---------------------------------------------------------------- backends


class GeminiBackend:
    name = "gemini"
    scale = 1000

    def __init__(self, model):
        from google import genai
        from google.genai import types
        self.genai, self.types = genai, types
        self.model = model or GEMINI_MODEL
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    def ask(self, prompt, jpg, system=SYSTEM):
        # Free tier often throws 503 (overloaded) / 429 (rate limit): retry with backoff.
        for attempt in range(5):
            try:
                resp = self.client.models.generate_content(
                    model=self.model,
                    contents=[self.types.Part.from_bytes(data=jpg, mime_type="image/jpeg"), prompt],
                    config=self.types.GenerateContentConfig(
                        system_instruction=system,
                        response_mime_type="application/json",
                    ),
                )
                return resp.text
            except self.genai.errors.APIError as e:
                if e.code not in (429, 500, 503) or attempt == 4:
                    raise
                delay = 2 ** (attempt + 1)
                print(f"  Gemini busy ({e.code}), retrying in {delay}s...")
                time.sleep(delay)


class LocalBackend:
    """Any OpenAI-compatible server: Ollama by default, also LM Studio / llama.cpp."""
    name = "local"

    def __init__(self, model):
        self.model = model or DEFAULT_LOCAL_MODEL
        cfg = LOCAL_MODELS.get(self.model, {"scale": 1000, "json_mode": True})
        self.scale = cfg["scale"]
        self.json_mode = cfg["json_mode"]

    def warmup(self, keep_alive="30m"):
        """Load the model into VRAM now and keep it there (Ollama unloads after 5 idle
        minutes by default, which makes the next command ~15 s slower)."""
        if "11434" not in LOCAL_URL:
            return   # not Ollama
        url = LOCAL_URL.split("/v1/")[0] + "/api/generate"
        body = json.dumps({"model": self.model, "keep_alive": keep_alive}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json"}), timeout=120).read()
        except urllib.error.URLError as e:
            print(f"  warmup failed: {e} (is Ollama running?)")

    def ask(self, prompt, jpg, system=SYSTEM):
        img_url = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": img_url}},
                    {"type": "text", "text": prompt},
                ]},
            ],
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            LOCAL_URL, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            # First call loads the model into VRAM, which can take a while.
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.load(r)
        except urllib.error.URLError as e:
            raise SystemExit(
                f"Can't reach the local model server at {LOCAL_URL} ({e}).\n"
                f"Is Ollama running? Did you `ollama pull {self.model}`?"
            )
        return data["choices"][0]["message"]["content"]


def make_backend(name, model=None):
    return GeminiBackend(model) if name == "gemini" else LocalBackend(model)

# ---------------------------------------------------------------- parsing

ACTION_ALIASES = {
    "left_click": "click", "tap": "click", "mouse_click": "click",
    "doubleclick": "double_click", "double-click": "double_click",
    "rightclick": "right_click", "right-click": "right_click",
    "type_text": "type", "input": "type", "write": "type",
    "press": "key", "hotkey": "key", "key_press": "key",
    "sleep": "wait", "launch": "open", "open_app": "open", "open_url": "open",
    "navigate": "open", "goto": "open",
    "swipe": "scroll",
    "finish": "done", "terminate": "done", "answer": "done", "stop": "done",
    "say": "done", "reply": "done", "respond": "done",
}
POINT_ACTIONS = ("click", "double_click", "right_click", "scroll")


def extract_json(text):
    """Pull the first JSON object out of a reply, ignoring <think> tags, fences, chatter."""
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.S)
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text, i)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no JSON object in model reply: {text[:300]!r}")


def _as_int(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        return int(str(v).strip("[] "))
    except ValueError:
        return None


def resolve(step, elements, mon):
    """Turn {"element": N} into x/y (0-1000). Raises ValueError for unknown N."""
    n = step.get("element")
    if n is None:
        return step
    match = next((e for e in elements if e.id == n), None)
    if match is None:
        if step["action"] == "type":
            step.pop("element")   # typing still makes sense without the click
            return step
        raise ValueError(f"element {n} is not in the list")
    if step["action"] == "type" and match.kind not in ui.EDITABLE:
        # Small models often pick the tab/button next to a text box. Typing into a tab
        # does nothing, so use the editable field closest to what it picked.
        fields = [e for e in elements if e.kind in ui.EDITABLE]
        if not fields:
            step.pop("element")
            return step
        mx, my = match.center
        match = min(fields, key=lambda e: (e.center[0] - mx) ** 2 + (e.center[1] - my) ** 2)
        step["element"] = match.id
    cx, cy = match.center
    step["x"], step["y"] = cx / mon["width"] * 1000, cy / mon["height"] * 1000
    step["target_label"] = match.label()
    return step


def normalize(step, scale):
    """Turn whatever the model said into our action format, coords in 0-1000."""
    # MAI-UI style: {"name": "click", "arguments": {...}}
    if "arguments" in step and isinstance(step["arguments"], dict):
        step = {"action": step.get("name"), **step["arguments"]}
    a = str(step.get("action", "")).lower()
    a = ACTION_ALIASES.get(a, a)
    out = {"action": a, "why": step.get("why", step.get("thought", ""))}
    if step.get("risky") in (True, "true", "yes"):
        out["risky"] = True

    raw_elem = step.get("element", step.get("id", step.get("mark")))
    if isinstance(raw_elem, str) and "," in raw_elem and "x" not in step:
        # "element": "370,968" -> the model meant coordinates
        try:
            step["x"], step["y"] = (float(v) for v in raw_elem.strip("()[] ").split(",")[:2])
            raw_elem = None
        except ValueError:
            pass
    elem = _as_int(raw_elem)
    if elem is not None and a in POINT_ACTIONS + ("type",):
        out["element"] = elem

    if a in POINT_ACTIONS and elem is not None and not (a == "scroll" and "x" in step):
        if a == "scroll":
            out["amount"] = int(float(step.get("amount", -5)))
    elif a in POINT_ACTIONS:
        if "x" in step and "y" in step:
            x, y = step["x"], step["y"]
        elif "coordinate" in step or "point_2d" in step or "point" in step:
            x, y = step.get("coordinate") or step.get("point_2d") or step.get("point")
        elif "bbox_2d" in step:
            x1, y1, x2, y2 = step["bbox_2d"]
            x, y = (x1 + x2) / 2, (y1 + y2) / 2
        elif a == "scroll":
            x, y = scale / 2, scale / 2   # scroll the middle of the screen
        else:
            raise ValueError(f"{a} without coordinates: {step}")
        out["x"] = min(max(float(x) / scale * 1000, 0), 1000)
        out["y"] = min(max(float(y) / scale * 1000, 0), 1000)
        if a == "scroll":
            amount = step.get("amount", step.get("clicks"))
            if amount is None:   # {"direction": "down"} style
                amount = 5 if str(step.get("direction", "down")).lower() == "up" else -5
            out["amount"] = int(float(amount))
    elif a == "type":
        out["text"] = str(step.get("text", step.get("content", "")))
    elif a == "key":
        keys = step.get("keys", step.get("key", []))
        if isinstance(keys, str):
            keys = keys.split("+")
        out["keys"] = [k.strip().lower() for k in keys]
    elif a == "open":
        target = str(step.get("target", step.get("url", step.get("app", step.get("text", ""))))).strip()
        if not target:
            raise ValueError(f"open without target: {step}")
        out["target"] = target
    elif a == "wait":
        out["seconds"] = min(float(step.get("seconds", 1)), 10)
    elif a == "done":
        out["evidence"] = str(step.get("evidence", out["why"]))
        out["say"] = str(step.get("say", step.get("text", "")))
    else:
        raise ValueError(f"unknown action: {step}")
    return out


def describe(step):
    """Short human/model-readable line for the history."""
    a = step["action"]
    where = step.get("target_label") or (
        f"({step['x']:.0f},{step['y']:.0f})" if "x" in step else "")
    if a in POINT_ACTIONS:
        extra = f" amount={step['amount']}" if a == "scroll" else ""
        return f"{a} {where}{extra}: {step['why']}"
    if a == "type":
        return f"typed {step['text']!r}" + (f" into {where}" if "x" in step else "")
    if a == "key":
        return f"pressed {'+'.join(step['keys'])}"
    if a == "open":
        return f"opened {step['target']}"
    if a == "wait":
        return f"waited {step['seconds']}s"
    return a


def is_risky(step):
    if step.get("risky"):
        return True
    if step["action"] == "key" and step["keys"] in (["alt", "f4"], ["delete"], ["shift", "delete"]):
        return True
    blob = " ".join(str(step.get(k, "")) for k in ("why", "text", "target", "target_label"))
    return bool(RISKY_WORDS.search(blob))


def ask_json(backend, prompt, jpg, system=SYSTEM):
    last_err = None
    for _ in range(2):   # small models sometimes babble; give them one retry
        raw = backend.ask(prompt, jpg, system)
        try:
            return extract_json(raw)
        except ValueError as e:
            last_err = e
            print(f"  bad reply, retrying: {e}")
    raise last_err


def decide(backend, goal, history, notes, jpg, elements=(), mon=None, plan=(), done_in_plan=0):
    lines = "\n".join(f"{i+1}. {describe(s)}" for i, s in enumerate(history)) or "none"
    prompt = f"Goal: {goal}\nActions ALREADY DONE (they worked, never repeat them):\n{lines}\n"
    if plan:
        steps = "\n".join(f"{'[x]' if i < done_in_plan else '[ ]'} {p}" for i, p in enumerate(plan))
        nxt = plan[done_in_plan] if done_in_plan < len(plan) else "check the goal is met, then done"
        prompt += f"Plan:\n{steps}\nNEXT STEP: {nxt}\n"
    if notes:
        prompt += "Notes:\n" + "\n".join(notes) + "\n"
    if elements:
        prompt += "Boxed elements on screen:\n" + ui.listing(elements) + "\n"
    prompt += "The screenshot shows the screen NOW. What is the next action?"
    last_err = None
    for _ in range(2):
        try:
            system = SYSTEM if elements else SYSTEM_PIXELS
            step = normalize(ask_json(backend, prompt, jpg, system), backend.scale)
            return resolve(step, elements, mon) if mon else step
        except (ValueError, TypeError) as e:
            last_err = e
            print(f"  bad action, retrying: {e}")
    raise last_err


def make_plan(backend, goal, notes, jpg, elements):
    prompt = f"Goal: {goal}\n"
    if notes:
        prompt += "\n".join(notes) + "\n"
    if elements:
        prompt += "Boxed elements on screen:\n" + ui.listing(elements) + "\n"
    try:
        r = ask_json(backend, prompt, jpg, system=PLAN)
    except ValueError:
        return []
    plan = r.get("plan") or []
    return [str(x) for x in plan if str(x).strip()][:8] if isinstance(plan, list) else []


def answer(backend, question, jpg):
    r = ask_json(backend, question, jpg, system=ANSWER)
    return str(r.get("say") or r.get("answer") or r.get("text") or "")


def verify(backend, goal, history, jpg):
    """Second opinion on 'done'. Returns (complete, missing)."""
    lines = "; ".join(describe(s) for s in history) or "none"
    try:
        r = ask_json(backend, "Is the goal complete?", jpg,
                     system=VERIFY.format(goal=goal, history=lines))
    except ValueError:
        return True, ""   # can't tell: trust the agent rather than loop forever
    complete = r.get("complete")
    if isinstance(complete, str):
        complete = complete.lower() == "true"
    return bool(complete), str(r.get("missing", ""))

# ---------------------------------------------------------------- actions


URL_RE = re.compile(r"^(https?://|www\.)|^[\w-]+(\.[\w-]+)+(/|$)", re.I)


def open_target(target, trusted=False):
    if trusted:   # from skills.py tables, not from the model
        try:
            os.startfile(target)
            return
        except OSError:
            pass
    if URL_RE.match(target):
        url = target if target.lower().startswith("http") else "https://" + target
        os.startfile(url)   # default browser
        return
    # App by name. Only bare names (no paths) so the model can't run arbitrary files.
    name = target.strip().strip('"')
    if re.fullmatch(r"[\w .+-]{1,60}", name):
        try:
            os.startfile(name)   # works for anything on PATH / in App Paths (chrome, notepad...)
            return
        except OSError:
            pass
    # Fallback: Start menu search (Store apps like Spotify, WhatsApp, Settings).
    pyautogui.press("win")
    time.sleep(0.8)
    paste_text(name)
    time.sleep(1.0)
    pyautogui.press("enter")


def paste_text(text):
    old = None
    try:
        old = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.2)
    if old is not None:
        pyperclip.copy(old)


def type_text(text):
    enter = text.endswith("\n")
    body = text[:-1] if enter else text
    if len(body) <= 2:
        pyautogui.write(body, interval=0.05)
    else:
        # Clipboard paste: pyautogui.write drops characters in busy apps and can't type
        # non-ASCII (Hindi, emoji) at all.
        paste_text(body)
    if enter:
        pyautogui.press("enter")


def act(step, mon):
    a = step["action"]
    if a in POINT_ACTIONS:
        x = mon["left"] + step["x"] / 1000 * mon["width"]
        y = mon["top"] + step["y"] / 1000 * mon["height"]
        if a == "click":
            pyautogui.click(x, y)
        elif a == "double_click":
            pyautogui.doubleClick(x, y)
        elif a == "right_click":
            pyautogui.rightClick(x, y)
        else:
            pyautogui.moveTo(x, y)
            pyautogui.scroll(step["amount"] * 120)   # Windows: 120 = one wheel notch
    elif a == "type":
        if "x" in step:   # type into a specific field: click it first
            pyautogui.click(mon["left"] + step["x"] / 1000 * mon["width"],
                            mon["top"] + step["y"] / 1000 * mon["height"])
            time.sleep(0.3)
        type_text(step["text"])
    elif a == "key":
        pyautogui.hotkey(*step["keys"])
    elif a == "open":
        open_target(step["target"])
    elif a == "wait":
        esc.sleep(step["seconds"])

# ---------------------------------------------------------------- loop


def keyboard_confirm(step):
    return input("Enter = do it, n = skip/stop: ").strip().lower() != "n"


def log_run(record):
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def window_title(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def sensitive_window():
    """Title of the target window if it looks like secrets/money, else ''."""
    hwnd = target_hwnd or user32.GetForegroundWindow()
    title = window_title(hwnd) if hwnd else ""
    return title if SENSITIVE_TITLE.search(title) else ""


def wait_for_change(before, old_windows, timeout=8.0):
    """After launching something, wait for its window and make sure it is in front.

    A brand-new top-level window wins (Windows often launches it in the background).
    Otherwise accept a foreground change that holds for a second (e.g. a new browser tab).
    """
    global target_hwnd
    end = time.time() + timeout
    changed_since = None
    while time.time() < end:
        esc.check()
        new = [w for w in top_windows() if w not in old_windows and w != console_hwnd]
        if new:
            esc.sleep(0.6)   # let it finish creating
            force_foreground(new[0])
            target_hwnd = new[0]
            break
        h = user32.GetForegroundWindow()
        if h and h != console_hwnd and (h, window_title(h)) != before:
            changed_since = changed_since or time.time()
            if time.time() - changed_since > 1.0:
                target_hwnd = h
                break
        else:
            changed_since = None
        time.sleep(0.15)
    esc.sleep(1.2)   # page / app content still loading


def signature(step):
    a = step["action"]
    if a in POINT_ACTIONS:
        return (a, round(step["x"] / 25), round(step["y"] / 25))
    return (a, step.get("text"), tuple(step.get("keys", ())), step.get("target"))


def run(goal, backend, confirm="all", confirm_fn=keyboard_confirm, ask_success=True,
        max_steps=MAX_STEPS, source="typed", use_skills=True, use_plan=True):
    """Run one goal. Returns {"result", "say", "steps"}.

    confirm: "all" | "risky" | "none". confirm_fn(step) -> bool decides on prompts.
    Type/key actions into a window titled like .env / password / bank are always confirmed.
    """
    global console_hwnd, target_hwnd
    console_hwnd = user32.GetForegroundWindow()
    target_hwnd = None
    history, notes, times = [], [], []
    result, say, rejects, repeats, fast = "step_limit", "", 0, 0, None
    plan, plan_start = [], 0
    print(f"Backend: {backend.name} / {backend.model}   (Esc = stop)")
    esc.arm()
    try:
        if QUESTION_RE.match(goal):
            jpg, _, _ = screenshot(SHOT_WIDTH[backend.name])
            t0 = time.time()
            say = answer(backend, goal, jpg)
            times.append(round(time.time() - t0, 1))
            result = "answered"
            max_steps = 0   # skip the action loop

        fast = skills.finalize(skills.plan(goal)) if use_skills and max_steps else None
        if fast:
            # Deterministic first step: no model, no guessing.
            print(f"[fast] {fast.label} -> {fast.target}")
            before = user32.GetForegroundWindow(), window_title(user32.GetForegroundWindow())
            old_windows = set(top_windows())
            open_target(fast.target, trusted=True)
            history.append({"action": "open", "target": fast.target, "why": fast.label})
            wait_for_change(before, old_windows)
            remember_target()
            if fast.rest:
                notes.append(f"Already done for you: {fast.label}. "
                             f"Remaining part of the goal: {fast.rest}")
            else:
                result, say, max_steps = "done", f"Done: {fast.label}.", 0

        for i in range(max_steps):
            esc.check()
            focus_target()
            jpg, mon, elements = screenshot(SHOT_WIDTH[backend.name], marks=USE_MARKS)
            t0 = time.time()
            if i == 0 and use_plan:
                plan = make_plan(backend, goal, notes, jpg, elements)
                plan_start = len(history)
                print(f"  plan: {plan}")
            try:
                step = decide(backend, goal, history, notes, jpg, elements, mon,
                              plan, len(history) - plan_start)
            except (ValueError, TypeError) as e:
                # One unusable reply shouldn't kill the task: tell the model and go on.
                times.append(round(time.time() - t0, 1))
                notes.append(f"Your previous reply was invalid ({str(e)[:120]}). Follow the JSON format.")
                continue
            times.append(round(time.time() - t0, 1))
            print(f"[{i+1}] {step}  ({times[-1]}s)")
            esc.check()

            if step["action"] == "done":
                # Don't trust "done" blindly: small models say it after merely typing.
                if history and rejects < MAX_VERIFY_REJECTS:
                    complete, missing = verify(backend, goal, history, jpg)
                    if not complete:
                        rejects += 1
                        note = f"You said done, but a check says it is NOT complete: {missing or 'look again'}."
                        print(f"  verifier: not done ({missing})")
                        notes.append(note)
                        continue
                result, say = "done", step.get("say") or ""
                break

            # Stuck detection: the same click/type/open again means the last one didn't help.
            if history and step["action"] not in ("scroll", "key", "wait") \
                    and signature(step) == signature(history[-1]):
                repeats += 1
                if repeats >= 2:
                    result, say = "stuck", "I'm stuck, the same action isn't working."
                    print("  stuck: same action repeated, giving up")
                    break
                # Maybe the goal is already met and the model just can't tell.
                complete, missing = verify(backend, goal, history, jpg)
                if complete:
                    result, say = "done", "Done."
                    print("  repeat, but verifier says the goal is complete")
                    break
                notes.append(f"You just repeated '{describe(step)}' but the last time it did not "
                             f"complete the goal. Still missing: {missing or 'unknown'}. Do something DIFFERENT.")
                print("  repeat: asking for a different action")
                continue
            repeats = 0

            secret = sensitive_window() if step["action"] in ("type", "key") else ""
            need = confirm == "all" or bool(secret) or (confirm == "risky" and is_risky(step))
            if need:
                if secret:
                    print(f"  SENSITIVE WINDOW: {secret!r}")
                elif confirm == "risky":
                    print(f"  RISKY: {describe(step)}")
                if not confirm_fn(step):
                    result, say = "stopped", "Okay, I stopped."
                    break
            focus_target()
            if step["action"] == "open":
                fg = user32.GetForegroundWindow()
                before, old_windows = (fg, window_title(fg)), set(top_windows())
                act(step, mon)
                wait_for_change(before, old_windows)
            else:
                act(step, mon)
                esc.sleep(1.0)
            history.append(step)
            remember_target()
        else:
            if result == "step_limit" and history:
                focus_target()
                jpg, _, _ = screenshot(SHOT_WIDTH[backend.name])
                if verify(backend, goal, history, jpg)[0]:
                    result, say = "done", "Done."
                else:
                    print("Hit step limit.")
                    say = "I ran out of steps before finishing."
    except Stopped:
        result, say = "stopped", "Stopped."
        print("Stopped (Esc).")
    except pyautogui.FailSafeException:
        result, say = "stopped", "Stopped by failsafe."
        print("Stopped (mouse in corner).")
    except Exception as e:
        result = f"error: {type(e).__name__}: {e}"
        say = "Something went wrong."
        print(result)
    finally:
        esc.disarm()

    ok = None
    if ask_success:
        # Ask the human whether it actually worked: "done" from the model isn't proof.
        ok = input("Did it actually complete the goal? (y/n, Enter = skip): ").strip().lower()
        ok = {"y": True, "n": False}.get(ok)
    log_run({
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "backend": backend.name,
        "model": backend.model, "goal": goal, "source": source, "result": result,
        "success": ok, "steps": len(history), "fast_path": fast.label if fast else None,
        "verify_rejects": rejects, "step_times": times,
    })
    return {"result": result, "say": say, "steps": len(history)}


def main():
    p = argparse.ArgumentParser(description="mini-skydive computer agent (typed goals)")
    p.add_argument("--backend", choices=["gemini", "local"],
                   default=os.environ.get("BACKEND", "gemini"))
    p.add_argument("--model", help="override the model name")
    p.add_argument("--confirm", choices=["all", "risky", "none"], default="all")
    p.add_argument("--no-confirm", action="store_true", help="same as --confirm none")
    p.add_argument("--max-steps", type=int, default=MAX_STEPS)
    p.add_argument("--no-marks", action="store_true", help="no UI-element boxes (pixel guessing only)")
    p.add_argument("goal", nargs="?", help="the task; asked interactively if left out")
    args = p.parse_args()

    global USE_MARKS
    USE_MARKS = not args.no_marks
    backend = make_backend(args.backend, args.model)
    out = run(args.goal or input("What should I do? "), backend,
              confirm="none" if args.no_confirm else args.confirm, max_steps=args.max_steps)
    if out["say"]:
        print(out["say"])
    print(f"Logged to {LOG_FILE}")


if __name__ == "__main__":
    main()
