# README Check

**Does this README actually install? Run it in a fresh Daytona sandbox and get pointed at the exact line where it breaks — for humans and for AI agents.**

What is different: it takes **a public GitHub repo URL as-is** (it reads Markdown fenced shell blocks; tested on 2026-11-15 on openai/baselines and Textualize/rich) (nothing to set up on the maintainer's side), it shows the **sandbox Python version and the repo's last commit date next to the real error** so a stale README can be told apart from an odd environment, and it gives **AI agents an MCP tool** to call before they install anything on a real machine.

Built at Daytona HackSprint Tokyo (2026-11-15).

## The problem

You follow a repository's install instructions and something breaks. Is it your machine, or is the README out of date? Today the first person to find out is whoever tries it — and more and more often that is an AI coding agent, which reads the README, runs the commands, fails, and either gives up silently or "fixes" things on your laptop.

## What it does

`readme_check.py <github-url>`:

0. Accepts only `https://github.com/<owner>/<repo>` (an optional `.git` or trailing `/` is fine). Anything else — another host, another scheme, extra path parts, query strings — is refused before a sandbox is created, and the clone itself is limited to HTTPS. Whether the repo is public is decided by GitHub at clone time: a private repo simply fails to clone.
1. Creates a **fresh Daytona sandbox** (`daytona create --auto-delete 0 --ttl 30` — it is destroyed when it stops, and after 30 minutes at most).
2. Clones the repo and reads its README. If reading fails, no install commands are run and the result includes `readme_exit_code`. This yields `no_steps`, or `incomplete` if the output or overall time limit was reached.
3. Extracts the **install/setup steps** from the README's code blocks (including indented fences inside lists; Mac-only `brew` lines and GPU-only variants are skipped; demos and servers are not run).
4. Runs the steps **in order** inside the sandbox and stops at the **first failure**. A failed step whose output shows a sandbox network problem is labelled `BOX LIMIT` and counted as unknown, because the README may also be wrong. Steps that never finish are labelled `TIMEOUT`. A `passed` result requires at least one checked install command, passing steps, and a README within the output limit. If the README exceeds the output limit, only complete lines and complete backslash continuations are checked. The result is `incomplete` with `readme_truncated` unless a step failed. Install steps beyond `--max-steps` (12) are not run and make the result `incomplete` with `steps_over_limit`. A run with only `cd` steps, with a `cd` into a folder that does not exist in the sandbox, or with steps left `TIMEOUT` or `BOX LIMIT` can end as `not_verified` (see [CHANGELOG.md](CHANGELOG.md)).
5. Deletes the sandbox (unless you pass `--keep`) and writes the completed result to `result.json`. If sandbox creation itself times out, the CLI attempts cleanup even with `--keep`. Your laptop never runs a single install command.
6. `explain.py` asks an LLM served on **Nosana** (Ollama `qwen2.5:3b` on an RTX 3060-class GPU, OpenAI-compatible API) for a one-line human reason. If Nosana is unreachable it falls back to the raw error line.
7. `render_report.py` draws the README itself with ✓ / ✗ / SKIP next to every step and a callout on the line that broke.

## For AI agents (MCP + JSON)

`mcp_server.py` exposes one tool, `check_readme(url)`, so an agent can verify a README **before** it starts installing anything on a real machine:

```bash
claude -p --mcp-config mcp.json --allowedTools mcp__readme-check__check_readme "Check https://github.com/openai/baselines with check_readme and tell me which step breaks."
```

Verified on 2026-11-15: Claude Code called `check_readme` and answered that README line 57 `pip install tensorflow==1.14` fails because the sandbox runs Python 3.14.10 and no matching distribution exists, and that the 2 later steps were not run. The CLI also prints a one-line JSON summary, and `result.json` is machine-readable. See [AGENTS.md](AGENTS.md).

## Real results from the 2026-11-15 runs

| Repo | Sandbox | Result |
|---|---|---|
| [Textualize/rich](https://github.com/Textualize/rich) | Debian 13 (per apt log), Python 3.14.10 | 1 install step extracted · passed (12 s; rich was already present in the sandbox image, so this shows the pass path, not a fresh install) |
| [openai/baselines](https://github.com/openai/baselines) (last commit 2020-01-31) | Debian 13 (per apt log), Python 3.14.10 | 4 steps passed, stopped at README line 57 `pip install tensorflow==1.14` → `ERROR: No matching distribution found for tensorflow==1.14` (exit 1). The next 2 steps were not run. |

TensorFlow 1.14 was only published for Python 2.7–3.7, so the README worked in 2019 but not in the default sandbox used on 2026-11-15 (Python 3.14). README Check shows the environment it used next to the error, so you can tell "the README is stale" from "my environment is odd".

## How Daytona and Nosana are used

- **Daytona**: every check gets its own throwaway Linux machine (`daytona create` took 3.3–3.8 s wall-clock in the 2026-11-15 runs; Git, pip and passwordless sudo inside). Clone, install and fail there — never on the user's or the agent's host. Driven through the Daytona CLI (`create`, `exec --timeout`, `delete`); `daytona exec` returns the command's real exit code.
- **Nosana**: the explanation model runs on a Nosana GPU deployment (decentralised GPU marketplace): Ollama `qwen2.5:3b` on an RTX 3060-class GPU, called through its OpenAI-compatible `/v1/chat/completions`. Verified on 2026-11-15 on openai/baselines; the LLM-written line (may be imprecise — the facts are the exit code and the pip error line) was: "The build failed because the required version of TensorFlow (1.14) could not be installed, likely due to it being outdated or removed. The README should recommend using the latest stable version instead.". Note: the stock Ollama template's model store was read-only, so we redeployed with `OLLAMA_MODELS=/tmp/ollama-models` and pulled the model through the API.

## Run it

The tool drives the Daytona CLI 0.x commands (`create` / `exec` / `delete`). Homebrew's `daytona` formula now installs the 2.x CLI, which this version does not drive yet, so install the 0.x line: it installs as `daytona-v0` next to `daytona`, and the tool uses `daytona-v0` when it is on PATH (or whatever `DAYTONA_BIN` names). If Homebrew refuses the tap as untrusted, it prints the `brew trust` command to run first.

```bash
brew install daytonaio/cli/daytona-v0 && daytona-v0 login
python3 -m pip install "mcp<2"           # only for the MCP server; run mcp.json from the repo root
python3 readme_check.py https://github.com/openai/baselines --out out/baselines
python3 explain.py out/baselines/result.json  # optionally set NOSANA_URL to your deployment endpoint
python3 render_report.py out/baselines/result.json
```

Before a check, the CLI moves any existing `result.json` in the output directory to `result.json.previous`. If that name is taken, it uses the first free numbered name (`result.json.previous.1`, `.2`, and so on). If `result.json` is a symbolic link, the CLI archives its target alongside the target file and writes the new result through the same link. Hard links to the earlier file keep pointing to the archived result. If the move fails, the check stops before creating a sandbox. If sandbox creation fails, the CLI exits nonzero with no new `result.json` and prints one line to stderr with the previous result's location, if there was one to move.

## Limits (honest list)

- Only fenced shell blocks are read. A closing fence uses the same marker as the opening fence, is at least as long and has no trailing text. Interactive prompts, GUI steps and steps that need API keys are not handled.
- The first failing step is reported; we do not yet try to auto-repair the README.
- The extraction is rule-based (no LLM), which keeps runs repeatable.
- A whole check stops after 25 minutes by default (`--deadline` or `README_CHECK_DEADLINE`, in seconds; cleanup can add a few minutes), and at most 1 MB of output per stream is kept on the host (`README_CHECK_MAX_OUTPUT`); the run still ends by deleting its sandbox. Only if the MCP server has to stop a stuck check from outside is the sandbox left to stop by itself.
- Written and tested against the Daytona CLI 0.231 (`daytona create` / `exec` / `delete`). The 0.x line that Homebrew installs as `daytona-v0` (0.234.0) has the same commands and flags (checked by its help only, no sandbox run yet). Not supported yet: the 2.x CLI (checked against 2.3.0 by its help and reference only, no sandbox run). There the commands moved under `daytona sandbox …`, `--ttl` and `--auto-delete` are gone, and the old `daytona create` exits with an error, so a run stops before any sandbox is created.

## License

MIT
