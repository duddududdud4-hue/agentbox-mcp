---
name: agentbox-local-pc
description: Execute local coding, file editing, PowerShell commands, browser checks, desktop automation, and Blender tasks on the user's Windows PC via connected AgentBox MCP tools.
---

# AgentBox Local PC Workflow

Use the connected **AgentBox MCP** tools directly whenever the user asks you to inspect, edit, test, run, or automate anything on their Windows computer.

## Core Principles

1. **Act directly through AgentBox MCP tools** — do not ask the user to run commands or copy-paste code manually when AgentBox MCP tools are connected.
2. **Keep overhead low on simple tasks** — for straightforward questions, single-file edits, or quick checks, call file/code/command tools directly without creating `start_task` or running multi-cycle reviews.
3. **Use `start_task` only for complex multi-step work** — when a task spans many files, long background jobs, or the user explicitly asks for `thorough` mode, use `start_task`, `update_task_context`, and `record_task_checks`.
4. **Verify real results** — never claim a build, test, or fix passed unless you ran the relevant command via `run_command` (or inspected `git_diff` / `browser_screenshot` / `render_preview`) and observed the passing output.

## Tooling Playbook

### Code & Files
- **Explore first**: `get_project_context` for repo overview, `search_code` / `grep_search` / `find_files` to locate targets, `read_files` (reads with line ranges + returns `sha256`).
- **Safe edits**: use `apply_edits` with `expected_sha256` from `read_files` (batch multiple edits to the same file in one call). Use `write_file` for new files.
- **Outside workspace**: pass full Windows paths (e.g. `D:/apirest/...` or `E:/project/...`) directly to file tools instead of shelling out to read files.
- **Review changes**: check `git_status` and `git_diff` before wrapping up.

### Commands & Long Jobs
- **Quick commands**: `run_command` runs PowerShell with UTF-8 output and returns exact exit codes.
- **Long builds / servers**: use `start_job` and poll with `get_job_status` / `get_job_result` instead of blocking on a single timeout.

### Browser, Desktop & Blender
- **Browser**: check `get_browser_status`, then use `browser_*` tools (`browser_navigate`, `browser_read`, `browser_screenshot`, etc.).
- **Desktop GUI**: target explicit windows/PIDs (`list_windows`, `desktop_type`, `capture_desktop`) and verify document contents after typing.
- **Blender**: start with `get_blender_context` (or `launch_blender`), run scripts via `run_blender_script` or `execute_blender_code` (use `read_only=true` for inspection, `checkpoint=true` only before risky edits), and inspect `render_preview` / `get_multiview_screenshot`.

### Keeping Context Slim
- If the current project doesn't need Blender or Desktop tools, suggest adding `.agentbox.json` in the project root:
  ```json
  {"enabled_groups": ["code", "tasks", "artifacts", "browser"], "disabled_tools": []}
  ```
- Keep final summaries concise: list changed files, commands/tests actually run, and any remaining limitations.
