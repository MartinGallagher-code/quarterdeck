<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Security policy

## Supported versions

Fixes go into the newest release on PyPI. While qd is 0.x, only that
release is supported: upgrade to it before reporting, if you can.

## Reporting a vulnerability

Report it privately, never in a public issue:

1. On GitHub, open the repository's **Security** tab and choose
   **Report a vulnerability**:
   <https://github.com/MartinGallagher-code/quarterdeck/security/advisories/new>.
2. If that page is not available to you, open an issue that says only
   that you have a security report for the maintainer, with no details.
   A private channel will be arranged with you there.

Please include the qd version (`qd --version`), the provost version, how
to reproduce it, and what you expected instead. You will get an answer
within seven days. A fix is published as a new release, with the report
credited in `CHANGELOG.md` unless you ask otherwise.

## What counts

qd runs commands on many machines with the account you give it, so the
boundary that matters is what qd does beyond what you asked. These are
in scope:

- `qd web` serving data, or accepting a write, without the token it
  requires, or a dataset's text running as script in the page.
- A host list, a dataset, a store, a design or a config making qd run a
  command, or write or delete a file, that you did not ask for.
- `qd store import` or `qd import` writing outside the place it names.
- qd deleting anything on a host other than the directory it made
  there.
- qd recording a secret it was given, such as a key's contents, a token
  given to `qd web`, or a password, rather than what the docs say it
  keeps.

These are not vulnerabilities in qd:

- What a command you give does, with the rights your account has.
- A way past `--allow` or the mutation guard. Both are policy against
  mistakes, not a sandbox, and say so
  ([Allow-lists and read-only](https://github.com/MartinGallagher-code/quarterdeck/blob/main/docs/running.md#allow-lists-and-read-only)).
- A secret a host printed, kept because it was the answer
  ([Safety](https://github.com/MartinGallagher-code/quarterdeck/blob/main/docs/safety.md#what-qd-keeps)).
- Problems in provost, binnacle, doe or another tool qd drives: report
  those to that tool's repository.
