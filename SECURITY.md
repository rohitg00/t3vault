# Security

## Reporting a vulnerability

Report it in private at https://github.com/rohitg00/t3vault/security/advisories/new, which is "Report a vulnerability" on the repository's Security tab. Please do not open a public issue or pull request for it.

Never put a real key in a report, an issue or a pull request. A made-up value shows the problem just as well.

## What counts

- A t3vault command prints a stored value, or sends one anywhere other than its provider during a check.
- One stored value reads back as more than one variable, or as a different value.
- A name that t3vault refuses can be stored, or is passed on by `run`.
- The vault file or directory is left readable by another user.
- A stored key is lost or changed by t3vault itself.

## What does not

These are limits of the design, described under "Security model" in the README:

- A program that runs as the same user reads the vault file.
- A command started with `t3vault run` prints or sends the keys it was given.
- A stored name that the lists do not refuse changes what a started command does. The lists cover the best-known names, and an addition is welcome as an ordinary issue or pull request.
- The vault file is read from a backup or from a disk that is not encrypted.

## Versions

Fixes go into the latest version on `main`.

t3vault is published only in this repository. There is no t3vault package on PyPI, npm or Homebrew, and a package with this name there is not this project.
