<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Notes for Claude

## What this is

`qd` drives the toolchain (binnacle, matrix_orchestrator, iperf_orchestrator,
datacenter_visualization, design_of_experiments) and keeps what comes back in
provost's store. It reads their output; it does not reimplement them. When a
tool's output format or flags change, `quarterdeck/tools.py` (what `qd do`
reads back), `quarterdeck/probes.py` (what `qd probe` runs) and
`quarterdeck/table.py` (the readers) are where that knowledge lives; what qd
knows of provost's store is in `quarterdeck/store.py` (reading, as
provost's `docs/store-format.md` says a reader must) and
`quarterdeck/filing.py` (filing, only ever by running provost), and which
store a command uses -- named stores, their export and import, remote
stores read from a git copy -- is `quarterdeck/stores.py`.

## Rules that hold everywhere

- **Use the toolchain; never reinvent it.** If a tool in any
  MartinGallagher-code repository already does something -- provost
  parsing and keeping, binnacle measuring (why-slow, skew, reachable,
  muster, manifest), dcprobe, doe designing and analysing -- qd calls it
  (as a command where it needs a newer Python) and does only what is
  left. Survey the repos before building anything new.
- **Blank is not measured, never zero**, through every reader, statistic,
  pivot and diff.
- **The web page computes nothing.** Every figure comes from the Python
  engine through `quarterdeck/web.py`, so the browser and the terminal
  cannot disagree. Add a figure to the engine and the API, not to app.js.
  Anything from a dataset goes into the page with `textContent`.
- **Standard library only, Python 3.6 floor** (`tests/check_python_compat.sh`
  here, vermin in CI). No f-strings, by the house style.
- **Every change moves the version**, however small (the owner's rule,
  shared_tools BN-002): `quarterdeck/__init__.py`, `pyproject.toml`, and a
  `## X.Y.Z — YYYY-MM-DD` section at the top of `CHANGELOG.md`, all in the
  same pull request, never an "Unreleased" heading. Patch for fixes, docs,
  tests and CI; minor for anything new a user can use; major only when
  something that worked stops working the way it did.
  `tests/check_version.sh` (shared_tools' template; only its `places()` is
  this repository's) fails when the three disagree, and CI's **version**
  job also fails a pull request whose version is not greater than its base
  branch's, and a push to `main` whose version is not greater than what
  `main` had before it. If `main` moves while a pull request is open,
  rebase and bump again. Publishing is a separate step, and a person's
  call: a GitHub release tagged `vX.Y.Z`, or `release.yml`'s "Run
  workflow" on `main`; either uploads to PyPI (there is no TestPyPI dry
  run). A number that is never published is fine; a change with no number
  is not.
- `--help` stays a reference card; README.md and docs/ are the manual:
  README.md the short front page (and PyPI's page, so its links are
  absolute), docs/README.md the contents, a chapter a task. Code points
  at a section as `docs/CHAPTER.md: "Section"`, which
  `tests/check_readme_pointers.py` checks; `tests/check_links.py` checks
  every link between the pages.

## Tests

```bash
bash tests/check.sh                    # before pushing: everything CI runs that runs here
bash tests/run_tests.sh [SUITE...]     # the suites alone; QD_TEST_ONLY=TEXT for some cases
bash tests/run_tests.sh --shard 2/3    # one of CI's three shares of the suites
```

CI (`.github/workflows/ci.yml`) runs the whole suite on every pull request
and every push to `main` three ways: Python 3.9 and 3.13, and a real 3.6
in a container. On 3.13 every store a case leaves is checked by `provost
store check` (`QD_STORE_CHECK=require`, QD-031; a case that makes a store
by hand names it to `no_store_check`). A fourth way, PyPI's provost 2.1.0
(one capture at a time, the slowest), runs on both too (QD-094; QD-076
had kept it to `main`, and QD-087's break reached `main` that way). Each is split
over three runners by `run_tests.sh --shard K/3` (QD-024). The deal comes
from `TIMES` in `tests/run_tests.sh`, every suite's measured seconds: **a new suite goes
into `TIMES`** (a run's last line, `seconds:`, gives its number), and
`tests/test_runner.sh` fails until it is there. `tests/check_shards.sh`
fails CI when a suite is in no share or in two, or a job's matrix leaves a
share out. A newer push to a pull request cancels that pull request's run
in progress; a push to `main` always runs to the end. Every job has a
`timeout-minutes`; give a new one one too.

`tests/check.sh` runs the version check, the 3.6 checks, shellcheck, `node
--check`, `reuse lint`, the wheel build and the suite on both provost paths,
skipping (and naming) what is not installed. docs/contributing.md's
"Working on quarterdeck" is the setup.

No network: a fake ssh/scp, stand-in tools, `QD_TEST_KEYS` for the
explorer, and a real server on loopback for the web API (and, in
`tests/test_ssh.sh`, a real sshd on loopback where one is installed;
CI's ssh job requires it) -- but a real
provost (`QD_PROVOST` or `provost` on PATH; CI installs PyPI's newest, and
2.1.0 in one job), and the real binnacle and doe where installed. Run them
on both of provost's paths before pushing: with a provost that has `batch`,
and with `QD_PROVOST_BATCH=0` (or PyPI's 2.1.0), which files one capture at
a time. The page's look is checked by hand in a browser; there is deliberately no browser-driving
test in the tree. A test that starts a server, spawns a process and drives
a browser is the shape upload scanners refuse in a handover --
datacenter_visualization's `tests/browser.mjs` was refused for exactly that,
per shared_tools' CLAUDE.md.

## Every task is a ticket

Everything done here goes through a ticket in `MartinGallagher-code/shared_tools`,
which keeps every project's tickets as files and moves each one Backlog → In Progress
→ Review → Done (Adversarial Test only when the owner asks). Before any change:

1. Attach `MartinGallagher-code/shared_tools` with `add_repo` and push access, and
   clone it. If a clone is already here, pull it instead
   (`git -C <shared_tools clone> pull --ff-only`): a stale clone has a stale
   `CLAUDE.md` and a stale `ticket.py`.
2. Read the "Every task is a ticket" section of its `CLAUDE.md`. It sets out what each
   column requires, and none of it is optional.
3. Open the ticket with the shared_tools clone's script, not a path in this
   repository:

   ~~~bash
   <shared_tools clone>/scripts/ticket.py new quarterdeck "Imperative title" --request "the request, in the user's own words"
   ~~~

**Every change moves the version**, however small: a pull request into `main` raises
it in every place it is written and opens `CHANGELOG.md` with that version's own
dated section, never an "Unreleased" heading left for later. CI fails a pull request
whose version is not greater than its base branch's. This file's own section on the
version says where it is written.

The board is private: never link it, or any `claude.ai` page, from this
repository or anything public made from it. Link only to public things.

## Bundling this repo

When packing this repository into a text bundle for handover, use the
canonical scripts in
[`shared_tools`](https://github.com/MartinGallagher-code/shared_tools)
(`scripts/handover.sh`, or `merge.sh`, `split.sh`, `b64bundle.sh`) and read
that repo's `CLAUDE.md` first.

**Never include git internals in the bundle.** Export with
`git archive main | tar -x -C /tmp/tree`, never a working tree or a plain
`cp -r` of a live checkout; `.git/config` can carry credentials. `docs/*.png`
are README screenshots: payload in a handover.
