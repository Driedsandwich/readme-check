# For AI agents

README Check tells you, before you install anything on a real machine, whether a repository's README install steps actually work — by running them in a fresh, throwaway Daytona sandbox.

## Call it

- MCP (stdio): `python mcp_server.py` → tool `check_readme(url: str) -> str` (JSON).
- CLI: `python readme_check.py <github-url> --out <dir>` → prints one JSON line; full detail in `<dir>/result.json`.

## Output (JSON)

| field | meaning |
|---|---|
| `status` | `passed` (no step failed — read `steps`: `timeout` and `box_limit` steps were not verified) / `failed` / `clone_failed` / `invalid_url` / `no_steps` (no install step was found, or the README could not be read) / `incomplete` (the overall time limit was reached; a step was cut off or not run) / `error` (MCP only: no result) |
| `error` | with `invalid_url`: why the URL was refused (only `https://github.com/<owner>/<repo>` is accepted); with `error` (MCP only): why there is no result |
| `extracted` | number of install/setup steps found in the README |
| `steps[]` | `{line, cmd, status: pass/fail/skip/timeout/box_limit, exit_code}` in README order |
| `first_failure` | `{line, cmd, exit_code, error_line}` — the README line that broke and the real error text |
| `box_python`, `last_commit` | sandbox Python version and the repo's last commit date (tells "stale README" from "odd environment") |
| `reason`, `reason_by` | one-line explanation (LLM on Nosana) or the raw error line as fallback |
| `sandbox_deleted` | `true` when the run ended by deleting its sandbox (the normal end, also after `failed` or `incomplete`) |
| `readme_exit_code` | present when reading the README failed (non-zero exit code) |
| `deadline_hit`, `readme_truncated` | present when the overall time limit was reached, or when the README was longer than the output limit and only its start was read |

## How to use the answer

- `invalid_url` → nothing was run; pass a plain `https://github.com/<owner>/<repo>` URL.
- `error` → the check gave no result; this says nothing about the README.
- `no_steps` → nothing was run; check the README by hand or with another tool.
- `failed` → do not run the README as-is on the user's machine; report `first_failure.line` and `error_line`, and adapt (e.g. pin an older Python) before installing.
- `box_limit` steps are sandbox network limits, not README bugs.
- `timeout` steps did not finish in their time (240 s, or less near the overall limit); treat as unknown.
- `incomplete` → the whole check stopped at its overall time limit; treat the steps that were not run as unknown.
