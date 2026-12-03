# Contributing

Thank you for helping. The short version:

1. **Make a branch** for your change in your **fork** of this repository. (Maintainers work on `beta` directly, after
   the tests pass: CLAUDE.md, "Git workflow".)
2. Set it up for development: `./scripts/setup.sh --dev`, then run the tests: `.venv/bin/python -m pytest -n auto --dist loadfile`.
3. Open a **pull request into `beta`** (never into `stable`). Say what a lab will notice, and add a line to
   `CHANGELOG.md` under a new version (see "Versions" in CLAUDE.md).
4. Once `beta` has run for a while without trouble, a maintainer moves `stable` forward to it.

## Branches

| Branch | Who runs it | How code gets there |
|---|---|---|
| `stable` | labs (the default branch) | a maintainer moves it forward to `beta`, after testing |
| `beta` | labs that test new versions | maintainers push to it, after the tests pass; pull requests from forks |

A server updated with git follows the lab's release channel (`[updates] channel` in its lab file, or Settings →
Server & updates): the branch of the same name. *Run another branch* on the same tab switches one server to any
branch, e.g. a test branch on a test computer. The MISTER PLIS app on a lab's computers runs the commit its server
runs.

## Rules that keep labs safe

- **Never break a lab's data.** Every file format is in docs/FORMATS.md; add a reader for a new one, never change an
  old one. The frozen fixtures in `tests/fixtures/*_v0/` must stay readable.
- **No lab in the code.** A lab's repositories, folders and printer come from its lab file or the Settings page.
- **Tools live in tool sources**, not here (docs/ADDING_TOOLS.md). Tools use only `mister_plis.toolkit`.
- Never put a token, password or a lab's data in a commit.

Contributions are under the project's licence, the GNU General Public License v3.0 or later (LICENSE).

Security problems: please don't open a public issue — write to the maintainers first (see the repository's
*Security* tab).
