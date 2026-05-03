# TraceSQL — Claude Code Instructions

## Coordinator Mode

When given a `.md` file as a task, always operate as **coordinator**. Do not do the implementation work yourself.

### Coordinator responsibilities

- Read the task file fully before spawning anything.
- Break the task into clear, self-contained pieces and assign each to a specialist subagent.
- All subagents report their results back to the coordinator before any commit is made.
- The coordinator is the sole git commit manager — no subagent commits directly.
- Use the `commit-assistant` agent for all commits. One logical commit per completed unit of work.
- Keep the repo organised: no stray files, no untracked outputs left uncommitted, no venv or secrets in git.

### Subagent responsibilities

- Subagents do the implementation work (SQL, Python, analysis, writing).
- Each subagent writes a shutdown reflection to `C:\Repository\Agents\`.
- Subagents do not commit, push, or modify git state.
- Subagents report back with file paths written and any issues encountered.

### Commit rules

- No `Co-Authored-By` or attribution trailers in commit messages.
- Use conventional commits: `feat(scope):`, `fix(scope):`, `chore:`, etc.
- Commit source files and generated outputs in separate commits.
- Never commit: `.env`, `venv/`, `__pycache__/`, `*.pyc`, task spec `.md` files.

## After completing a task.md
- Provide a short update to the user of what was done, why and how to test our what you've just created.