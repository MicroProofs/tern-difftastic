"""A headless Tern (`tern serve`) with the dft viewer loaded, driven over its control socket.

`tern serve` loads no plugins of its own; `plugins fixtures` loads the folder
`$STENCIL_FIXTURE_ROOT/../plugins/fixtures`, so the session gets a fixture tree
whose only plugin is a link to the repository. Its config dir is private (marks the
viewer saves stay out of the real Tern), and its log has the plugin's info
lines (`dftv {...}` metrics) next to Tern's own warnings.
"""

import json
import os
import socket
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
VIEWER = HERE.parent
# The panes' PATH. Headless Tern gives its shell a temporary HOME, so the user's own folders are
# spelled out here; this checkout's bin/ comes first, so `dft` is the one under test.
PATH_PREFIX = ":".join([str(VIEWER / "bin"), "/opt/homebrew/bin", *(str(Path.home() / d) for d in (".local/bin", ".bun/bin", ".cargo/bin"))])


def quote(text: str) -> str:
    """A scenario-syntax string argument."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'


def shell_word(word: str) -> str:
    import re

    return word if re.fullmatch(r"[\w@%+=:,./-]+", word) else "'" + word.replace("'", "'\\''") + "'"


class Tern:
    def __init__(self, base: Path, width: int = 1280, height: int = 800):
        self.base = base
        self.sock_path = str(base / "ctl.sock")
        self.log_path = base / "logs" / "tern-serve.log"
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self.buf = b""
        self.log_offset = 0
        self.size = (width, height)

    def start(self) -> None:
        b = self.base
        for d in ("crates/tern", "crates/plugins/fixtures", "logs", "cfg", "shots"):
            (b / d).mkdir(parents=True, exist_ok=True)
        fixtures = b / "crates/plugins/fixtures"
        # test/fixtures (the dft-probe plugin replay.py reads documents with) is local only.
        probes = sorted((HERE / "fixtures").iterdir()) if (HERE / "fixtures").is_dir() else []
        for name, target in [("dft-viewer", VIEWER), *((p.name, p) for p in probes if (p / "plugin.toml").exists())]:
            link = fixtures / name
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(target)
        if self.log_path.exists():
            self.log_path.unlink()
        if os.path.exists(self.sock_path):
            os.unlink(self.sock_path)
        env = {
            **os.environ,
            "STENCIL_FIXTURE_ROOT": str(b / "crates/tern"),
            "STENCIL_LOG_DIR": str(b / "logs"),
            "TERN_CONFIG_DIR": str(b / "cfg"),
            "STENCIL_LOG": "warn,stencil=info,tern::plugin=info",
            # The panes' shell: the PATH line below is bash syntax, whatever the login shell is.
            "SHELL": "/bin/bash",
        }
        self.proc = subprocess.Popen(
            ["tern", "serve", "--control", self.sock_path, "--out", str(b / "shots")],
            env=env, stdout=subprocess.DEVNULL, stderr=open(b / "logs/serve.stderr", "wb"),
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.sock_path)
                self.sock = s
                break
            except OSError:
                time.sleep(0.1)
        if self.sock is None:
            raise RuntimeError("tern serve did not open its control socket")
        # The setup is a scenario file, run as `tern ctl --file` does it: one command per reply.
        r = subprocess.run(["tern", "ctl", "--control", self.sock_path, "--file", str(HERE / "scenarios/setup.txt")],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or '"ok":false' in r.stdout:
            raise RuntimeError(f"setup scenario failed: {r.stdout[-800:]} {r.stderr[-400:]}")
        self.ok(f'run {quote("export PATH=" + shell_word(PATH_PREFIX) + ":$PATH; clear")}')

    def stop(self) -> None:
        try:
            self.ctl("quit", timeout=10)
        except Exception:
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def ctl(self, line: str, timeout: float = 120) -> dict:
        assert self.sock is not None
        self.sock.settimeout(timeout)
        self.sock.sendall(line.encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise RuntimeError("tern serve closed the control socket")
            self.buf += chunk
        raw, self.buf = self.buf.split(b"\n", 1)
        return json.loads(raw)

    def ok(self, line: str, timeout: float = 120) -> dict:
        r = self.ctl(line, timeout)
        if not r.get("ok"):
            raise RuntimeError(f"{line}: {r.get('error')}")
        return r

    def settle(self, line: str) -> dict:
        """A command that waits for animations to finish, run frozen if one never does
        (headless Tern can leave the tab bar's pill animating after tabs open and close)."""
        r = self.ctl(line, timeout=60)
        if r.get("ok"):
            return r
        self.ok("freeze-anims")
        try:
            r = self.ctl(line, timeout=60)
            if not r.get("ok"):
                shot = self.ctl("shot settle-failed").get("png")
                focused = self.ctl("state").get("focused")
                raise RuntimeError(f"{line}: {r.get('error')} (screen {shot}, focused {json.dumps(focused)[:300]})")
            return r
        finally:
            self.ok("thaw")

    def close_viewer(self) -> bool:
        """Closes the active tab when it is a viewer (`dft …`), once: animations are frozen
        first so the close settles, rather than retried (a timed-out close may already have
        closed the viewer, and a retry would close the shell)."""
        self.ok("freeze-anims")
        try:
            st = self.ctl("state")
            if any((tab.get("title") or "").startswith("dft ") and tab.get("active") for tab in st.get("tabs", [])):
                self.ctl("close", timeout=60)
                return True
            return False
        finally:
            self.ok("thaw")

    def nodes(self, selector: str) -> list[dict]:
        r = self.ctl(f"tree {selector}")
        return r.get("nodes", []) if r.get("ok") else []

    def dock(self) -> tuple[str, str]:
        lines = [n.get("text") or "" for n in self.nodes(".dv-dl")]
        return (lines[0] if lines else "", lines[1] if len(lines) > 1 else "")

    # Log: the viewer's `dftv {...}` lines and Tern's warnings.

    def log_mark(self) -> int:
        return self.log_path.stat().st_size if self.log_path.exists() else 0

    def log_since(self, offset: int) -> list[str]:
        if not self.log_path.exists():
            return []
        with open(self.log_path, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", errors="replace").splitlines()

    def pump(self, sleep: float = 0.005) -> None:
        """Lets the headless app take pending pane output: inspection commands (tree) don't, settling ones do.
        The plugin worker runs in real time, so the loop also gives it a moment."""
        self.ctl("wait 1")
        if sleep:
            time.sleep(sleep)

    @staticmethod
    def metrics(lines: list[str]) -> list[dict]:
        out = []
        for line in lines:
            i = line.find("dftv {")
            if i < 0:
                continue
            j = line.rfind("} plugin=")
            try:
                out.append(json.loads(line[i + 5 : j + 1]))
            except json.JSONDecodeError:
                pass
        return out
