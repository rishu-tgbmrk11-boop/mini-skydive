"""Offline tests (no screen, no model): python -m pytest tests  or  python tests/test_parsing.py"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agent import QUESTION_RE, URL_RE, extract_json, is_risky, normalize  # noqa: E402
from skills import plan  # noqa: E402
from voice import EXIT, parse_yes, strip_wake  # noqa: E402


def test_extract_json_ignores_think_and_fences():
    raw = '<think>hmm</think>```json\n{"action": "done", "say": "ok"}\n```'
    assert extract_json(raw) == {"action": "done", "say": "ok"}


def test_mai_ui_format_and_scale():
    s = normalize({"name": "click", "arguments": {"coordinate": [999, 0]}}, 999)
    assert s["action"] == "click" and s["x"] == 1000 and s["y"] == 0


def test_aliases():
    assert normalize({"action": "open_url", "url": "youtube.com"}, 1000)["target"] == "youtube.com"
    assert normalize({"action": "say", "text": "hi"}, 1000)["say"] == "hi"
    assert normalize({"action": "scroll", "direction": "up"}, 1000)["amount"] == 5


def test_risky():
    click = lambda why: normalize({"action": "click", "x": 1, "y": 1, "why": why}, 1000)  # noqa: E731
    assert is_risky(click("click the Send button"))
    assert not is_risky(click("open chrome"))
    assert is_risky(normalize({"action": "key", "keys": "alt+f4"}, 1000))


def test_url_and_question_detection():
    assert URL_RE.match("youtube.com") and URL_RE.match("https://x.com/a")
    assert not URL_RE.match("notepad") and not URL_RE.match("google chrome")
    assert QUESTION_RE.match("what time is it?") and not QUESTION_RE.match("open notepad")


def test_wake_and_yes():
    assert strip_wake("Hey Sky Drive, open YouTube.") == "open YouTube."
    assert strip_wake("sky dive") == ""
    assert strip_wake("open notepad") is None
    assert parse_yes("haan kar do") and not parse_yes("no, don't") and not parse_yes("hmm")
    assert EXIT.match("band karo")


def test_skills():
    p = plan("Open Notepad and type hello from skydive.")
    assert p.target == "notepad" and p.rest == "type hello from skydive"
    p = plan("open Chrome and search for IIT Patna")
    assert p.target == "https://www.google.com/search?q=IIT+Patna" and not p.rest
    p = plan("play lofi music on YouTube")
    assert "search_query=lofi+music" in p.target and "first video" in p.rest
    p = plan("open youtube and play arijit singh songs")
    assert "search_query=arijit+singh+songs" in p.target and "first video" in p.rest
    assert plan("open iitp.ac.in").target == "https://iitp.ac.in"
    assert plan("open settings").target == "ms-settings:"
    assert plan("search for weather in patna").target.endswith("q=weather+in+patna")
    assert plan("open my resume file") is None          # unknown: agent handles it
    assert plan("type hello") is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
