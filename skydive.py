"""
mini-skydive: talk to your laptop, it does the task.

    python skydive.py                      # press Enter, speak a command
    python skydive.py --wake               # hands-free: "Skydive, open YouTube and play lofi"
    python skydive.py --backend gemini     # cloud model instead of local Ollama
    python skydive.py --text               # type commands (no mic), still speaks back

Hindi / Hinglish works: Whisper translates speech to English before the agent sees it.
Say "exit" / "band karo" to quit. Press Esc while it works to stop the current task.
Risky actions (send, delete, buy...) are always confirmed by voice ("yes" / "haan").
"""

import argparse
import os
import sys

import agent
from agent import describe, make_backend, run
from voice import EXIT, Ear, Mouth, parse_yes, strip_wake


def main():
    p = argparse.ArgumentParser(description="voice-controlled computer agent")
    p.add_argument("--backend", choices=["gemini", "local"], default=os.environ.get("BACKEND", "local"))
    p.add_argument("--model", help="override the vision model name")
    p.add_argument("--wake", action="store_true", help="always listen for 'Skydive, ...'")
    p.add_argument("--text", action="store_true", help="type commands instead of speaking")
    p.add_argument("--whisper", default="small", help="tiny | base | small | medium (small fits next to the VLM)")
    p.add_argument("--cpu-whisper", action="store_true", help="run Whisper on CPU to save VRAM")
    p.add_argument("--no-translate", action="store_true", help="keep the spoken language as-is")
    p.add_argument("--confirm", choices=["all", "risky", "none"], default="risky")
    p.add_argument("--no-tts", action="store_true", help="don't speak replies")
    p.add_argument("--rate", action="store_true", help="ask y/n after each task (for model comparison logs)")
    p.add_argument("--max-steps", type=int, default=15)
    p.add_argument("--no-marks", action="store_true", help="no UI-element boxes (pixel guessing only)")
    args = p.parse_args()
    agent.USE_MARKS = not args.no_marks

    mouth = Mouth(enabled=not args.no_tts)
    ear = None if args.text else Ear(args.whisper, "cpu" if args.cpu_whisper else "cuda",
                                     translate=not args.no_translate)
    backend = make_backend(args.backend, args.model)
    if hasattr(backend, "warmup"):
        print("Loading the vision model...")
        backend.warmup()

    def confirm(step):
        q = f"Should I {describe(step)}? Say yes or no."
        mouth.say(q, wait=True)
        if ear:
            ans = ear.listen(timeout=6)
            if ans:
                return parse_yes(ans)
        return input("  (y/n): ").strip().lower().startswith("y")

    def get_command():
        if ear is None:
            return input("\nCommand> ").strip()
        if args.wake:
            while True:
                text = ear.listen()
                if not text:
                    continue
                cmd = strip_wake(text)
                if cmd is None:
                    continue              # not talking to us
                if cmd:
                    return cmd
                mouth.say("Haan?", wait=True)   # just the wake word: wait for the command
                cmd = ear.listen(timeout=8)
                if cmd:
                    return cmd
        input("\n[Enter] then speak... ")
        return ear.listen(timeout=10)

    if ear:
        print("Calibrating mic, stay quiet for a second...")
        ear.calibrate()
    hint = "Say 'Skydive' and your command." if args.wake else "Press Enter and speak."
    mouth.say(f"Skydive ready. {hint}" if ear else "Skydive ready.", wait=True)

    while True:
        try:
            cmd = get_command()
        except (KeyboardInterrupt, EOFError):
            break
        if not cmd:
            if ear and not args.wake:
                mouth.say("I didn't catch that.")
            continue
        if EXIT.match(cmd):
            break
        print(f"\n>>> {cmd}")
        mouth.say("On it.")
        out = run(cmd, backend, confirm=args.confirm, confirm_fn=confirm,
                  ask_success=args.rate, max_steps=args.max_steps,
                  source="text" if ear is None else "voice")
        msg = out["say"] or {"done": "Done."}.get(out["result"], "I couldn't finish that.")
        mouth.say(msg, wait=True)

    mouth.say("Bye.", wait=True)


if __name__ == "__main__":
    sys.exit(main())
