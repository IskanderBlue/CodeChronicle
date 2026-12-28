# CLAUDE.md

See [AGENTS.md](AGENTS.md) for assistant rules, commands, and repository conventions.
See [docs/architecture.md](docs/architecture.md) for the full architecture reference and design rationale.

## Git Safety

More than one session works in this tree at the same time. These rules come
from `CodeChronicleMapping/AGENTS.md`. They apply in each tool (Bash,
PowerShell, a script), also when no guard stops the command.

- Never run `git show`, `git cat-file`, `git checkout` (also
  `checkout-index`), `git restore`, `git stash`, `git revert`, `git clean` or
  `git reset --hard`.
- To compare with the committed version, use `git diff -- <path>` or
  `git log -p -- <path>`. For the staged text, use `git diff --cached -- <path>`.
- To undo your own change, edit the lines back. Do not replace the whole file.
- Run `git switch`, `git rebase`, `git merge`, `git cherry-pick`,
  `git branch -D`, `git push`, `pip install` or `pip uninstall` only when the
  owner asks for that command. A push to `main` deploys the product.
- Never force a push. Never merge a pull request.
- Commit only when the owner authorizes it in that turn. Stage files only
  immediately before that commit, and stage only your own changes.
- **The safe-runner** is a hook of the owner (`~/.claude/hooks/safe-runner-hook.py`)
  that checks each Bash and PowerShell command, in every repository. It asks the
  owner, or it refuses. It finds only a part of the commands above, so a command
  that it permits can be forbidden here. When it stops a command, do not go
  around it. It also reads the text inside a command: write a document that
  names these commands with the file edit tools.
