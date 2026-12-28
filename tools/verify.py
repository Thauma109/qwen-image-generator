#!/usr/bin/env python3
"""Boot & Verify for Qwen Image Generator (zero-dependency, isolated temp data dir)."""

import http.client
import json
import os
import py_compile
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(msg):
    print(f"VERIFY FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def pick_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def check_syntax(tmp):
    for rel in ("app.py", "tools/bench.py", "tools/verify.py"):
        src = ROOT / rel
        if not src.is_file():
            fail(f"Missing Python file: {rel}")
        try:
            py_compile.compile(str(src), cfile=str(tmp / f"{src.stem}.pyc"), doraise=True)
        except py_compile.PyCompileError as e:
            fail(f"Python syntax error in {rel}: {e}")

    r = subprocess.run(["bash", "-n", str(ROOT / "build.sh")], capture_output=True, text=True)
    if r.returncode != 0:
        fail(f"bash -n build.sh failed: {r.stderr.strip()}")

    html = (ROOT / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S | re.I)
    if not scripts:
        fail("index.html has no inline <script> block")
    js_checked = False
    if shutil.which("node"):
        js_file = tmp / "index_inline.js"
        js_file.write_text("\n;\n".join(scripts), encoding="utf-8")
        r = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        if r.returncode != 0:
            fail(f"Inline JS syntax error in index.html: {r.stderr.strip()}")
        js_checked = True

    swift_checked = False
    if sys.platform == "darwin" and shutil.which("swiftc"):
        r = subprocess.run(["swiftc", "-parse", str(ROOT / "launcher/main.swift")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            fail(f"Swift parse error in launcher/main.swift: {r.stderr.strip()}")
        swift_checked = True

    return js_checked, swift_checked


def check_unit_guards(data_dir):
    env = os.environ.copy()
    env["QWEN_DATA_DIR"] = str(data_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    code = r"""
import sys
from pathlib import Path
import app

base = Path(app.MODELS)
assert app.inside(base, "sub/model.gguf") == (base / "sub/model.gguf").resolve()
assert app.inside(base, "../escape.gguf") is None
assert app.inside(base, "/etc/passwd") is None

p = app.parse_params({"size": "512x768", "steps": 12, "cfg": 1, "seed": -1, "count": 2})
assert (p["w"], p["h"], p["steps"], p["cfg"], p["count"]) == (512, 768, 12, 1.0, 2)
for bad in ({"size": "510x512"}, {"size": "128x512"}, {"cfg": -1}, {"cfg": 25}):
    try:
        app.parse_params(bad)
        raise AssertionError(f"Expected ValueError for {bad}")
    except ValueError:
        pass

try:
    app.decode_ref("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=")
    raise AssertionError("Expected SVG rejection")
except ValueError:
    pass
print("GUARDS_OK")
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=15)
    if r.returncode != 0 or "GUARDS_OK" not in r.stdout:
        fail(f"Unit guards failed: {r.stderr.strip() or r.stdout.strip()}")


def boot_and_verify(data_dir):
    port = pick_free_port()
    env = os.environ.copy()
    env.update({
        "QWEN_PORT": str(port),
        "QWEN_DATA_DIR": str(data_dir),
        "QWEN_NO_BROWSER": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "app.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                fail(f"app.py exited prematurely ({proc.returncode}): {out.strip()}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                conn.request("GET", "/api/status")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)
        if not ready:
            fail("Timed out waiting for app.py HTTP server on 127.0.0.1")

        # 1. Core GET endpoints
        for path, ctype_sub in (("/", "text/html"), ("/api/status", "application/json"),
                                ("/api/meta", "application/json"), ("/api/history", "application/json")):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status != 200 or ctype_sub not in (resp.getheader("Content-Type") or ""):
                fail(f"GET {path} failed: status={resp.status}, ctype={resp.getheader('Content-Type')}")
            if path == "/":
                if b"Qwen" not in body:
                    fail("GET / body missing expected Qwen UI content")
            elif path == "/api/status":
                data = json.loads(body)
                for key in ("engine", "models", "sel", "presets", "job", "queue"):
                    if key not in data:
                        fail(f"/api/status missing key: {key}")
            elif path == "/api/meta":
                data = json.loads(body)
                if not data.get("roles") or not data.get("presets"):
                    fail("/api/meta missing roles or presets")
            elif path == "/api/history":
                if json.loads(body) != []:
                    fail("/api/history expected empty list on fresh data dir")

        # 2. CSRF / Host rebinding guard
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/status", headers={"Origin": "https://evil.example"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        if resp.status != 403:
            fail(f"Expected 403 for untrusted Origin, got {resp.status}")

        # 3. Negative Content-Length guard
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            req = (f"POST /api/cancel HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                   f"Content-Length: -1\r\nConnection: close\r\n\r\n").encode()
            s.sendall(req)
            raw = s.recv(4096)
        if b" 413 " not in raw.split(b"\r\n", 1)[0]:
            fail(f"Expected 413 for negative Content-Length, got: {raw[:80]!r}")

        # 4. Clean shutdown via /api/quit
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/quit", body=b"{}", headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status != 200 or not json.loads(body).get("ok"):
            fail(f"POST /api/quit failed: status={resp.status}, body={body!r}")
        rc = proc.wait(timeout=5)
        if rc != 0:
            fail(f"app.py exited with non-zero code after /api/quit: {rc}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def main():
    with tempfile.TemporaryDirectory(prefix="qwen-verify-") as td:
        tmp = Path(td)
        js_ok, swift_ok = check_syntax(tmp)
        check_unit_guards(tmp / "unit_data")
        boot_and_verify(tmp / "boot_data")
    extras = [
        f"inline-js={'ok' if js_ok else 'skip'}",
        f"swift={'ok' if swift_ok else 'skip(non-macOS)'}",
    ]
    print(f"VERIFY OK: py_compile, bash -n, unit guards, HTTP boot/endpoints/CSRF/413/quit ({', '.join(extras)}).")


if __name__ == "__main__":
    main()
