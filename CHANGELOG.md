# Changelog

## Unreleased

### Changed

- **`passed` now needs a checked step.** A run that has no failed step but checked nothing real — only `cd` steps, or a step left `timeout` or `box_limit` — now ends as the new status `not_verified` instead of `passed`. Agents should treat `not_verified` as unknown. Results with a real installed step and no `timeout` / `box_limit` step are unchanged.
- `result.json`, the CLI summary line and the MCP tool's answer add `verified_steps`: the number of steps that really ran in the sandbox and exited 0 (`cd` steps are not counted). The summary line's `passed` count is unchanged (`cd` steps included).
- The report page shows `NOT VERIFIED` for `not_verified`, and counts only checked steps there (`cd` steps are not counted).
- Without `DAYTONA_BIN`, the tool now calls `daytona-v0` when it is on PATH (the 0.x CLI line, installed by `brew install daytonaio/cli/daytona-v0`), and `daytona` otherwise.
- Sandbox commands, the checker started by the MCP server and the explanation step no longer read the caller's standard input (the MCP server talks over stdio).

- `cd` runs in the sandbox. A line such as `cd src && make install` is executed as written, and later steps continue in the folder it ends in. A `cd` into a missing folder stops the run as `not_verified`; before, later steps ran in another folder.
- Install steps beyond `--max-steps` end the run as `incomplete` with `steps_over_limit`, not `passed`.
- Lines continued with a backslash are one step, and a README that clones its own repo with options (`--depth 1`) starts in an empty folder.
- `explain.py` keeps the original `result.json` when its write fails.

### Known limits

- The Daytona CLI 2.x is not supported yet (checked against 2.3.0 by its help and reference only). Use the 0.x line (`daytona-v0`, 0.234.0 checked by its help only). See the Limits section of the README.
