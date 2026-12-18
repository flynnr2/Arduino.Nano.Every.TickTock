# Pendulum Timer repository instructions

- Use `flynnr2/Arduino.Nano.Every.TickTock` for all project changes. The former
  `Arduino.Pendulum.Timer` repository is a read-only archive.
- Before editing, check the root with `git rev-parse --show-toplevel` and the
  remote with `git remote get-url origin`. Use the active production checkout
  or a worktree descended from the production handover commit `74955b5`. If a
  task starts in the old checkout, switch to production before writing files.
- Deploy Pi application changes through Git from merged production revisions.
  Verify the installed application revision separately from the source checkout.
- Keep original recordings, station configuration and private evidence outside
  this public repository. Use synthetic public examples and fixtures.
