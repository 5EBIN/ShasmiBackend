@AGENTS.md

## Claude-specific
- Plan before code for anything beyond a one-file fix: write the spec, stop, wait for approval.
- Build from an approved spec in a fresh session or thread, not the one that planned it.
- Reviews run in a fresh session or subagent: "check every requirement and edge case has a
  test; report correctness gaps with file:line; skip style".
- Show evidence: the command you ran and its output. "Tests pass" alone is not evidence.
- If a check's error message tells you which symbol to reuse or which command to rerun, do that.
- Parallel local sessions: one git worktree each (`claude --worktree <name>`); add
  .claude/worktrees/ to .gitignore and list .env in .worktreeinclude.
