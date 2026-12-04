#!/usr/bin/env python3
"""The dock's blame in headless Tern, on a generated git repository (no private repos needed).

The fixture: a.ts (3,000 lines by Ada), c.ts (20,000 lines by Cy, so its blame takes a while),
d.ts (200 lines by Dee), then Bob's commit, the one diffed (`dft --tab HEAD~1..HEAD`): it deletes
a.ts lines 3-5, changes every 40th line of a.ts and one line each of c.ts and d.ts.

- hold: j held at a fast macOS key repeat (225 ms, then every 30 ms) over a.ts. Prints the Lua time per
  key and the frame times (`perf since`), and checks that no blame was fetched or drawn while keys
  came faster than BLAME_DELAY_MS, only after the first press and the rest.
- right line: at rest the dock shows `git blame`'s commit for the cursor's line, an old-only row
  blamed at the old revision.
- cache: a file side is fetched once (one `git blame --porcelain` per file side); coming back
  shows its blame at once, before any timer.
- stale: a blame that lands after the cursor moved to another file is kept, not drawn: the dock
  never shows c.ts's author on d.ts.

Usage: blame.py [--viewer DIR] [--keys N] [--tmp PARENT] [--keep]
  DIR: the plugin checkout to load (default this one). Everything the run writes (the fixture
  repository, the headless sessions, the patched plugin copy) goes in a new temporary directory
  under PARENT (default the system's), removed at the end unless --keep.
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tern_headless  # noqa: E402
from tern_headless import Tern, quote  # noqa: E402

# The generated repository; set per run, inside that run's temporary directory.
FIX = Path()
# A fast macOS key repeat (InitialKeyRepeat 15, KeyRepeat 2: units of 15 ms).
FIRST_REPEAT_MS, REPEAT_MS = 225, 30


def git(*a: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *a], cwd=FIX, env={**os.environ, **(env or {})}, check=True, capture_output=True, text=True).stdout


def who(name: str, date: str) -> dict:
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": f"{name.lower()}@example.com", "GIT_AUTHOR_DATE": f"{date}T12:00:00Z",
            "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": f"{name.lower()}@example.com", "GIT_COMMITTER_DATE": f"{date}T12:00:00Z"}


def build_fixture() -> None:
    FIX.mkdir()
    git("init", "-q", "-b", "main")
    files = {"a.ts": ("Ada", "2020-01-01", 3000), "c.ts": ("Cy", "2021-03-03", 20000), "d.ts": ("Dee", "2021-04-04", 200)}
    lines = {}
    for name, (author, date, n) in files.items():
        lines[name] = [f"export const {name[0]}{i} = {i};" for i in range(1, n + 1)]
        (FIX / name).write_text("\n".join(lines[name]) + "\n")
        git("add", name)
        git("commit", "-q", "-m", f"{author.lower()}: {name}", env=who(author, date))
    a = [l for i, l in enumerate(lines["a.ts"], 1) if i not in (3, 4, 5)]
    a = [l.replace(" = ", " = -") if n % 40 == 0 else l for n, l in enumerate(a, 1)]
    (FIX / "a.ts").write_text("\n".join(a) + "\n")
    for name, at in (("c.ts", 5000), ("d.ts", 150)):
        lines[name][at] = f"export const {name[0]}{at + 1} = 'bob';"
        (FIX / name).write_text("\n".join(lines[name]) + "\n")
    git("commit", "-q", "-am", "bob: edits", env=who("Bob", "2022-02-02"))


def expected(path: str, side: int, line: int) -> str:
    """The dock line for `line` of `path` on `side` (1 old: HEAD~1, 2 new: HEAD), from git itself."""
    out = git("blame", "--porcelain", "-L", f"{line},{line}", "HEAD~1" if side == 1 else "HEAD", "--", path)
    sha = out.split()[0]
    info = dict(l.split(" ", 1) for l in out.splitlines()[1:] if " " in l and not l.startswith("\t"))
    date = time.strftime("%Y-%m-%d", time.gmtime(int(info["author-time"])))
    return f"{sha[:8]} {info['author']} {date} {info['summary']}"


def pct(xs: list[float], p: float) -> float | None:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(len(xs) * p))], 2) if xs else None


class Viewer:
    def __init__(self, t: Tern):
        self.t = t
        self.mark = t.log_mark()
        self.file = ""

    def open(self) -> None:
        t = self.t
        t.settle("tab 1")
        t.ctl(f"run {quote('cd ' + str(FIX) + '; dft --tab HEAD~1..HEAD')}", timeout=60)
        deadline = time.time() + 60
        while not any(e.get("ev") == "loaded" for e in self.events()):
            if time.time() > deadline:
                raise TimeoutError("the viewer did not load")
            t.pump()
        t.pump()

    def events(self, ev: str | None = None, since: int | None = None) -> list[dict]:
        out = Tern.metrics(self.t.log_since(self.mark if since is None else since))
        return [e for e in out if ev is None or e.get("ev") == ev]

    def key(self, k: str, wait_ms: int = 0) -> None:
        self.t.ok(f"type {quote(k)}" if len(k) == 1 else f"key {k}")
        if wait_ms:
            self.t.ctl(f"wait {wait_ms}")

    def cursor(self) -> tuple[str, int, int] | None:
        """(file, side, line) of the cursor's row as drawn: its new line if it has one, else its old one.
        Read once the drawing holds still (the key is handled on the plugin's worker, in real time)."""
        prev = None
        deadline = time.time() + 2
        while True:
            self.t.pump(0.02)
            nodes = self.t.nodes(".dv-cur")
            now = json.dumps([[n.get("class"), n.get("text")] for n in nodes])
            if now == prev or time.time() > deadline:
                break
            prev = now
        head = [n for n in nodes if "dv-hd" in (n.get("class") or "")]
        if head:
            self.file = (head[0].get("text") or "").split()[1]
            return None
        old = next((n.get("text") for n in nodes if "dv-ga" in (n.get("class") or "")), None)
        new = next((n.get("text") for n in nodes if "dv-ln2" in (n.get("class") or "")), None)
        if new:
            return self.file, 2, int(new)
        digits = "".join(ch for ch in (old or "") if ch.isdigit())
        return (self.file, 1, int(digits)) if digits else None

    def rest(self) -> str:
        """Lets the cursor rest past BLAME_DELAY_MS and any fetch land; the dock's second line."""
        self.t.ctl("wait 200")
        deadline = time.time() + 10
        while time.time() < deadline:
            self.t.pump(0.05)
            line = self.dock2()
            if line and not line.startswith("blame: …"):
                break
            self.t.ctl("wait 50")
        return self.dock2()

    def dock2(self) -> str:
        return " ".join(self.t.dock()[1].split())

    def to_file(self, name: str) -> tuple[str, int, int]:
        """The cursor on the first code row of file `name` (`}` to its header, then j past folds)."""
        self.key("g")
        self.cursor()
        while self.file != name:
            self.key("}")
            self.cursor()
        for _ in range(10):
            self.key("j")
            c = self.cursor()
            if c:
                return c
        raise RuntimeError(f"no code row in {name}")


def hold(v: Viewer, n: int, fails: list) -> dict:
    t = v.t
    v.key("g", 400)
    v.cursor()
    mark = t.log_mark()
    t.ok("perf mark")
    # Each key waits in simulated time (plugin timers) and in real time (the plugin's worker and
    # its processes run in real time): sent faster, keys queue and the timers outrun them.
    v.key("j", FIRST_REPEAT_MS)
    time.sleep(FIRST_REPEAT_MS / 1000)
    first = v.cursor()
    during = t.log_mark()
    for _ in range(n - 1):
        v.key("j", REPEAT_MS)
        time.sleep(REPEAT_MS / 1000)
    perf = t.ctl("perf since")
    repeat_events = v.events(since=during)
    last = v.cursor()
    v.rest()
    keys = [e["ms"] for e in v.events("key", since=mark)]
    blames = v.events("blame", since=mark)
    out = {
        "keys": len(keys),
        "lua_key_ms": {"p50": pct(keys, 0.5), "p95": pct(keys, 0.95), "max": pct(keys, 1)},
        "views": len(v.events("view", since=mark)),
        "frame_cpu_ms": {k: perf.get("cpu", {}).get(k) for k in ("p50", "p95", "max")},
        "frames": perf.get("frames"),
        "blame_fetches": [(e.get("file"), e.get("side"), e.get("shown")) for e in blames],
        "blame_drawn_during_repeat": sum(1 for e in repeat_events if e.get("ev") == "blame" and e.get("shown")),
    }
    # The first press is followed by FIRST_REPEAT_MS (past BLAME_DELAY_MS), so one fetch may start
    # there; the repeats come every REPEAT_MS and start none: at most that one, and the rest's.
    allowed = {(first[0], first[1]) if first else None, (last[0], last[1]) if last else None}
    names = {1: "a.ts", 2: "c.ts", 3: "d.ts"}
    started = [(names.get(e.get("file"), e.get("file")), e.get("side")) for e in blames]
    if len(started) > 2 or any(s not in allowed for s in started):
        fails.append({"check": "hold_fetches", "fetched": started, "allowed": sorted(map(str, allowed))})
    if out["blame_drawn_during_repeat"] > 1:
        fails.append({"check": "hold_drawn", "drawn": out["blame_drawn_during_repeat"]})
    return out


def right_line(v: Viewer, fails: list) -> None:
    v.key("g", 50)
    # An old-only row (a.ts line 3, deleted), an unchanged row and a changed one (new line 40).
    targets = {"old-only": lambda c: c[1] == 1, "unchanged": lambda c: c[1] == 2 and c[2] % 40 != 0, "changed": lambda c: c[1] == 2 and c[2] % 40 == 0}
    for name, ok in targets.items():
        for _ in range(400):
            v.key("j")
            c = v.cursor()
            if c and c[0] == "a.ts" and ok(c):
                break
        else:
            fails.append({"check": f"right_line_{name}", "error": "row not found"})
            continue
        got, want = v.rest(), expected(*c)
        if got != want:
            fails.append({"check": f"right_line_{name}", "cursor": c, "got": got, "want": want})


def cache_and_stale(v: Viewer, fails: list) -> None:
    t = v.t
    a = v.to_file("a.ts")
    v.rest()
    mark = t.log_mark()
    # Stale: rest on c.ts long enough for its fetch to start, then move to d.ts before it lands.
    c = v.to_file("c.ts")
    t.ctl("wait 160")
    d = v.to_file("d.ts")
    seen: list[str] = []
    deadline = time.time() + 15
    while time.time() < deadline and not any(e.get("side") == c[1] and e.get("file") == 2 for e in v.events("blame", since=mark)):
        t.pump(0.05)
        seen.append(v.dock2())
    seen.append(v.rest())
    blames = v.events("blame", since=mark)
    c_fetch = [e for e in blames if e.get("file") == 2]
    if not c_fetch:
        fails.append({"check": "stale_fetch", "error": "c.ts was never fetched", "blames": blames})
    elif c_fetch[0].get("shown"):
        fails.append({"check": "stale_race", "error": "c.ts's blame landed before the cursor left (inconclusive)"})
    # On d.ts the dock says loading or d.ts's own blame: never c.ts's, nor that of the a.ts line rested on before.
    wrong = sorted({s for s in seen if s not in ("blame: …", expected(*d))})
    if wrong:
        fails.append({"check": "stale_drawn", "seen": wrong})
    if seen[-1] != expected(*d):
        fails.append({"check": "stale_final", "got": seen[-1], "want": expected(*d)})
    # Cache: back on c.ts and a.ts, the dock shows their blame at once, with no fetch.
    mark = t.log_mark()
    for name, cur in (("c.ts", c), ("a.ts", a)):
        v.to_file(name)
        now = v.dock2()
        if now != expected(*cur):
            fails.append({"check": f"cache_{name}", "got": now, "want": expected(*cur)})
    t.ctl("wait 300")
    t.pump(0.3)
    refetched = v.events("blame", since=mark)
    if refetched:
        fails.append({"check": "cache_refetch", "fetched": refetched})


def evict(viewer: Path, work: Path, fails: list) -> None:
    """A full cache drops a file side, never the cursor's: with room for 2 (a copy of the plugin with
    BLAME_CACHE = 2), a.ts and d.ts are cached, c.ts's fetch starts, the cursor goes back to a.ts
    (a cache hit: no fetch armed), then c.ts's blame lands. a.ts must still show its blame on the
    next redraw, with no fetch."""
    copy = work / "evict-viewer"
    shutil.copytree(viewer, copy, ignore=shutil.ignore_patterns(".jj", ".git", "test", "__pycache__"))
    host = copy / "host.luau"
    src = host.read_text()
    if "local BLAME_CACHE = 64\n" not in src:
        fails.append({"check": "evict_setup", "error": "BLAME_CACHE = 64 not found in host.luau"})
        return
    host.write_text(src.replace("local BLAME_CACHE = 64\n", "local BLAME_CACHE = 2\n"))
    tern_headless.VIEWER = copy
    t = Tern(work / "tern-evict")
    t.start()
    try:
        v = Viewer(t)
        v.open()
        a = v.to_file("a.ts")
        v.rest()
        v.to_file("d.ts")
        v.rest()
        mark = t.log_mark()
        v.to_file("c.ts")
        t.ctl("wait 160")
        # Back to a.ts's first code row (to_file's path) with no reads between, before c.ts lands.
        v.key("g")
        v.key("j")
        v.file = "a.ts"
        if v.cursor() != a or v.dock2() != expected(*a):
            fails.append({"check": "evict_setup", "error": "a.ts was not shown from the cache", "dock": v.dock2()})
            return
        deadline = time.time() + 15
        while time.time() < deadline and not any(e.get("file") == 2 for e in v.events("blame", since=mark)):
            t.pump(0.05)
        c = [e for e in v.events("blame", since=mark) if e.get("file") == 2]
        if not c or c[0].get("shown"):
            fails.append({"check": "evict_race", "error": "c.ts's blame never landed, or landed before the cursor left", "c": c})
            return
        # A redraw with the cursor in place: sideways and back.
        v.key("l")
        v.key("h")
        v.cursor()
        if v.dock2() != expected(*a):
            fails.append({"check": "evict_current_dropped", "got": v.dock2(), "want": expected(*a)})
        t.ctl("wait 300")
        t.pump(0.3)
        # Over the whole run (the log is written behind, so a mark can precede earlier lines): one fetch.
        a_fetches = [e for e in v.events("blame") if e.get("file") == 1]
        if len(a_fetches) != 1:
            fails.append({"check": "evict_refetch", "a_fetches": len(a_fetches), "blames": [(e.get("file"), e.get("side"), e.get("shown")) for e in v.events("blame")]})
    finally:
        t.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--viewer", default=str(HERE.parent))
    ap.add_argument("--keys", type=int, default=150)
    ap.add_argument("--tmp", default=tempfile.gettempdir(), help="parent of the run's new temporary directory")
    ap.add_argument("--keep", action="store_true", help="keep the temporary directory (its path is printed)")
    ap.add_argument("--hold-only", action="store_true", help="only time the hold (runs on builds without the blame metric)")
    a = ap.parse_args()
    viewer = Path(a.viewer).resolve()
    tern_headless.VIEWER = viewer
    global FIX
    with tempfile.TemporaryDirectory(prefix="dft-blame-", dir=a.tmp, delete=not a.keep) as tmp:
        work = Path(tmp)
        FIX = work / "repo"
        build_fixture()
        t = Tern(work / "tern")
        t.start()
        fails: list = []
        try:
            t.ok("perf on")
            v = Viewer(t)
            v.open()
            report = {"viewer": str(viewer), "hold": hold(v, a.keys, [] if a.hold_only else fails)}
            if not a.hold_only:
                right_line(v, fails)
                cache_and_stale(v, fails)
        finally:
            t.stop()
        if not a.hold_only:
            evict(viewer, work, fails)
        if a.keep:
            report["kept"] = str(work)
    report["fails"] = fails
    print(json.dumps(report, indent=1))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
