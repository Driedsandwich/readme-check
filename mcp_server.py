#!/usr/bin/env python3
"""MCP server exposing check_readme(url) so an AI agent can verify a repo's README install steps
in a fresh Daytona sandbox before it starts installing anything itself.

Run (stdio):  python mcp_server.py
Claude Code (one-off, no settings change):  claude -p --mcp-config mcp.json "..."
"""
import json, os, signal, subprocess, sys, tempfile

from mcp.server.fastmcp import FastMCP

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import readme_check


class StrictArguments(FastMCP):
    """Reject misspelled argument names. The SDK would drop them and use the defaults."""

    async def call_tool(self, name, arguments, *args, **kwargs):
        for tool in await self.list_tools():
            if tool.name == name:
                allowed = list(tool.inputSchema.get("properties", {}))
                unknown = [key for key in arguments or {} if key not in allowed]
                if unknown:
                    raise ValueError(f"Unknown argument: {', '.join(unknown)}. "
                                    f"{name} accepts: {', '.join(allowed) or '(no arguments)'}.")
        return await super().call_tool(name, arguments, *args, **kwargs)


mcp = StrictArguments("readme-check")


@mcp.tool()
def check_readme(url: str) -> str:
    """Run the README install steps of a public GitHub repo in a fresh Daytona sandbox.
    Accepts only https://github.com/<owner>/<repo> (optional .git or trailing /).
    Returns JSON: status (passed / not_verified / failed / clone_failed / incomplete / no_steps / invalid_url / error), steps extracted,
    the first failing step (README line, command, exit code, real error line), sandbox Python version,
    repo last commit date, verified_steps (install steps checked and passed; cd steps not counted).
    not_verified means no step failed, but either no install command was actually checked or a timeout / box_limit step remains."""
    try:
        url = readme_check.normalize_github_url(url)
    except ValueError as e:
        return json.dumps({"url": url, "status": "invalid_url", "error": str(e)})
    deadline = int(os.environ.get("README_CHECK_DEADLINE", "1500"))
    mcp_timeout = deadline + 300  # readme_check.py stops itself at `deadline`; this is only the backstop
    with tempfile.TemporaryDirectory(prefix="readme-check-") as out:
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, "readme_check.py"), url, "--out", out,
                                 "--deadline", str(deadline)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            proc.wait(timeout=mcp_timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # the child is its own group leader (start_new_session)
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            return json.dumps({"url": url, "status": "error", "error": "check did not finish in time"})
        path = os.path.join(out, "result.json")
        if os.environ.get("NOSANA_URL"):
            try:
                subprocess.run([sys.executable, os.path.join(HERE, "explain.py"), path], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                pass  # the explanation is optional; the result below still has the raw error line
        try:
            with open(path, encoding="utf-8") as f:
                r = json.load(f)
            if not isinstance(r, dict):
                raise ValueError("result.json is not an object")
        except (OSError, ValueError):
            return json.dumps({"url": url, "status": "error", "error": "no result from readme_check"})
    keep = {k: r.get(k) for k in ("url", "status", "extracted", "verified_steps", "box_python", "last_commit",
                                   "first_failure", "reason", "reason_by", "sandbox_deleted")}
    for k in ("deadline_hit", "readme_truncated", "readme_exit_code", "steps_over_limit"):
        if k in r:
            keep[k] = r[k]
    keep["steps"] = [{"line": s.get("line"), "cmd": s.get("cmd"), "status": s.get("status"),
                      "exit_code": s.get("exit_code")} for s in r.get("steps", [])]
    return json.dumps(keep, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
