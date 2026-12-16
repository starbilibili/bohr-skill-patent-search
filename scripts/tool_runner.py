"""Run a bounded read-only utility over regular files in this batch."""

from common import *


def main():
    p = parser()
    p.add_argument("--timeout", type=int, default=30)
    p.add_argument("--retries", type=int, default=0)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    require(
        cmd and cmd[0] in ("wc", "cat", "head", "tail", "sha256sum", "echo", "pwd"),
        "read-only commands only",
    )
    if cmd[0] not in ("echo", "pwd"):
        for arg in cmd[1:]:
            if re.fullmatch(r"-(?:[clnwq]+|\d+)|\d+", arg) and not Path(arg).exists():
                continue
            path = readable(arg)
            require(
                path.is_relative_to(w) or path.is_relative_to(inv["input"]),
                "outside batch",
            )
    for n in range(1 + min(3, max(0, a.retries))):
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=max(1, min(90, a.timeout)),
            )
            code, out, err = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired as e:
            code, out, err = 124, e.stdout or b"", b"timeout"
        name = "logs/" + digest([cmd, now()])[:16]
        write(w / (name + ".out"), out)
        write(w / (name + ".err"), err)
        trace(
            w,
            "tool_runner",
            cmd,
            [digest(out), digest(err)],
            log=name,
            exit_code=code,
            attempt=n + 1,
            stdout_sha256=digest(out),
            stderr_sha256=digest(err),
        )
        if not code:
            break
    print(name, code)
    sys.exit(code)


if __name__ == "__main__":
    run(main)
