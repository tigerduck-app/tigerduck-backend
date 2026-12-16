# tigerduck-backend

The server is in `server/`, with its rules in `server/AGENTS.md`; the operator portal is in
`portal/`, specified in `docs/portal/MOCK-SPEC.md`.

## Commits

- A fix made before a branch's first push goes into the commit it corrects
  (`git commit --fixup=<sha>`, then `git rebase --autosquash --gpg-sign origin/dev`), so a pull
  request opens without commits that fix its own earlier ones. `git diff ORIG_HEAD HEAD` is empty
  when the fold kept the tested tree. A fix made after the push is a new commit: rewriting a
  pushed branch moves review comments off their lines.
