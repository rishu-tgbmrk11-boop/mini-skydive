"""
Benchmark: run fixed tasks on the real desktop, check success automatically (UIA /
window titles, NOT the model's own "done"), clean up, print a table.

    python scripts/bench.py                       # local model, all tasks
    python scripts/bench.py --backend gemini
    python scripts/bench.py --only calc notepad --repeat 3
    python scripts/bench.py --no-skills --no-plan  # ablation: how much do they help?

It moves your mouse and types. Don't touch the laptop while it runs; Esc stops a task.
Windows it opens are closed afterwards (Notepad: "Don't save").
"""

import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import pyautogui  # noqa: E402
import uiautomation as auto  # noqa: E402

import agent  # noqa: E402


def fg_title():
    return agent.window_title(agent.user32.GetForegroundWindow())


def calc_display():
    for w in auto.GetRootControl().GetChildren():
        if w.Name == "Calculator":
            for c, _ in auto.WalkControl(w, maxDepth=12):
                if c.AutomationId == "CalculatorResults":
                    return c.Name
    return ""


TASKS = {
    "notepad": ("open notepad and type hello from skydive",
                lambda out: "hello from skydive" in fg_title()),
    "calc": ("open calculator and calculate 12 times 7",
             lambda out: calc_display().replace(" ", "").endswith("84")),
    "search": ("open Chrome and search for IIT Patna",
               lambda out: "IIT Patna" in fg_title() and "Google" in fg_title()),
    "youtube": ("play lofi music on youtube",
                # a video page, not the "lofi music - YouTube" results page
                lambda out: "YouTube" in fg_title()
                and not re.match(r"^(\(\d+\) )?lofi music - YouTube", fg_title())),
    "explorer": ("open file explorer and go to the Downloads folder",
                 lambda out: fg_title().startswith("Downloads")),
    "question": ("what time is it?",
                 lambda out: bool(re.search(r"\d{1,2}[:.]\d{2}", out["say"]))),
}


def cleanup(old_windows, task):
    """Close only what this task opened."""
    for h in agent.top_windows():
        if h in old_windows or h == agent.console_hwnd:
            continue
        try:
            w = auto.ControlFromHandle(h)
            w.GetWindowPattern().Close()
            time.sleep(0.8)
        except Exception as e:
            print(f"  cleanup: couldn't close {agent.window_title(h)!r}: {e}")
            continue
        try:   # Notepad may ask to save: press "Don't save" if that dialog appears
            dont = auto.ButtonControl(searchFromControl=w, Name="Don't save", searchDepth=8)
            if dont.Exists(1, 0.2):
                dont.Click(simulateMove=False)
        except Exception:
            pass   # window already gone
    if task in ("search", "youtube"):   # opened as a tab in an existing browser window
        t = fg_title()
        if "Chrome" in t or "Edge" in t:
            pyautogui.hotkey("ctrl", "w")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--backend", choices=["gemini", "local"], default="local")
    p.add_argument("--model")
    p.add_argument("--only", nargs="*", choices=list(TASKS))
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--no-skills", action="store_true")
    p.add_argument("--no-plan", action="store_true")
    p.add_argument("--no-marks", action="store_true")
    args = p.parse_args()

    agent.USE_MARKS = not args.no_marks
    backend = agent.make_backend(args.backend, args.model)
    rows = []
    for name in args.only or TASKS:
        goal, check = TASKS[name]
        for r in range(args.repeat):
            print(f"\n=== {name} #{r + 1}: {goal}")
            old = set(agent.top_windows())
            t = time.time()
            out = agent.run(goal, backend, confirm="none", ask_success=False, max_steps=10,
                            source="bench", use_skills=not args.no_skills, use_plan=not args.no_plan)
            secs = time.time() - t
            time.sleep(1.5)
            ok = bool(check(out))
            print(f"  -> {'PASS' if ok else 'FAIL'} ({out['result']}, {secs:.0f}s)")
            rows.append((name, ok, out["result"], out["steps"], secs))
            agent.log_run({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "backend": backend.name,
                           "model": backend.model, "goal": goal, "source": "bench-check",
                           "result": out["result"], "success": ok, "steps": out["steps"],
                           "step_times": [], "config": vars(args)})
            cleanup(old, name)
            time.sleep(1)

    print(f"\n{backend.name} / {backend.model}  skills={not args.no_skills} "
          f"plan={not args.no_plan} marks={not args.no_marks}")
    print(f"{'task':10} {'ok':>4} {'result':>10} {'steps':>5} {'secs':>5}")
    for name, ok, res, steps, secs in rows:
        print(f"{name:10} {'PASS' if ok else 'FAIL':>4} {res:>10} {steps:>5} {secs:>5.0f}")
    passed = sum(r[1] for r in rows)
    print(f"\n{passed}/{len(rows)} passed, avg {sum(r[4] for r in rows) / len(rows):.0f}s per task")


if __name__ == "__main__":
    main()
