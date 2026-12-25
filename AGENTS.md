# For AI agents

README Check tells you, before you install anything on a real machine, whether a repository's README install steps actually work — by running them in a fresh, throwaway Daytona sandbox.

## Call it

- MCP (stdio): `python3 mcp_server.py` → tool `check_readme(url: str) -> str` (JSON).
- CLI: `python3 readme_check.py <github-url> --out <dir>` → prints one JSON line; full detail in `<dir>/result.json`.

## Output (JSON)

| field | meaning |
|---|---|
| `status` | `passed` (at least one real command was checked, every step that ran passed, and the README was within the output and step limits) / `not_verified` (no step failed, but nothing real was checked — only `cd` steps — or a `timeout` / `box_limit` step is left) / `failed` / `clone_failed` / `invalid_url` / `no_steps` (no install step was found, or the README could not be read) / `incomplete` (the overall time limit was reached, the README exceeded the output limit, or it had more install steps than the step limit) / `error` (MCP only: no result) |
| `error` | with `invalid_url`: why the URL was refused (only `https://github.com/<owner>/<repo>` is accepted); with `error` (MCP only): why there is no result |
| `extracted` | number of install/setup steps taken from the README, up to the step limit; steps beyond it are counted in `steps_over_limit` |
| `verified_steps` | number of steps that really ran in the sandbox and exited 0 (plain `cd` steps are not counted; they run in the sandbox too, and are recorded as `pass` when the `cd` succeeds) |
| `steps[]` | `{line, cmd, status: pass/fail/skip/timeout/box_limit, exit_code}` in README order |
| `first_failure` | `{line, cmd, exit_code, error_line}` — the README line that broke and the real error text |
| `box_python`, `last_commit` | sandbox Python version and the repo's last commit date (tells "stale README" from "odd environment") |
| `reason`, `reason_by` | one-line explanation (LLM on Nosana) or the raw error line as fallback |
| `sandbox_deleted` | `true` when the run ended by deleting its sandbox (the normal end, also after `failed` or `incomplete`) |
| `readme_exit_code` | present when reading the README failed (non-zero exit code) |
| `deadline_hit`, `readme_truncated` | present when the overall time limit was reached, or when the README was longer than the output limit and only its start was read |
| `steps_over_limit` | present when the README had more install steps than the step limit (12 by default): the number of steps not run |

## How to use the answer

- `invalid_url` → nothing was run; pass a plain `https://github.com/<owner>/<repo>` URL.
- `error` → the check gave no result; this says nothing about the README.
- `no_steps` → nothing was run; check the README by hand or with another tool.
- `not_verified` → treat it as unknown, not as a pass: read `steps` to see which were `timeout` / `box_limit`, or whether only `cd` steps were found (`verified_steps` is 0).
- `failed` → do not run the README as-is on the user's machine; report `first_failure.line` and `error_line`, and adapt (e.g. pin an older Python) before installing.
- `box_limit` → the step failed and its output contained a sandbox network diagnostic. The network is the likely cause, but the README may also be wrong; treat as unknown.
- `timeout` steps did not finish in their time (240 s, or less near the overall limit); treat as unknown.
- `incomplete` → use `deadline_hit`, `readme_truncated` and `steps_over_limit` (the number of install steps beyond the step limit, 12 by default, which were not run) to identify the limit reached. Treat steps that were not read or run as unknown.

## Changed

- `not_verified` is new. Runs that earlier ended as `passed` with only `cd` steps, or with a `timeout` / `box_limit` step left, now end as `not_verified`. `passed` now always means at least one real command was checked. See [CHANGELOG.md](CHANGELOG.md).
- The CLI's one-line summary keeps `passed` as the count of `pass` steps (`cd` included) and adds `verified_steps`.
