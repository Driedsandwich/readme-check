#!/usr/bin/env python3
"""README Check: run a repo's README install steps in a fresh Daytona sandbox and point at the first line that breaks.

Usage:
  python readme_check.py https://github.com/owner/repo [--out out_dir] [--keep] [--deadline seconds]

Uses the Daytona CLI (`daytona login` once). No API key is handled by this tool.
"""
import argparse, datetime, json, os, re, shlex, shutil, stat, subprocess, sys, tempfile, threading, time
from codecs import getincrementaldecoder
from typing import NoReturn, Optional, Tuple

from markdown_fences import closing_fence, leaves_list, list_content_indent, opening_fence, starts_comment, starts_list_comment

# DAYTONA_BIN wins; otherwise the 0.x CLI line, which Homebrew installs as `daytona-v0` next to the 2.x `daytona`.
DAYTONA = os.environ.get("DAYTONA_BIN") or ("daytona-v0" if shutil.which("daytona-v0") else "daytona")
REPO_DIR = "/home/daytona/repo"
STEP_TIMEOUT = int(os.environ.get("README_CHECK_STEP_TIMEOUT", "240"))
MAX_OUTPUT = int(os.environ.get("README_CHECK_MAX_OUTPUT", "1000000"))  # bytes kept per stream
DELETE_TIMEOUT = int(os.environ.get("README_CHECK_DELETE_TIMEOUT", "120"))  # seconds allowed for the sandbox delete
MIN_STEP_SECONDS = 5  # below this much time left, no further README step is started
MAX_ERROR_LINE = 1000  # characters kept in any error_line written to the result
MAX_CMD = 1000  # characters of a README command kept in the result (the sandbox still runs the full line)
TAIL_LINES = 15  # output lines kept per step
MAX_TAIL_LINE = 2000  # last characters kept of each of those lines
FORM = "https://github.com/<owner>/<repo>"
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_REPO = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._-]{0,99}")
INSTALL = re.compile(r"(\binstall\b|^git\s+clone|^(sudo\s+)?(uv|conda|poetry|pipenv)\s+(sync|create|env|venv|install)|^python3?\s+-m\s+venv|^cd\s|^make(\s|$)|^python3?\s+setup\.py|"
                     r"\bnpm\s+(ci|clean-install|i)(?![\w:-])|\bpnpm\s+i(?![\w:-])|(^|&&\s*|;\s*)(sudo\s+)?yarn(\s+--[\w-]+(=\S+)?)*\s*($|&&|;))")
MAKE_UNINSTALL = re.compile(r"make[ \t]+uninstall(?:[ \t]+[A-Za-z_]\w*=[\w./~:@%+,-]+)*")
TIMEOUT_MARK = re.compile(r"(PROCESS_EXECUTION_TIMEOUT|command execution timeout|timed out after)")

NET_LIMIT = re.compile(r"(Temporary failure in name resolution|Could not resolve host|Name or service not known|"
                       r"Network is unreachable|Connection timed out|Failed to establish a new connection|"
                       r"403 Forbidden[^\n\r\v\f\x1c-\x1e\x85\u2028\u2029]{0,200}proxy|"
                       r"ERR_NETWORK|Could not connect to)", re.I)
# Keep enough characters to finish the longest diagnostic across reads.
NET_LIMIT_OVERLAP = len("403 Forbidden") + 200 + len("proxy") - 1
CMD_START = re.compile(r"^(sudo\s+)?(pip3?|python3?|py|git|npm|npx|pnpm|yarn|uv|conda|apt(-get)?|make|cd|"
                       r"poetry|pipenv|cargo|go|node|bash|sh|export|mkdir|cp|mv|wget|curl|pytest|tox|"
                       r"docker|julia|R|gem|bundle|mvn|gradle)\b")
SKIP_LINE = re.compile(r"^(brew\s|open\s|code\s|start\s|choco\s|winget\s|xcode-select)")
GPU_HINT = re.compile(r"(cuda|gpu|nvidia|cudnn)", re.I)
# Match comments after simple shell words, including quoted or escaped arguments.
SIMPLE_WORD = r"""(?:[^ \t\\'"`$|&;<>()]|\\.|'[^']*'|"(?:[^"\\`$]|\\.)*")+"""
SIMPLE_SHELL_COMMENT = re.compile(rf"^[ \t]*(?:\$ )?(?:{SIMPLE_WORD}[ \t]+)*?#")


def normalize_github_url(url):
    """Return exactly https://github.com/<owner>/<repo> for an accepted input, else raise ValueError.

    The whole string is checked (no prefix or substring match) and the result is rebuilt from the parsed parts.
    """
    msg = f"not an accepted GitHub repo URL; expected the form {FORM}"
    if not isinstance(url, str):
        raise ValueError(msg)
    s = url.strip(" \t")
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in s):
        raise ValueError(msg)
    if not s.startswith("https://"):
        raise ValueError(msg)
    parts = s[len("https://"):].split("/")
    if len(parts) == 4 and parts[3] == "":
        parts = parts[:3]  # one optional trailing slash
    if len(parts) != 3:
        raise ValueError(msg)
    host, owner, repo = parts
    if not host.isascii() or host.lower() != "github.com":
        raise ValueError(msg)
    if repo.endswith(".git"):
        repo = repo[: -len(".git")]
    if not _OWNER.fullmatch(owner) or not _REPO.fullmatch(repo) or repo in (".", ".."):
        raise ValueError(msg)
    return f"https://github.com/{owner}/{repo}"


def _close_pipes(p, threads):
    """Close the child's pipes. A pipe whose reader thread is still blocked (a grandchild holds it) is left alone."""
    for stream, t in zip((p.stdout, p.stderr), threads):
        if not t.is_alive():
            try:
                stream.close()
            except OSError:
                pass


def run_bounded(args, timeout=None, head=False, info=None):
    """Run a process, read stdout and stderr in chunks and keep at most MAX_OUTPUT bytes of each.

    head=False keeps the LAST bytes (what a step report uses), head=True keeps the FIRST bytes.
    The streams are always drained to the end, so the exit code is the real one.
    If info is provided in tail mode, it also records whether a network diagnostic was read.
    Returns (exit_code, stdout, stderr, truncated). On timeout the process is killed and
    subprocess.TimeoutExpired is raised.
    """
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    bufs = [bytearray(), bytearray()]
    dropped = [False, False]
    network = [False, False]
    scan_network = info is not None and not head

    def drain(stream, buf, i):
        decoder = getincrementaldecoder("utf-8")(errors="replace") if scan_network else None
        overlap = ""
        while True:
            chunk = stream.read1(65536)
            if not chunk:
                return
            if decoder is not None and not network[i]:
                overlap += decoder.decode(chunk)
                network[i] = NET_LIMIT.search(overlap) is not None
                overlap = overlap[-NET_LIMIT_OVERLAP:]
            if head:
                room = MAX_OUTPUT - len(buf)
                if room > 0:
                    buf += chunk[:room]
                if len(chunk) > max(room, 0):
                    dropped[i] = True
            else:
                buf += chunk
                if len(buf) > MAX_OUTPUT:
                    del buf[: len(buf) - MAX_OUTPUT]
                    dropped[i] = True

    threads = [threading.Thread(target=drain, args=(p.stdout, bufs[0], 0), daemon=True),
               threading.Thread(target=drain, args=(p.stderr, bufs[1], 1), daemon=True)]
    for t in threads:
        t.start()
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        for t in threads:
            t.join(5)
        _close_pipes(p, threads)
        raise
    for t in threads:
        t.join(5)  # a leftover grandchild may hold the pipe open; do not wait on it past the time limit
    _close_pipes(p, threads)
    if info is not None:
        info["stdout_truncated"] = dropped[0]
        if not head:
            info["net_limit"] = any(network)
    return (rc, bytes(bufs[0]).decode("utf-8", errors="replace"),
            bytes(bufs[1]).decode("utf-8", errors="replace"), any(dropped))


def sh(args, timeout=None):
    rc, out, err, _ = run_bounded(args, timeout=timeout)
    return rc, out, err


def box_exec(name, cmd, timeout=STEP_TIMEOUT, cwd=None, head=False, info=None):
    pre = "export DEBIAN_FRONTEND=noninteractive PIP_NO_INPUT=1 PIP_DISABLE_PIP_VERSION_CHECK=1; "
    inner = pre + (f"cd {shlex.quote(cwd)} || exit 1; {cmd}" if cwd else cmd)
    t0 = time.time()
    try:
        rc, out, err, _ = run_bounded([DAYTONA, "exec", name, "--timeout", str(timeout), "--",
                                               "bash", "-lc", inner], timeout=timeout + 30, head=head, info=info)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s", round(time.time() - t0, 1)
    return rc, out, err, round(time.time() - t0, 1)


HOME_DIR = "/home/daytona"
NO_FOLDER = "folder not found in the sandbox; a README line this tool does not run may create it"
CD_PART = re.compile(r"""cd\s+("[^"$`]+"|'[^']+'|[^\s"'$`();&|<>]+)""")
CD_CHAIN = re.compile(rf"{CD_PART.pattern}(?:\s*(?:&&|;)\s*{CD_PART.pattern})+")
CD_FAILED = re.compile(r"\bcd: .*(No such file or directory|Not a directory)")


def folder_after(cwd, cmd):
    """Working folder after `cmd` succeeded: follows each plain `cd <folder>` of a line joined with && or ;."""
    for part in re.split(r"&&|;", re.sub(r"\s+#.*$", "", cmd)):
        m = CD_PART.fullmatch(part.strip())
        if m:
            target = m.group(1).strip("\"'")
            if target == "~" or target.startswith("~/"):
                target = HOME_DIR + target[1:]
            cwd = os.path.normpath(os.path.join(cwd, target))
    return cwd


def join_continued(block, *, complete=True, prompted=False):
    """Join lines ending in a backslash with the next one; the joined line keeps the first line number."""
    out, pending = [], None
    for ln, raw in block:
        if pending:
            ln, raw = pending[0], pending[1].rstrip()[:-1].rstrip() + " " + raw.strip()
        elif prompted and not raw.lstrip().startswith("$ "):
            continue
        if raw.rstrip().endswith("\\") and not SIMPLE_SHELL_COMMENT.match(raw):
            pending = (ln, raw)
        else:
            out.append((ln, raw))
            pending = None
    if pending and complete:
        ln, raw = pending
        out.append((ln, raw.rstrip()[:-1].rstrip()))
    return out


def extract_steps(readme, *, truncated=False):
    """Pull shell commands out of fenced code blocks (indented fences too). Skip Mac-only and GPU variants."""
    if truncated:
        # The last physical line may be cut in the middle of an argument.
        last_break = max(readme.rfind("\n"), readme.rfind("\r"))
        readme = readme[:last_break + 1]
    steps, lines = [], readme.splitlines()
    list_indents = []
    i, n = 0, len(lines)
    while i < n:
        list_indent = list_content_indent(lines[i], list_indents)
        if starts_comment(lines[i], list_indent) or starts_list_comment(lines[i], list_indent):
            i += 1
            while i < n and not leaves_list(lines[i], list_indent) and "-->" not in lines[i - 1]:
                i += 1
            continue
        m = opening_fence(lines[i], list_indent)
        if not m:
            i += 1
            continue
        indent, fence, lang = m[1], m[2], m[4].lower()
        close = closing_fence(fence)
        start = i
        i += 1
        block = []
        while i < n and not leaves_list(lines[i], list_indent) and not close.match(lines[i]):
            block.append((i + 1, lines[i][len(indent):] if lines[i].startswith(indent) else lines[i].strip()))
            i += 1
        complete = i < n or not truncated
        if i < n and not leaves_list(lines[i], list_indent):
            i += 1
        if lang and lang not in ("", "bash", "sh", "shell", "console", "zsh", "shell-session", "text", "sh-session"):
            continue
        prompted = lang in ("console", "shell-session", "sh-session") and any(
            raw.lstrip().startswith("$ ") for _, raw in block)
        for ln, raw in join_continued(block, complete=complete, prompted=prompted):
            line = raw.strip()
            if line.startswith("$ "):
                line = line[2:]
            if not line or line.startswith("#") or line.startswith(">>>"):
                continue
            if SKIP_LINE.match(line) or not CMD_START.match(line):
                continue
            if GPU_HINT.search(line):
                continue  # prefer CPU variants
            comment = SIMPLE_SHELL_COMMENT.match(line)
            code = line[:comment.end() - 1].rstrip() if comment else line
            if MAKE_UNINSTALL.fullmatch(code) or not INSTALL.search(code):
                continue  # install/setup steps only (skip demos, servers, usage examples)
            steps.append({"line": ln, "cmd": line, "block_start": start + 1})
    return steps


def archive_result(path: str) -> Tuple[Optional[str], Optional[int]]:
    """Move the previous result aside, reserving its new name without overwriting anything."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None, None
    permissions = mode & 0o777 if stat.S_ISREG(mode) else None
    base = previous = path + ".previous"
    i = 0
    while True:
        try:
            with open(previous, "xb"):
                pass
        except FileExistsError:
            i += 1
            previous = f"{base}.{i}"
            continue
        break
    try:
        os.replace(path, previous)
    except FileNotFoundError:
        os.unlink(previous)
        return None, permissions  # another check already moved the result away
    except OSError:
        os.unlink(previous)
        raise
    return previous, permissions


def write_result(path: str, res: dict, permissions: Optional[int]) -> None:
    """Publish only a complete result, without clobbering a file that appeared during the check."""
    with tempfile.TemporaryDirectory(prefix=".readme-check-", dir=os.path.dirname(path)) as temp:
        pending = os.path.join(temp, "result.json")
        with open(pending, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        if permissions is not None:
            os.chmod(pending, permissions)
        if os.name == "nt":
            os.rename(pending, path)  # on Windows this fails if the destination exists
        else:
            try:
                os.link(pending, path)
            except FileExistsError:
                raise
            except OSError:  # no hard links here (exFAT, some network and shared folders)
                with open(pending, "rb") as f:
                    data = f.read()
                # "x" claims the name atomically, so a file that appears meanwhile is never replaced.
                mode = 0o666 if permissions is None else permissions
                with open(path, "xb", opener=lambda name, flags: os.open(name, flags, mode)) as f:
                    try:
                        f.write(data)
                        f.flush()
                    except BaseException:
                        os.unlink(path)  # never leave a partial result behind
                        raise
                if permissions is not None:
                    os.chmod(path, permissions)


def no_result(message: str, previous: Optional[str]) -> NoReturn:
    location = f"previous result: {previous!r}" if previous is not None else "no previous result"
    print(f"{' '.join(message.splitlines())}. There is no current result. {location}", file=sys.stderr)
    sys.exit(2)


def main():
    start = time.time()
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--out", default="out")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--max-steps", type=int, default=12)
    ap.add_argument("--deadline", type=int, default=int(os.environ.get("README_CHECK_DEADLINE", "1500")),
                    help="overall time limit in seconds, counted from the start of main()")
    a = ap.parse_args()
    path = os.path.join(a.out, "result.json")
    try:
        os.makedirs(a.out, exist_ok=True)
        destination = os.path.realpath(path) if os.path.islink(path) else path
        previous, permissions = archive_result(destination)
    except OSError as e:
        print(f"could not archive {path!r}: {' '.join(str(e).splitlines())}", file=sys.stderr)
        sys.exit(2)
    try:
        a.url_in = a.url
        a.url = normalize_github_url(a.url)
    except ValueError as e:
        res = {"url": a.url_in, "status": "invalid_url", "error": str(e), "steps": []}
        write_result(destination, res, permissions)
        print(json.dumps({"url": res["url"], "status": res["status"], "error": res["error"], "result": path},
                         ensure_ascii=False))
        sys.exit(2)

    def left():
        return a.deadline - (time.time() - start)

    def cap(seconds):
        return max(1, min(seconds, int(left())))

    def out_of_time():
        """Setup stops here when too little time is left: no further sandbox command except the delete in finish()."""
        if left() < MIN_STEP_SECONDS:
            res["deadline_hit"] = True
            res["status"] = "incomplete"
            return True
        return False

    slug = re.sub(r"[^a-z0-9]+", "-", a.url.rstrip("/").split("/")[-1].lower())[:20]
    name = f"rc-{slug}-" + datetime.datetime.now().strftime("%H%M%S") + f"-{os.getpid() % 1000}"
    res = {"url": a.url, "sandbox": name, "started": datetime.datetime.now().isoformat(timespec="seconds"), "steps": [],
           "deadline_seconds": a.deadline}
    t0 = time.time()
    try:
        rc, out, err = sh([DAYTONA, "create", "--name", name, "--auto-delete", "0", "--ttl", "30"], timeout=cap(180))
    except subprocess.TimeoutExpired:
        try:
            sh([DAYTONA, "delete", name], timeout=DELETE_TIMEOUT)  # the sandbox may exist even though create timed out
        except Exception:
            pass
        no_result("create timed out", previous)
    except OSError as e:
        no_result(f"create failed: {e}", previous)
    if rc != 0:
        detail = (err or out).strip()[-500:]
        no_result(f"create failed (exit {rc}): {detail}" if detail else f"create failed (exit {rc})", previous)
    res["create_seconds"] = round(time.time() - t0, 1)
    try:
        rc, out, err, secs = box_exec(name, f"git -c protocol.allow=never -c protocol.https.allow=always clone --depth 1 -- {shlex.quote(a.url)} {REPO_DIR}",
                                 timeout=cap(180))
        res["clone"] = {"exit_code": rc, "seconds": secs}
        if rc != 0:
            res["status"] = "clone_failed"
            res["error_line"] = ((err or out).strip().splitlines() or [""])[-1][:MAX_ERROR_LINE]
            return
        if out_of_time():
            return
        box_exec(name, "echo 'APT::Get::Assume-Yes \"true\";' | sudo tee /etc/apt/apt.conf.d/90assumeyes >/dev/null 2>&1; true", timeout=cap(30))
        if out_of_time():
            return
        _, env_out, _, _ = box_exec(name, "python3 --version; uname -s -m; git -C %s log -1 --format=%%cs" % REPO_DIR, timeout=cap(60))
        env = env_out.strip().splitlines()
        res["box_python"] = env[0] if env else ""
        res["box_os"] = env[1] if len(env) > 1 else ""
        res["last_commit"] = env[2] if len(env) > 2 else ""
        info = {}
        if out_of_time():
            return
        readme_rc, readme, _, _ = box_exec(name, f"cd {REPO_DIR} && cat $(ls README.md readme.md Readme.md README.rst README.txt README 2>/dev/null | head -1)",
                                           timeout=cap(60), head=True, info=info)
        if info.get("stdout_truncated"):
            res["readme_truncated"] = True
        if readme_rc != 0:
            res["readme_exit_code"] = readme_rc
            res["extracted"] = res["verified_steps"] = 0
        if out_of_time():
            return
        res["readme"] = readme
        if readme_rc != 0:
            res["status"] = "incomplete" if res.get("readme_truncated") else "no_steps"
            return
        found = extract_steps(readme, truncated=res.get("readme_truncated", False))
        steps = found[: a.max_steps]
        if len(found) > len(steps):
            res["steps_over_limit"] = len(found) - len(steps)
        res["extracted"] = len(steps)
        def _norm(u):
            u = u.strip().rstrip("/")
            u = re.sub(r"\.git$", "", u)
            return "/".join(u.lower().split("/")[-2:])
        self_clone = any(s["cmd"].startswith("git clone") and any(_norm(a.url) in _norm(t) for t in s["cmd"].split()[2:]) for s in steps)
        cwd = "/home/daytona/work" if self_clone else REPO_DIR
        if self_clone:
            if out_of_time():
                return
            box_exec(name, "mkdir -p /home/daytona/work", timeout=cap(30))
        res["start_dir"] = cwd
        failed = False
        hit = False
        lost = False  # a `cd` did not work, so later steps have no known folder to run in
        for s in steps:
            cmd = s["cmd"]
            s = {**s, "cmd": cmd[:MAX_CMD]}  # the result keeps a short command; the sandbox below runs the full line
            if failed:
                res["steps"].append({**s, "status": "skip", "note": "not run (stopped at first failure)"})
                continue
            if lost:
                res["steps"].append({**s, "status": "skip", "note": "not run (the folder of an earlier cd was not found)"})
                continue
            remaining = left()
            if hit or remaining < MIN_STEP_SECONDS:
                hit = True
                res["deadline_hit"] = True
                res["steps"].append({**s, "status": "skip", "note": "not run (overall time limit)"})
                continue
            step_timeout = min(STEP_TIMEOUT, int(remaining))
            cd_code = re.sub(r"\s+#.*$", "", cmd)
            only_cd = CD_PART.fullmatch(cd_code) is not None or CD_CHAIN.fullmatch(cd_code) is not None
            info = {}
            rc, out, err, secs = box_exec(name, cmd, timeout=step_timeout, cwd=cwd, info=info)
            tail = [l[-MAX_TAIL_LINE:] for l in (out + "\n" + err).strip().splitlines()[-TAIL_LINES:]]
            tail_text = "\n".join(tail)
            err_line = next((l for l in reversed(tail) if re.search(r"(error|Error|ERROR|not found|No matching)", l)), tail[-1] if tail else "")[:MAX_ERROR_LINE]
            st = {**s, "exit_code": rc, "seconds": secs, "log_tail": tail, "error_line": err_line}
            if rc == 0:
                st["status"] = "pass"
                cwd = folder_after(cwd, cmd)
                if only_cd:
                    st["note"] = "cd"
            elif CD_FAILED.search(tail_text):
                st["status"] = "skip"
                st["note"] = NO_FOLDER
                lost = True
            elif TIMEOUT_MARK.search(tail_text) or rc == 124:
                st["status"] = "timeout"
                st["note"] = f"did not finish within {step_timeout}s"
                st["error_line"] = f"timed out after {step_timeout}s"
                if step_timeout < STEP_TIMEOUT:
                    res["deadline_hit"] = True  # cut by the overall time limit, not by the step's own timeout
            elif info.get("net_limit"):
                st["status"] = "box_limit"
                st["note"] = "likely a sandbox network limit; the README may also be wrong"
            else:
                st["status"] = "fail"
                failed = True
                res["first_failure"] = {"line": s["line"], "cmd": cmd[:MAX_CMD], "exit_code": rc, "error_line": err_line}
            res["steps"].append(st)
        res["verified_steps"] = sum(1 for s in res["steps"]
                                    if s.get("status") == "pass" and s.get("note") != "cd")
        if failed:
            res["status"] = "failed"
        elif hit or res.get("deadline_hit") or res.get("readme_truncated") or res.get("steps_over_limit"):
            res["status"] = "incomplete"
        elif not steps:
            res["status"] = "no_steps"  # nothing was checked: never report "passed"
        elif lost or res["verified_steps"] == 0 or any(s.get("status") in ("timeout", "box_limit") for s in res["steps"]):
            res["status"] = "not_verified"
        else:
            res["status"] = "passed"
    finally:
        finish(res, a, name, path, destination, permissions)


def finish(res, a, name, path, destination, permissions):
    if not a.keep:
        try:
            rc, _, _ = sh([DAYTONA, "delete", name], timeout=DELETE_TIMEOUT)
            res["sandbox_deleted"] = rc == 0
        except subprocess.TimeoutExpired:
            res["sandbox_deleted"] = False
    if "status" not in res:
        return
    res["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
    write_result(destination, res, permissions)
    passed = sum(1 for s in res["steps"] if s["status"] == "pass")
    summary = {"url": res["url"], "status": res.get("status"), "extracted": res.get("extracted"),
               "passed": passed, "verified_steps": res.get("verified_steps"),
               "first_failure": res.get("first_failure"), "box_python": res.get("box_python"),
               "last_commit": res.get("last_commit"), "result": path}
    if "readme_exit_code" in res:
        summary["readme_exit_code"] = res["readme_exit_code"]
    if res.get("readme_truncated"):
        summary["readme_truncated"] = True
    if res.get("steps_over_limit"):
        summary["steps_over_limit"] = res["steps_over_limit"]
    print(json.dumps(summary, ensure_ascii=False))
    return res


if __name__ == "__main__":
    main()
