<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Safety: what qd changes, and what it keeps

qd runs commands on many machines at once, can change their kernel
settings, and keeps everything that comes back. This page says what it
can change, the guards it puts in the way, and where each is described
in full. Part of [the manual](README.md). To report a security problem,
see [SECURITY.md](../SECURITY.md).

## What qd changes on a host

- **The command you give, as you.** `qd run`, `qd ask` and `qd do` run
  over your own `ssh` (or `srun`, `pdsh`, `clush`), with your account's
  rights, and under `sudo -n` only with `--sudo`. qd adds no access of
  its own and installs nothing on the hosts. Whatever the account may do,
  a command given to qd may do on every host at once.
- **Files it pushes.** `--push` and `--script` copy files into a
  directory of the run's own, and qd removes only that directory, after
  checking on the host that it is this run's
  ([Scripts, sudo, and safety](running.md#scripts-sudo-and-safety)).
- **Tools it drives.** `qd do` runs matrix_orchestrator, iperf_orchestrator
  and the rest, which start servers and agents on the hosts and stop them
  again. What they change is theirs to say, in their own manuals.
- **Kernel settings, in an experiment.** A design that varies a sysctl
  or a setting with a get and a set command changes it on every host it
  runs on. qd keeps each value in the store before it sets anything,
  and puts it back when the run ends, when a point fails, on
  `--max-fail`'s stop and on Ctrl-C
  ([Experimenting on a host's settings](larger-jobs.md#experimenting-on-a-hosts-settings)).

### When a setting was not put back

A host that went away, or a set that failed, can leave a setting
changed. qd says so, names the host and the setting, and exits 1. Then:

```bash
qd doe status NAME      # which settings a design has not put back, and where
qd doe restore NAME     # put them back; run again, it changes nothing
```

Another design is refused on a host where one has left a setting
changed, so it cannot record a value that is not the host's own. The
values kept are in the store (`qd show ds:qd.doe_settings`), so they
outlive the run, the shell and the machine's restart.

## The guards

None of these is a sandbox. They stop mistakes and commands that are
out of scope; what an account may do on a host is still decided by its
`ssh` and `sudo` rights there.

| Guard | What it does | Where |
|---|---|---|
| `--dry-run` | prints what would be sent to each host, and contacts none | [Scripts, sudo, and safety](running.md#scripts-sudo-and-safety) |
| `--first N`, `--limit N` | a canary on N hosts first; refuse more than N without `--yes` | the same |
| the mutation guard | `rm -rf`, `mkfs`, `reboot` and the like are refused without `--yes` (a typo guard) | the same |
| `--allow FILE` | only the commands the file's patterns match may run | [Allow-lists and read-only](running.md#allow-lists-and-read-only) |
| `--read-only` | only qd's own probes and allow-listed commands; no `--push`, `--sudo` or `qd do`, and no design that sets anything | the same |

A run made under a policy says so in its notes, and a refused command is
logged with who tried it.

## What qd keeps

The store keeps every answer whole: what each host printed, its exit
status and its errors, the command, who ran it and from where, and the
fingerprint of each ssh key offered, never a key
([Who ran it](stores.md#who-ran-it)). So:

- **Whatever a command prints is kept.** A command that prints a secret
  (a token in an environment dump, a password in a config file) puts it
  in the store, in its git history, and in every export and report made
  from it. Do not run such a command through qd, or run it with
  `--no-store`.
- **An export carries everything.** `qd store export`, `qd export` and
  `qd report` hold what the runs hold; share them as you would the hosts'
  own output.

## `qd web`

The browser view listens on 127.0.0.1 unless told otherwise. Anywhere
else it needs a token on every request, can serve https, and writes
nothing but the floor-plan overlay, and that only with `--allow-writes`
([Sharing it on the network](reading.md#sharing-it-on-the-network)). Without
`--tls-cert` the token and the data cross the network in the clear, and
`qd web` says so when it starts.
