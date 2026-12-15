"""
mini-skydive v0 — typed command -> screenshot -> Gemini decides -> pyautogui acts.
Run in regular Windows Python (not WSL).

Safety:
- Slam the mouse into any screen corner to abort (pyautogui FAILSAFE).
- Every action asks you to press Enter first (set CONFIRM = False once you trust it).
"""

import ctypes
import io
import json
import os
import time

import mss
import pyautogui
from PIL import Image
from google import genai
from google.genai import types

MODEL = "gemini-3.5-flash-lite"   # 2.5-flash is retired for new users; check AI Studio if this 404s too
MAX_STEPS = 10
CONFIRM = True
SHOT_WIDTH = 1280            # shrink screenshots for speed

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.3

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
user32 = ctypes.windll.user32

# The confirm prompt pulls focus back to this terminal, so remember the window
# the agent was working in and bring it back before each screenshot/action.
# Otherwise "type"/"key" actions land in the terminal instead of Chrome.
console_hwnd = None
target_hwnd = None


def focus_target():
    if target_hwnd and user32.IsWindow(target_hwnd):
        user32.SetForegroundWindow(target_hwnd)
        time.sleep(0.3)


def remember_target():
    global target_hwnd
    hwnd = user32.GetForegroundWindow()
    if hwnd and hwnd != console_hwnd:
        target_hwnd = hwnd

SYSTEM = """You control a Windows computer to complete the user's goal.
You get a screenshot each step. Reply with ONLY one JSON object, no markdown:
{"action": "click", "x": <0-1000>, "y": <0-1000>, "why": "..."}
{"action": "type", "text": "...", "why": "..."}
{"action": "key", "keys": ["ctrl", "l"], "why": "..."}
{"action": "wait", "seconds": 2, "why": "..."}
{"action": "done", "why": "..."}
x and y are normalized: 0 = left/top edge, 1000 = right/bottom edge.
One action per reply."""


def screenshot():
    with mss.MSS() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
    ratio = SHOT_WIDTH / img.width
    img = img.resize((SHOT_WIDTH, int(img.height * ratio)))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), mon


def ask_model(goal, history, png):
    prompt = f"Goal: {goal}\nActions so far: {history or 'none'}\nWhat next?"
    # Free tier often throws 503 (overloaded) / 429 (rate limit): retry with backoff.
    for attempt in range(5):
        try:
            resp = client.models.generate_content(
                model=MODEL,
                contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt],
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM,
                    response_mime_type="application/json",  # forces clean JSON, no ``` fences
                ),
            )
            break
        except genai.errors.APIError as e:
            if e.code not in (429, 500, 503) or attempt == 4:
                raise
            delay = 2 ** (attempt + 1)
            print(f"  Gemini busy ({e.code}), retrying in {delay}s...")
            time.sleep(delay)
    text = resp.text.strip().strip("`").removeprefix("json").strip()
    return json.loads(text)


def act(step, mon):
    a = step["action"]
    if a == "click":
        x = mon["left"] + step["x"] / 1000 * mon["width"]
        y = mon["top"] + step["y"] / 1000 * mon["height"]
        pyautogui.click(x, y)
    elif a == "type":
        pyautogui.write(step["text"], interval=0.02)
    elif a == "key":
        pyautogui.hotkey(*step["keys"])
    elif a == "wait":
        time.sleep(step.get("seconds", 1))


def run(goal):
    global console_hwnd
    console_hwnd = user32.GetForegroundWindow()
    history = []
    for i in range(MAX_STEPS):
        focus_target()
        png, mon = screenshot()
        t0 = time.time()
        step = ask_model(goal, history, png)
        print(f"[{i+1}] {step}  ({time.time()-t0:.1f}s)")
        if step["action"] == "done":
            print("Done.")
            return
        if CONFIRM and input("Enter = do it, n = stop: ").strip().lower() == "n":
            return
        focus_target()
        act(step, mon)
        history.append(step)
        time.sleep(1)
        remember_target()
    print("Hit step limit.")


if __name__ == "__main__":
    run(input("What should I do? "))
