# Pendulum Timer repository instructions

- Use `flynnr2/Arduino.Nano.Every.TickTock` as the primary project repository for
  development, tests, commits, and pushes. The former `Arduino.Pendulum.Timer`
  repository is a read-only reference. Its historical `AGENTS.md` still describes
  development in that checkout and publication via a snapshot publisher. Treat
  that publication workflow as archival and make project changes directly here.
- Before editing, check the root with `git rev-parse --show-toplevel` and the
  remote with `git remote get-url origin`. Use the active production checkout
  or a worktree descended from the production handover commit `74955b5`. If a
  task starts in the old checkout, switch to production before writing files.
- Deploy Pi application changes through Git from merged production revisions.
  Verify the installed application revision separately from the source checkout.
- Keep original recordings, station configuration and private evidence outside
  this public repository. Use synthetic public examples and fixtures.
