import base64
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOOD = str(ROOT / "blood/build/remctl")
INSTALLED = Path(os.environ.get("REMCTL_ORIGINAL", str(Path.home() / "bin/remctl")))
HANG_UP = object()

COMMANDS = [
    "lists",
    "lists --json",
    "--format json lists",
    "--no-color lists",
    "today",
    "today --json",
    "today --no-overdue -v",
    "today --format=table",
    "show Groceries",
    "show --list-id 4 --completed",
    "show --json Groceries",
    "show --smart-list Work --json",
    "show a b",
    "search milk --json",
    "search milk -l Home --limit 5 --offset 2",
    "search",
    "search -x",
    "flagged --json",
    "urgent -v",
    "overdue --format plain",
    "upcoming",
    "upcoming 14 --json",
    "upcoming x",
    "tags --json",
    "tags --format json",
    "subtasks 4 --json",
    "info 4 --include-deleted",
    "info x",
    "info -4",
    "sections --json",
    "sharees Home",
    "list-info --list-id 4 --json",
    "group-info",
    "group-info Work --json",
    "templates",
    "template-info --template-id 3",
    "smart-lists --json",
    "stats",
    "stats --json",
    "deleted --limit 5",
    "deleted --limit x",
    "lists --js",
    "today --no-color",
    "--version",
    "--json today",
    "nonsense",
    "nonsense --json",
    "today --images"
]
LIVE = [
    "stats --json",
    "lists --json",
    "today --json",
    "today",
    "lists",
    "lists --format table",
    "overdue --json",
    "upcoming 30 --json",
    "flagged --json",
    "urgent --json",
    "tags --json",
    "sections --json",
    "smart-lists --json",
    "groups --json",
    "templates --json",
    "deleted --limit 3 --json",
    "search the --limit 5 --json",
    "info 999999999 --json",
    "show --list-id 999999999 --json",
    "--no-color today -v"
]


def ran(stdout="", stderr="", code=0, **extra):
    encode = lambda text: base64.b64encode(text.encode()).decode()
    return {
        "status": "completed", "protocolVersion": 2, "dispatched": True, "indeterminate": False, "exitCode": code,
        "stdoutBase64": encode(stdout), "stderrBase64": encode(stderr), "stderrRelayed": False, **extra,
    }


def refused(code, **extra):
    return {"status": "error", "protocolVersion": 2, "code": code, "message": "no", "dispatched": False, "indeterminate": False, **extra}


ANSWERS = {
    "ok": ran('{\n  "items": []\n}\n'),
    "unicode": ran("café 📷\n", "note – partial\n"),
    "exit 1": ran('{"status": "error"}\n', "no\n", 1),
    "exit 2": ran("", '{"code": "usage"}\n', 2),
    "large": ran("0123456789abcdef" * 300_000),
    "empty": ran(),
    "slashes": ran(json.dumps({"text": "???" * 9000}, indent=2) + "\n"),
    "relayed": ran("x\n", "already shown\n", stderrRelayed=True),
    "refused": refused("invalid_request"),
    "uncertain": refused("host_failed", dispatched=True, indeterminate=True),
    "partial": refused("output_too_large", dispatched=True, stdoutBase64="aGk=", stderrBase64="bm8=", stderrRelayed=False),
    "protocol": ran("x", protocolVersion=99),
    "not dispatched": ran("x", dispatched=False),
    "bad base64": ran(stdoutBase64="a"),
    "hang up": HANG_UP,
    "not json": bytes([0, 0, 0, 3]) + b"abc",
    "zero frame": bytes(4),
    "short frame": bytes([0, 0, 0, 9]) + b"abc",
}


def read(connection, size):
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


@contextlib.contextmanager
def fake_host(reply, mode=0o600):
    root = tempfile.mkdtemp(prefix="bp", dir="/private/tmp")
    path = f"{root}/host.sock"
    asked = []
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    os.chmod(path, mode)
    server.listen(8)

    def serve():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            with connection, contextlib.suppress(OSError, EOFError):
                asked.append(json.loads(read(connection, struct.unpack("!I", read(connection, 4))[0])))
                if reply is not HANG_UP:
                    body = reply if isinstance(reply, bytes) else json.dumps(reply).replace("/", "\\/").encode()
                    connection.sendall(body if isinstance(reply, bytes) else struct.pack("!I", len(body)) + body)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield path, asked
    finally:
        server.close()
        shutil.rmtree(root, ignore_errors=True)


def run(program, line, env, merged=False):
    errors = subprocess.STDOUT if merged else subprocess.PIPE
    env = {**{key: value for key, value in os.environ.items() if key != "NO_COLOR"}, **env}
    done = subprocess.run([program, *line.split()], stdout=subprocess.PIPE, stderr=errors, env=env, timeout=120)
    return done.returncode, done.stdout, done.stderr or b""


def faked(program, original, line, reply, mode=0o600, merged=False, env={}):
    with fake_host(reply, mode) as (path, asked):
        env = {"REMCTL_CAPABILITY_HOST_SOCKET": path, "REMCTL_ORIGINAL": original, **env}
        code, out, err = run(program, line, env, merged)
        sent = [{key: value for key, value in request.items() if key != "deadlineEpoch"} for request in asked]
        return code, out.replace(path.encode(), b"@"), err.replace(path.encode(), b"@"), sent[-1:]


def main():
    target = str(INSTALLED)
    cases = [(line, "ok", {}) for line in COMMANDS]
    cases += [(line, name, {}) for name in ANSWERS for line in ("stats --json", "today")]
    cases += [("stats --json", name, {"merged": True}) for name in ("ok", "unicode", "refused")]
    cases += [("stats --json", "ok", {"mode": 0o666})]
    cases += [(line, "ok", {"env": {"NO_COLOR": "1"}}) for line in ("today", "--no-color today", "today --json")]
    cases += [("today", "ok", {"env": {name: "1"}}) for name in ("REMCTL_IMAGES", "REMCTL_IMAGE_WIDTH", "REMCTL_CAPABILITY_HOST")]
    failed = []
    for line, name, how in cases:
        want = faked(target, target, line, ANSWERS[name], **how)
        got = faked(BLOOD, target, line, ANSWERS[name], **how)
        if want != got:
            failed.append({"line": line, "answer": name, "how": str(how), "want": repr(want)[:500], "got": repr(got)[:500]})
    for name in ("ok", "empty", "slashes", "relayed"):
        want = faked(target, target, "stats --json", ANSWERS[name])
        if want != faked(BLOOD, "/usr/bin/false", "stats --json", ANSWERS[name]):
            failed.append({"line": "stats --json", "answer": name, "handed over": True})
    report = {"cases": len(cases), "same": len(cases) - len(failed), "failed": failed}
    if "--live" in sys.argv:
        want = {line: run(target, line, {}) for line in LIVE}
        differ = [line for line in LIVE if want[line] != run(BLOOD, line, {"REMCTL_ORIGINAL": target})]
        alone = [line for line in LIVE if want[line] == run(BLOOD, line, {"REMCTL_ORIGINAL": "/usr/bin/false"})]
        report["live"] = {"cases": len(LIVE), "same": len(LIVE) - len(differ), "differ": differ, "handed over": [line for line in LIVE if line not in alone]}
        failed += differ
    print(json.dumps(report, indent=2))
    return 1 if failed else 0


raise SystemExit(main())
