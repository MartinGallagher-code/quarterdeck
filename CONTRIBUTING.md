<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Contributing

Thank you for helping. Bug reports and ideas are welcome as
[issues](https://github.com/MartinGallagher-code/quarterdeck/issues).
Report a security problem privately instead, as
[SECURITY.md](https://github.com/MartinGallagher-code/quarterdeck/blob/main/SECURITY.md)
says.

## The contributor licence agreement

quarterdeck is GPL-3.0-or-later, and may also be offered under commercial
licences. So that a contribution can be offered both ways, every pull
request needs its author's agreement to the
[contributor licence agreement](https://github.com/MartinGallagher-code/quarterdeck/blob/main/CLA.md).
You keep the copyright in your work. Agree by leaving this line in the
pull request's description (the template has it):

> I have read CLA.md and agree to it for this contribution and my later ones.

Once is enough: it covers your later pull requests too. A pull request
without it is not merged. If you contribute for an employer, check first
that they allow it.

## Making a change

[Contributing: tests and working on quarterdeck](https://github.com/MartinGallagher-code/quarterdeck/blob/main/docs/contributing.md)
in the manual is the setup, the test suite and what CI runs. In short:

- Every pull request raises the version in `quarterdeck/__init__.py` and
  `pyproject.toml`, and opens `CHANGELOG.md` with that version's own dated
  section.
- Standard library only, and Python 3.6 is the floor.
- A change in behaviour comes with the tests that cover it, and
  `bash tests/check.sh` passes before you push.
