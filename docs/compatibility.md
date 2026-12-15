<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Compatibility: what stays stable, and what qd runs with

What a script, a dashboard or a habit can rely on from one release of qd
to the next, and which versions of Python and of the toolchain qd is
tested with. Part of [the manual](README.md).

## What stays stable

qd is 0.x today. Until 1.0, a minor release (0.59 to 0.60) may change
how something behaves, and `CHANGELOG.md` says what changed and why
under **Changed**. From 1.0 on, the promises below hold: anything they
cover changes only in a major release (1.x to 2.0), and is deprecated
first (*How something goes away*, below).

### Covered

- **Commands and flags.** Every verb and every flag in `qd --help` and
  `qd help VERB`, and every `QD_*` environment variable a flag names,
  keeps its name and its meaning. New verbs and flags can arrive in any
  minor release.
- **Exit status.** 0, 1 and 2 mean what [Exit
  status](conventions.md#exit-status) says. A new kind of finding can
  exit 1; nothing that exits 0 today will exit 1 or 2 for the same
  outcome.
- **Machine-readable output.** What `--format csv`, `--format json` and
  `qd export` write: a column's name, its meaning and its units. New
  columns can be added, so read columns by name, never by position. A
  blank cell means not measured, and is never written as zero.
- **The web API.** Every `/api/*` endpoint `qd web` serves, its
  parameters and its fields. New endpoints, parameters and fields can be
  added; a client must ignore fields it does not know.
- **Stores.** qd reads every store an earlier qd filed: its runs, and its
  own tables (`qd.runs`, `qd.doe_settings`, `qd.peers`, `qd.baselines`
  and the rest). A change to how qd files something keeps reading what
  was filed before (0.59.1's settings record is an example). The store's
  own format is provost's, and its spec is provost's
  `docs/store-format.md`.
- **Configs qd writes.** A design (`qd doe init`, `qd doe new`), a
  campaign, a peer group, a baseline and a host list that a release
  accepts, later releases of the same major version accept too.

### Not covered

- **Text meant for people.** Tables printed to the terminal, messages,
  hints, `--help`'s layout, the terminal explorer's screens and the web
  page's look can change in any release. Parse `--format csv` or `json`,
  never the table.
- **Python imports.** `quarterdeck` is a command, not a library: its
  modules can change in any release.
- **qd's cache** (`~/.cache/quarterdeck/`): it holds what qd can make
  again, such as doe's reports and the floor-plan overlay.
- **What a tool qd drives does.** A probe's columns are what binnacle,
  dcprobe or the command printed. qd keeps them as they came, and a new
  version of that tool can change them.

### How something goes away

A covered command, flag, column or field that is to be removed is first
deprecated. It keeps working, it says it is deprecated when used, and
`CHANGELOG.md` lists it under **Deprecated** with what to use instead.
It is removed no sooner than the next major release.

---

## Supported versions

The machine qd runs on (the one you drive the fleet from):

| | Needs | Tested in CI |
|---|---|---|
| **qd** | Python 3.6 or later, standard library only | Python 3.6 (in a container), 3.9, 3.12 and 3.13 |
| **provost**, which keeps everything (required to file; `--no-store` runs without it) | 2.1.0 or later; provost itself needs Python 3.8. 2.28.0 or later files a small run in under half the time, and adds `provost store check` | 2.1.0 and PyPI's newest, on every pull request and every push to `main` |
| **binnacle**, the probes' instruments and campaigns' `muster` (optional) | Python 3.6 or later | PyPI's newest |
| **doe**, for `qd doe` (optional; `pip install doehelper`) | Python 3.9 or later, with numpy, scipy, pandas and matplotlib | PyPI's newest, on 3.12 and 3.13; the 3.6 and 3.9 jobs use a stand-in |
| **Operating system** | Linux or macOS, with OpenSSH's `ssh` and `scp` | Linux |

The hosts qd runs on: anything `ssh` (or `srun`, `pdsh` or `clush`)
reaches with a POSIX `sh`. Nothing is installed there. qd's own probes
read Linux's `/proc` and `/sys`, and binnacle's need Python on the host;
a command you give needs only what it uses.

A tool qd drives is a command it finds on PATH, never an import, so
each can have its own Python: provost and doe can live in a newer
Python than the one qd runs in.
