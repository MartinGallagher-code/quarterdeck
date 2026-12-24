<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# Larger jobs: split, coverage, campaigns and experiments

A system in parts: `qd split`, `qd coverage`, `qd campaign` (pacing,
estimates) and designed experiments with `qd doe`. Part of
[the manual](README.md).

## Cutting a host list: `qd split`

```bash
qd split -s hosts.txt --by rack --out lists/     # lists/rack-r1.txt, rack-r2.txt, ...
qd run -s lists/rack-r1.txt -- ...
```

The lists keep each host's attributes, so qd and dcprobe read them as
they were. `--plain` writes names only, for agree, mx and
iperf_orchestrator, which would read `rack=r1` as a host.

| Flag | Lists |
|---|---|
| `--by ATTR` | one per value of an attribute (with `--layout`, the manifest's room, row, rack, slot) |
| `--into N` / `--deal N` | N shards in list order / dealt round-robin |
| `--size N` | waves of N, in list order |
| `--random N --seed S` | N groups at random; `--stratify rack` spreads every rack across them |
| `--ab` | two halves for an A/B comparison, stratified by rack when there is one |
| `--canary N` | the first N, then the rest |
| `--pairs`, `--pairs --ring` | two by two, or each host with the next all the way round |
| `--reachable` | up and down, as binnacle's `reachable` finds them |
| `--answers RUN` | by what each host said in a stored run: identical answers together, the way agree groups a fleet |

Every list keeps its hosts' attributes and is a host file the whole suite
reads. `--format csv` gives `group,host,...` instead.

---

## Which hosts have had it: `qd coverage`

```bash
qd coverage facts iperf burnin -s hosts.txt               # a host a row, a test a column
qd coverage facts iperf burnin -s hosts.txt --owed owed/  # and owed/NAME.txt: the hosts that owe it
qd run -s owed/burnin.txt --name burnin -- ./burnin.sh    # close the gap
qd coverage -s hosts.txt --since 2026-11-01               # covered this month?
```

A campaign keeps its own progress (`qd campaign status`). Ordinary runs
have none, so `qd coverage` answers "has every host had its facts, iperf
and burn-in, and which haven't?" across them. A test is a run's name
(`--name`, a probe's name, a campaign's). The hosts are the list `qd run`
would read (`-s`, `-S`, `--layout`, `QD_SERVERS` or a `hosts.txt`; naming
none is an error, not this machine). For each host and each name it shows
the host's latest answer in any run of that name, and the run it came
from:

| Shown | Counted as | Owed |
|---|---|---|
| `ok` | ok | no |
| `failed`, `timeout`, `push-failed` | failed | yes |
| `unreachable` | unreachable | yes |
| `never`: no run of that name reached the host | never | yes |

The head gives the counts per name: ok, failed, unreachable, never, and
how many hosts owe it.

- **Latest is by when the run started** (`created` in `qd.runs`, then
  the order the store filed them), never by id. Within a run, a host's
  last pass and last try count, as `--rerun` reads them.
- **A `not-run` row is not an answer.** A run stopped before it reached
  a host leaves the host as it was: its earlier answer, or never.
- **A host the runs saw that the list does not hold** is listed apart,
  under the grid, and is not counted.
- **With no NAME,** the eight names run most recently are shown, newest
  first, and the head says how many more there are. `--all` shows every
  one.
- **`--since DATE|RUN`** reads no run that started before it, so an old
  ok is never. A date is `YYYY-MM-DD` (UTC midnight) or
  `YYYY-MM-DDTHH:MM`, UTC. A run (`latest~3`, an id, a name) counts
  itself and what came after.
- **`--owed DIR`** writes `DIR/NAME.txt` for each name shown. It holds
  the hosts that owe the test (never, or not ok) with the attributes the
  list gave them, in the list's order: a host list `qd run -s`, `qd
  probe -s` and the rest of the suite read. A name nothing is owed for
  gets a file with no hosts, so an older list is never left standing.
- **A name the store has no run of** is shown with every host never, and
  qd says so on stderr. A name whose runs are not on the fleet (`qd do`,
  `qd import`) has no host rows and is refused. An empty store with no
  NAME has nothing to show (exit 2).
- `--format csv|tsv|json|ndjson|md` gives the table behind it, a row per
  host and name: `host, name, status, counted, owed, run, when, listed`.
  `when` is when the host's answer started, in UTC. The hosts outside the
  list come last, `listed` no and `owed` blank.

The exit status is 1 when any host in the list owes any name shown (a
finding), 0 when none does, and 2 for a usage error. It reads only
`qd.runs` and `qd.hosts`, never the answers.

---

## A system in parts: `qd campaign`

```bash
qd campaign new burnin -s hosts.txt --by rack -- ./burnin.sh --minutes 30
qd campaign run burnin              # every rack in turn; Ctrl-C and come back later
qd campaign run burnin --parts 2    # or two racks now
qd campaign status burnin           # PROGRESS 5 of 12 parts done, and how each went
qd campaign retry burnin            # the racks that had a host fail, back in the pool
qd compare --group burnin -c temp_c # the racks side by side
```

A campaign is a command and a host list cut into parts, any way `qd split`
cuts one. Which parts are done is binnacle's
[`muster`](https://binnacle.readthedocs.io/en/latest/tools/muster.html) to
keep: its pool hands each part out once, under a lease, so a second
terminal running the same campaign takes the next rack rather than the
same one, and a part whose worker died comes back when its lease runs out.
`muster status --pool ...` reads the same progress. What each part found is
provost's: a part is a run named after the campaign, its campaign and part
on every row. The definition is filed too (`qd.campaigns`), and the pool
can live anywhere every worker can read (`--pool`).

### Pacing: power domains, a ramp, maintenance windows

A burn-in that loads every node on one PDU at once can trip its breaker.
`campaign new` keeps three limits with the campaign, so every `campaign
run` -- resumed, or carried on from another machine -- paces the same:

```bash
qd campaign new burnin -s hosts.txt --by rack --max-per pdu=4 \
    --ramp 6/min --window "Mon-Fri 18:00-06:00" --window "Sat,Sun 00:00-24:00" \
    -- ./burnin.sh --minutes 30
qd campaign status burnin   # at most 4 per pdu; ramp 6/min; windows ... (closed; the next opens Mon 18:00)
```

- **`--max-per ATTR=N`** (repeatable, or `pdu=4,rack=8`): no more than N
  hosts sharing a value of ATTR run at once. ATTR is any host attribute
  in the host list (`node07 pdu=p3 rack=r2`), the same ones `--by` reads.
  Hosts without it share one count rather than going unlimited. Other
  values go past a full one, so a cap holds a PDU back without holding
  the fleet back.
- **`--ramp RATE`** (`6/min`, `1/s`, `120/h`): host starts are spaced
  evenly, so the draw rises in steps. The spacing carries on from one
  part to the next.
- **`--window SPEC`** (repeatable, `;` between several): `[DAYS]
  HH:MM-HH:MM` in local time, days as `Mon-Fri` or `Sat,Sun`, a span past
  midnight belonging to the day it starts (`Fri 18:00-06:00` runs into
  Saturday morning), no days for every day. `campaign run` starts a part
  only inside a window; outside one it starts nothing, says when the next
  opens, and exits 0. A part already running finishes.
- **`--max-watts [ATTR=]W`** (repeatable, or `pdu=7200,rack=12kW`): a
  power budget. No more than W watts are drawn at once by the hosts that
  share a value of ATTR, or by all of them with no ATTR (`--max-watts
  30000`). A host's draw is its `watts` attribute in the host list
  (`node07 pdu=p3 watts=450`), else **`--watts W`**. A host with neither
  is refused before anything starts (an unknown draw is not zero), and
  so is a host that draws more than a budget it falls under, since it
  could never start. A host with no ATTR shares one budget with the
  others that lack it, as under `--max-per`.
- Flags given to `campaign run` override the kept ones for that run.

The caps, the power budget and the ramp hold within one worker. Two terminals running one
campaign each keep their own count; muster still gives them different
parts.

### How long it will take: `qd campaign estimate`

```bash
qd campaign estimate burnin                       # wall time, windows, the load on the fleet
qd campaign estimate burnin --workers 2 --start 2026-11-20T18:00
qd campaign estimate burnin --assume 1800 --json  # where nothing has run it yet
qd campaign run burnin --dry-run                  # the same figures first, then each part
```

Before a campaign starts, `estimate` works out how long it will take
from what the store already holds and the campaign's own pacing:

- **Each host's duration** is the median `duration_s` of its own earlier
  runs of the campaign's command, or of runs named after the campaign (its
  parts, a probe of that name), counting only hosts that answered ok.
  Without any, it is the median over every host that ran it, then
  `--assume SECONDS`. The table names the source for each part (`same
  hosts`, `fleet`, `assumed`) and how many values it rests on. A part
  none of them covers is **unknown**: the wall time is then unknown, never
  zero, and the exit status is 1.
- **The scheduler** is the one `campaign run` uses: `pacing.Gate` with the
  campaign's `--max-per` caps, power budget and ramp, `--jobs` hosts at
  a time. With `--workers N` (1 by default), N workers take parts as
  muster hands them out, each with its own caps, as real workers do.
- **The windows** gate when a part starts, as in a run. A part started
  inside a window runs to its end, and the estimate says by how much it
  overruns the close. A run stops when its window closes, and the
  estimate assumes `campaign run` is started again when the next window
  opens.
- **The result**: the wall time, with a p10-p90 spread from each host's
  own p10 and p90; the windows it takes, with when each opens and closes;
  the most hosts running at once per capped attribute, and the most
  watts per power budget, against what is allowed. `--json` gives the
  same figures. `--start` sets the start time (now by default).

`campaign run --dry-run` prints the same summary, as `#` lines, above
what each part would run.

Two workers filing into one store at the same moment rely on provost's
store lock, and that lock is `mkdir`. Where `mkdir --version` says uutils
coreutils before 0.11.0 (the default on Ubuntu 25.10 and 26.04), two
provost processes can both take it, and a part's answers can be lost. On
such a machine, run one worker per store, or switch the machine to GNU's
`mkdir` (Ubuntu's `coreutils-from-gnu`).

---

## Designed experiments: `qd doe`

**New to it? Start with `qd doe new`.** It asks, one question at a time,
what to measure (a ready-made experiment, a saved probe, or any command
with `{name}` where each setting goes), what to vary and over what range
(each with a suggestion Enter takes), whether you want to know which
settings matter or the best settings, and where to run it. Then it runs
the command once, as a pilot, asks which of the numbers it printed should
get better and which way, and writes the experiment: its plan, how many
runs and how long, and the two commands to run it and analyse it
(`qd doe run NAME.json`, then `qd doe analyze NAME`). Nothing else runs,
nothing is written over, and Ctrl-C stops it with nothing written.

It ends with the one line that writes the same experiment, `qd doe init
NAME --from ... --vary ...` (below, [Any command](#any-command-qd-doe-init---from)),
to type next time or put in a script. Off a terminal, `qd doe new` asks
nothing: it prints that line from what it was given (`--from`, `--vary`,
`--fix`, `--maximize`) and exits 1.

```bash
qd doe new                                  # a question at a time: the experiment written, and how to run it
qd doe plan iperf.json                      # the design doe makes: points, blocks, levels
qd doe check fio-screen.json -s hosts.txt   # is each host ready: fio, room for the file, O_DIRECT, engines
qd doe run iperf.json -s hosts.txt -- 'iperf3 -c peer -P {streams} -w {window}'
qd doe status iperf                         # which points are measured
qd doe analyze iperf -c mbps                # doe's main effects, interactions, ANOVA, power
qd doe analyze iperf -c mbps --optimize     # and its recommended settings
qd doe analyze iperf -c mbps --report       # and keep doe's plots and HTML report
qd doe init net --from 'iperf3 -c peer -J -P {streams}' --vary streams=1..16   # any command: a pilot, then a config
qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat   # a starting config: a screen of fio's settings
qd doe next fio-screen -c read_iops         # a CCD/Box-Behnken follow-up on its big factors
qd doe run fio-screen-read-iops-ccd.json --like fio-screen   # where the screen ran
qd doe surface fio-screen-read-iops-ccd      # doe's response surface: where the best is
qd doe optimize fio-screen -c read_iops --budget 60   # rounds until the optimum: the settings to use
qd doe init fio-drives                      # the screen on every drive of every host (drives=)
qd doe analyze fio-drives-screen --per drive # each drive's own effects (default: per drive model)
qd doe run mx-tune.json                     # a fleet-wide tool: each point one mx run, from here
qd doe init net --from 'iperf3 -c peer -J' --vary sysctl:net.core.rmem_max=212992..16777216   # a host setting
qd doe restore net                          # put back the host settings a stopped run could not
qd doe init --list                          # the ready-made experiments, and doe's systems templates
qd doe init tcp --set peer=db08             # one of them: TCP's sysctls, measured by iperf3
qd doe init tcc --from-doe tcp_congestion_control --from 'iperf3 -c db08 -J -C {congestion_algo}' ...   # doe's template, a real command
```

The last three start from an experiment already written
([Ready-made experiments](#ready-made-experiments-qd-doe-init---list)).
The two before them vary a host's own settings and put them back
([Experimenting on a host's settings](#experimenting-on-a-hosts-settings)).
The one before those measures each point with a tool that reaches the
whole fleet itself, such as mx
([A fleet-wide tool](#a-fleet-wide-tool-qd-doe-run---do)).
The six before it are the steps of a fio tuning study, which
[A fio tuning study, start to finish](fio-study.md) takes in order on
one drive, with what to read in each answer.

The design is
[design_of_experiments](https://github.com/MartinGallagher-code/design_of_experiments)'
(`doe`, `pip install doehelper`): its config names the factors and their
levels and the design (full or fractional factorial, Plackett-Burman,
Latin hypercube, central composite, Box-Behnken, ...), and its generator
lays out the points. qd runs each point on the fleet with every `{factor}`
in the command replaced by that point's level, and files it as a run named
after the design, the factors on every row. `--blocks-by rack` runs the
design's blocks on different racks. A point already measured is not run
again (an interrupted design carries on), and `--count N` measures each
point N times. `qd doe analyze` reduces each point to one response (the
median of the column over the hosts that answered, or `--agg`), writes it
as doe reads results (`run_<id>.json` beside the design's
`design_matrix.json`) and runs `doe analyze`. doe wants Python 3.9 and
numpy; qd runs it as a command, so qd keeps its 3.6 floor.

`-c` takes several columns (`-c mbps,retrans`), or a response of the
config by its name, and with no `-c` qd analyses every response of the
config that names its `column`. They go to doe in one go: each point's
responses are one `run_<id>.json`, and a response a point did not
measure (its hosts failed, or the column is not there) is no key in it
at all, so doe leaves that point out of that response. Blank, never 0.
After the responses per point, qd ranks doe's main effects for each
response (doe's `--csv` tables): the **big** factors are those inside
doe's own 80% Pareto line, each with the level that maximises (or, for a
response the config says to minimise, minimises) it, then the rest.

A config can carry the command its points run (`metadata.qd_command`),
so `qd doe run CONFIG -s hosts.txt` needs nothing after `--`, and what
the design holds still goes in doe's `fixed_factors`, put into the
command by `{name}` like a factor. A design run again with another
command or other fixed factors is refused: `--name` a new one. A point
whose every run failed on every host has measured nothing, and `qd doe
run` runs it again; `--redo` runs every point again.

**Checking a design before its first run: `--dry-run`.** `qd doe run
CONFIG -s hosts.txt --dry-run` prints every point's command as it would
go to each host (with `{drive}`, each drive's), makes every check a real
run makes, and changes nothing: no point runs and no design is filed.
Its last line says how many points, in how many runs, a real run would
measure. A design is filed only when it first runs, so after a dry run
the config can still change -- the file it holds fixed, its command --
and the next run, dry or real, takes it as it now is. Once a design has
run, a dry run of it shows the points left to measure, and is refused
just as a real run is if the command or the fixed factors have changed.

**Checking the hosts before the first point: `qd doe check`.** `qd doe
check CONFIG -s hosts.txt` (or `--like DESIGN`, and every flag `qd doe
run` takes) asks each host, and each drive with `drives=`, whether it can
run the points a real run would measure, and says how to fix what it
cannot. It makes the same checks first as a run (a `/dev/` file is
refused without `--yes`), then runs one small shell script a host or
drive, one ssh each:

- **the command's program**, on the PATH a non-interactive ssh session
  has, with fio's version, and **every other tool the config needs**
  (`metadata.qd_needs`: ethtool for the nic starter, say);
- for a fio command, **the test file's directory**, its filesystem, and
  **the free space** against `--size` (less what of the file is there
  already: fio reuses it);
- **O_DIRECT**, with a 4 KiB `dd oflag=direct`, when `direct=1` is a
  level;
- **every ioengine among the levels**, each with a 4 KiB fio job. This
  is what finds an io_uring that the kernel refuses
  (`kernel.io_uring_disabled`), which fio's parse lets through;
- **every point's command through `fio --parse-only`** (once where
  points share a command, as a design run twice does), which runs and
  opens nothing.

The 4 KiB writes go to one scratch file beside the test file, which is
removed. The test file itself is never written, a device never at all,
and nothing is filed. qd also checks the design itself:

- **A whole-number factor at a level that is not one**, such as the
  middle of a Box-Behnken on 1..32 from a doe older than 0.5.4, 16.5
  (DOE-005), is refused. fio
  3.36's parse takes `--numjobs=4.5` and runs 4 jobs, and reads
  `--bs=4.5k` as 4 bytes, while the point is filed at the level given.
- **A point longer than `--timeout`** is refused, since qd would stop it
  part way.

The check says how long the points take (`--ramp_time` and `--runtime`
a point). It exits 0 when every host is ready, and 1 otherwise, with a
fix for each problem. `--dry-run` prints the check's own command.

**Seeing the effects.** `--report` lets doe make its plots (Pareto, main
effects, half-normal, response surfaces where it fits one) and its HTML
report, and keeps them with the results and config that made them: in
qd's cache (`~/.cache/quarterdeck/doe/`, never the store) unless you
name a directory (`--report out/`, new or empty, or one qd made before,
which it empties first). qd says where the report is. A design's page in
`qd web` charts the same column: a Pareto of effect sizes, a main-effects
chart per factor (the mean response at each level, on one scale) and an
interaction chart for any two factors (a line per level of the second;
lines that are not parallel are an interaction), with a picker for the
column and for how each point is reduced over its hosts. Where the
design ran on more than one host, a third picker chooses whose rows the
page reads: each drive model, each drive or each host, one at a time, or
nothing (every row pooled), as `qd doe analyze --per --group` does (see
"Every drive on every host" below); the points table follows it. The
figures are plain means of the points measured, worked out by qd's
engine; a point not measured is left out of every mean and shows as a
gap, never as zero. Significance, ANOVA and the fitted models are doe's: its report
is linked from the page once `--report` has kept one in the cache.

### Any command: `qd doe init --from`

Which settings of any command matter, or where its best setting is,
without writing a config first (QD-080). Name the command with a
`{name}` for each setting, and give each one its range or its choices:

```bash
qd doe init net --from 'iperf3 -c peer01 -J -t 10 -P {streams} -w {window}K' \
    --vary streams=1..16 --vary window=64..4096   # a pilot, then net.json
qd doe plan net.json                # the points doe lays out
qd doe run net.json -s hosts.txt    # needs nothing after --: the config holds the command
qd doe analyze net                  # which settings matter
```

The config it writes is an ordinary doe config, which `qd doe plan`,
`run`, `analyze`, `next`, `surface` and `optimize` take as they take any
other: the command is its `metadata.qd_command`, and the response its
`responses`, with the provost column that gives it.

- **`--vary NAME=LOW..HIGH`** varies a number between two ends: a
  continuous factor, which doe keeps to whole numbers (`dtype: int`)
  when both ends are whole numbers, so `-P {streams}` is never asked
  for 8.5 streams. **`--vary NAME=A,B,C`** varies a choice (a
  categorical factor), and **`--fix NAME=VALUE`** holds a `{name}` at
  one value (doe's `fixed_factors`), as `--set` does for `qd doe init
  fio`. Each factor's description in the config says which flag gave
  it and why it is the type it is.
- **Everything has to match.** Every `{name}` in the command needs a
  `--vary` or a `--fix`, and every `--vary` and `--fix` a `{name}` in
  the command. A range with its high end first (`8..1`), a single
  level, a choice given twice, and a name qd keeps for its own columns
  (`host`, `run`, `point`, ...) are each refused, naming the problem,
  and nothing is written. `{drive}` is not a factor: with `drives=` it
  is each drive's path, as in `qd doe run`. A `NAME.json` there already
  is refused unless `--force`; `-o FILE` writes another file.
- **The design is `doe suggest`'s.** `--goal screen` (the default) asks
  it for a screen, which tries two levels of each setting (a fractional
  factorial or a Plackett-Burman), so a factor with three choices is
  refused. `--goal optimum` asks for a response surface (a central
  composite or a Box-Behnken), which wants two or more numbers varied
  and no choices; it is refused if doe, within the budget, chooses
  anything else. `--budget N` (30) is the most runs doe may plan for.
  The config's `metadata.qd_suggest` keeps the goal, the budget and
  doe's reasons for the design, and the output says them.

**The pilot.** Before it writes anything, `qd doe init --from` runs the
command once, at the middle level of every factor (the first of a
choice), on the first host, and with `{drive}` on its first drive. It
goes through the same danger guard as `qd run` (a `/dev/` target, or a
word such as `--truncate`, needs `--yes`), and is filed nowhere: provost
parses its answer exactly as `qd doe run` will, in a scratch store that
is removed after. qd lists every number provost found, so the response
can be chosen from what the command really prints:

```
qd doe net -- the pilot: the command once, at the middle levels, on vm; nothing is kept (--no-pilot leaves it out):
  iperf3 -c 127.0.0.1 -J -t 2 -P 8 -w 2080K
  the numbers provost found in its answer (2.01 s):
    #   column                                     value
     1  start.timestamp.timesecs                   1796833209
    ...
    24  end.sum_sent.bits_per_second               93882878025.583344
    25  end.sum_sent.retransmits                   34
    ...
    30  end.sum_received.bits_per_second           93878845122.9612
    ...
    and 372 more, one for each item of a list (start.connected.*, intervals.*, end.streams.*): any of them can be named
```

Columns that repeat once for each item of a list (iperf3's per-stream
and per-interval figures) are folded into the last line, and can still
be named. **`--maximize COL`** or **`--minimize COL`** names the
response (several may be named, each once). With neither, qd asks at
the terminal which number to improve (its `#` or its column) and
whether higher is better. Off a terminal nothing can be asked, so it
fails, naming the flags, and writes nothing. A pilot that fails, or
whose answer holds no number, writes nothing either, and says why.
**`--no-pilot`** runs nothing; then `--maximize` or `--minimize` has to
name the response, and how long the design takes is not known.

Then qd says what it wrote: each factor and its levels, the design and
doe's reason for it, the response (with its value at the pilot), the
pilot itself, and **how long** the design should take: the pilot's
time, times the points, over how many run at once (the hosts, `--jobs`
at a time, and with `drives=` each drive in turn). A point at other
levels may take longer than the middle's, so a pilot longer than 20 s
sets `metadata.qd_timeout` to three times its time (or a `--timeout`
over 60 s, to that), which `qd doe run` then uses as its `--timeout`.

On iperf3 over loopback, the design above, run and analysed:

```
qd doe -- wrote net.json: fractional-factorial, 2 factors, 4 points (--goal screen: which settings matter)
  factor   levels      what
  streams  1 .. 16     whole numbers
  window   64 .. 4096  whole numbers
  ...
  how long   about 8s: 4 points x 2.01 s, the pilot's time, one point after
             another, each on 1 host at once

qd doe -- net: end.sum_received.bits_per_second per point (median over the hosts that answered)
  point  factors                 samples  end.sum_received.bits_per_second
      1  streams=1 window=4096         1                       19708567724
      2  streams=1 window=64           1                       21705114088
      3  streams=16 window=4096        1                       70706702422
      4  streams=16 window=64          1                       83679422233
  ...
  end_sum_received_bits_per_second  big: streams 88% (max 16)
                                    then: window 12%
```

With two factors doe's fractional factorial is the whole two-by-two:
four points, each the corner of a square. `qd doe next net -c
end_sum_received_bits_per_second` takes it on to a central composite
around the settings that matter, as after the fio screen below. A
surface needs two numbers varied, so after a screen of one number `qd
doe next` says so and writes nothing; `qd doe analyze` gives that
number's best level.

### A fleet-wide tool: `qd doe run --do`

Some measurements are not a command on each host but one run of a tool
that reaches the whole fleet itself: mx loads every pair of hosts in its
matrix at once, iperf-orchestrator runs the full mesh, netmesh probes
every path. A design can name such a tool as its measurement. Each point
then runs the tool once, from this machine, exactly as `qd do` runs it
([Driving the toolchain](running.md#driving-the-toolchain-qd-do)), with
every `{factor}` replaced by the point's level. qd files what the tool
left as `qd do` files it, with `design`, `point` and the factors on every
row, so every step after the run works as it does on a per-host design.

mx, tuning its own options. Build the matrix once (who sends to whom, at
what rate and size), then vary how `mx run` drives it:

```bash
mx gen --servers servers.txt --pps 20000 --tx-size 1024   # matrix.csv, once
```

```json
{"metadata": {"name": "mx-tune",
              "qd_do": "mx run --matrix matrix.csv --for 60 --streams {streams} --workers {workers} --sndbuf {sndbuf}"},
 "factors": [{"name": "streams", "levels": ["1", "8"], "type": "continuous"},
             {"name": "workers", "levels": ["2", "8"], "type": "continuous"},
             {"name": "sndbuf", "levels": ["212992", "4194304"], "type": "continuous"}],
 "responses": [{"name": "rep_pps", "column": "mx_rep_pps", "optimize": "maximize"},
               {"name": "loss", "column": "mx_loss", "optimize": "minimize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
```

```bash
qd doe check mx-tune.json             # mx found, its version, every point's arguments; no host is asked
qd doe run mx-tune.json --dry-run     # each point's mx run, as it would go; nothing runs
qd doe run mx-tune.json               # 8 points: 8 runs of mx, one after another
qd doe status mx-tune                 # which points are measured
qd doe analyze mx-tune                # both responses; --per host for each host's own effects
qd doe next mx-tune -c rep_pps        # the follow-up, measured by the same tool
qd doe run mx-tune-rep-pps-ccd.json --like mx-tune
qd doe optimize mx-tune -c rep_pps --budget 30
qd compare --study mx-tune
```

Each point is one `qd do -- mx run ...`: it takes as long as `--for`
holds the load, plus mx's start and collect, and the points run one after
another. qd reads back `reports/` and `mx export`'s numbers, as `qd do`
does, and files them as a run of the point in the design's group. The
tool's own output goes to stderr (`--quiet` hides it), and stdout gets
one line a point: its factors, the tool's exit status, how long it took
and how many tables it left.

**How a response is read.** From the first of the point's tables that
has the column: an exact name first, then a prefix. The results format
that `mx export` writes (`test target value`) is widened to a column per
test, so `mx_rep_pps` and `mx_loss` are columns, one row a host. A
point's value is the median over the hosts (by the table's `host` or
`target` column), or `--agg`, and `analyze --per host` gives each host's
own effects. A row whose own `status` says it failed (`FAILED`, `error`,
`timeout`, `unreachable`, ...) is left out, as a host that failed is on a
per-host design. A point whose run exited non-zero, or left nothing to
file, is run again by the next `qd doe run`. Take mx's responses from
`mx export`'s columns (`mx_*`) rather than the raw reports: mx averages
them over its own window, so a report left over from an earlier point,
by a host that did not report this time, falls outside it.

**A tool that reads a host file: `{hosts}`.** mx takes its hosts from
`matrix.csv`, so `mx-tune` names none and takes no `-s`. A tool that
reads a host list takes it as `{hosts}`, and `-s hosts.txt` (or `-S`,
`--layout`, `--select`) is written to a file for it, one host a line:

```json
"qd_do": "iperf-orchestrator --servers {hosts} --streams {streams} --window {window} run"
```

```bash
qd doe run iperf-tune.json -s hosts.txt
```

Those hosts are the design's (`metadata.qd_do_hosts`): a later run of
it, `--like` and `qd doe optimize` use the same ones, and a run of it
with others is refused. A design with no `{hosts}` refuses `-s` and the
rest, since its tool would never see them.

**Without a config's `qd_do`: `--do`.** `qd doe run CONFIG --do -- mx run
--matrix matrix.csv --streams {streams}` names the tool on the command
line; `qd doe check` takes `--do` too. A config that holds `qd_do` needs
nothing after `--`, and a command after `--` without `--do` is refused
for it: that would run on each host, which is a design of its own. A
`qd do` design is never continued with a command on each host, nor the
other way round: `--name` a new one.

**Checked before any point runs.** The tool must be one this machine can
start: one `qd do` knows that is not installed is refused with how to get
it (`pip install matrix-orchestrator`), and a name that is not a command
here is refused with the tools `qd do` knows. Both exit 127, and no point
has run. `--read-only` refuses the run, as it refuses `qd do`, and a
tool line that looks destructive needs `--yes`, as any `qd doe run`
does. Host
settings (`sysctl:` factors), `{drive}`, `--blocks-by` and
`--drives-together` are per-host ideas and are refused: vary the tool's
own options.

### Experimenting on a host's settings

A factor can be one of the host's own settings rather than an argument
of the command: a sysctl, or anything with a command that reads it and
one that sets it (QD-081). `qd doe run` reads each one on every host and
keeps it in the store before the first point, sets every point's values
and reads them back before it measures, and puts the values it kept
back when it is done. Which receive buffer gives iperf3 the most
throughput, for example:

```bash
qd doe init net --from 'iperf3 -c peer01 -J -t 10 -P {streams}' \
    --vary streams=1..16 --vary sysctl:net.core.rmem_max=212992..16777216
qd doe run net.json -s hosts.txt --sudo   # setting a sysctl needs root
qd doe analyze net -c end_sum_received_bits_per_second
```

`--vary sysctl:KEY=LOW..HIGH` (or `=A,B,C`) varies a sysctl, the factor
named by its key, and `--fix sysctl:KEY=VALUE` holds one at a value for
the whole design. Neither needs a `{name}` in the command. The pilot
leaves the host's settings as they are, and says so. In a config the
same factor is

```json
{"name": "net.core.rmem_max", "levels": ["212992", "16777216"],
 "type": "continuous", "qd_setting": "sysctl:net.core.rmem_max"}
```

and a setting that is not a sysctl is a pair of commands, `{value}`
where the value goes in the one that sets it:

```json
{"name": "governor", "levels": ["powersave", "performance"],
 "type": "categorical",
 "qd_get": "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor",
 "qd_set": "cpupower frequency-set -g {value}"}
```

A fixed factor that is a host setting is named in
`metadata.qd_settings` (`{"net.core.wmem_max": {"qd_setting":
"sysctl:net.core.wmem_max"}}`) beside its value in `fixed_factors`.

A run, on two hosts where `b` caps the buffer at 1000000:

```
qd doe net -- kept net.core.rmem_max on 2 hosts: net.core.rmem_max=212992
qd doe net -- point 1/4 (streams=1 net.core.rmem_max=212992): 2/2 ok  (20261209-173910-net_1)
qd: point 2 of net is not measured on b: net.core.rmem_max=4194304 did not take: it reads 1000000
qd doe net -- put back (point 2 failed there): net.core.rmem_max 1000000 -> 212992 on b
qd doe net -- point 2/4 (streams=1 net.core.rmem_max=4194304): 1/1 ok  (20261209-173913-net_2)
...
qd doe net -- put back (the run ended): net.core.rmem_max 4194304 -> 212992 on a
qd doe net -- 4 of 4 points measured
```

- **Kept before anything is set.** The values read are filed in the
  store (`qd show ds:qd.doe_settings`) before the first set, so a run
  that dies part way still has them. A host whose settings cannot be
  read (no such key, unreachable) runs no point, and is said; with no
  host left, nothing is set at all.
- **Set, then read back.** A point is measured on a host only where
  every setting reads back as the value set. One that did not take (a
  kernel that caps it, a set refused for want of root) is said, that
  host is put back and does not measure that point, and the run exits
  1. The values read back are columns beside the factors,
  `net.core.rmem_max.actual`, in `qd show` beside each run.
- **Put back, however it ends.** On a host as soon as a point fails
  there (the next point sets its own values again), on every host at
  the end, and when the run stops: on `--max-fail`'s stop and on Ctrl-C.
  A design that sets host settings stops at either, where one that does
  not carries on to the next point. Each put-back is read first (one
  already at the value kept is left alone), then read back, and said; a
  setting that cannot be put back (a host gone) is an error naming the
  host and the setting, and the run exits 1.
- **`qd doe restore NAME`** puts back whatever a run could not, on every
  host the design kept values on, or only those `-s`/`-S` name, and says
  what it changed. Run again, it changes nothing. `qd doe status NAME`
  says where a design's settings are not put back.
- **One design at a time.** A design whose settings another design
  changed on a host and has not put back is refused there, naming the
  restore to run: it would keep the other design's value as the host's
  own. A design run again after a stop keeps the values it kept first.
- **What may run.** Every read and set command passes the danger guard,
  `--allow`'s list and `--read-only` as a point's command does, before
  anything runs: `--read-only` refuses a design that sets anything, and
  `--dry-run` lists every command each point would send. Setting most
  settings needs root: `--sudo`, or hosts logged into as root.
- **Settings that apply later.** Many settings take effect only for
  what starts after the change: a socket buffer limit for new sockets,
  a scheduler setting for new processes. Each point's command is
  started after its settings are set, so it sees them; a server started
  before the design (an `iperf3 -s` on the peer) does not, so restart
  it at each point, or vary the setting on the side that the point
  starts.
- **Not yet.** `qd doe optimize` refuses a design that sets host
  settings: run its follow-up with `qd doe next` and `qd doe run
  FOLLOWUP.json --like NAME`, which set them. A value read with a
  double quote in it cannot be kept exactly, so that host runs no point.

### Ready-made experiments: `qd doe init --list`

Some questions come up on every fleet: which congestion control and send
buffer suit these links, what ring size and interrupt coalescing suit
this NIC, whether the CPU governor and turbo matter for this work, what
transparent huge pages do to it, what a drive's tail latency depends on.
qd carries a starting experiment for each (QD-082), written the same way
as fio's screen below: every factor, level and response explained in the
config, the command that measures a point, the tools it needs, and the
host settings it changes, which `qd doe run` puts back.

```bash
qd doe init --list                     # what each tunes and needs, and doe's systems templates
qd doe init tcp --set peer=db08        # writes tcp-screen.json
qd doe plan tcp-screen.json            # the 16 points: 8, twice
qd doe run tcp-screen.json -s hosts.txt --sudo -j 1
qd doe analyze tcp-screen              # what moves throughput and retransmits
```

| Starter | It tunes | Points | Needs | Changes on the host |
|---|---|---|---|---|
| `fio` | fio's parameters on one drive: IOPS, bandwidth, latency | 16 | fio; `--set filename=FILE` | nothing (fio writes the file) |
| `fio-drives` | the same on every drive of every host | 16 | fio; each host's `drives=` | nothing |
| `fio-latency` | block size, queue depth, jobs, read share, engine, for p99 and p99.9 latency | 16 | fio; `--set filename=FILE` | nothing |
| `tcp` | congestion control, send buffer, streams | 16 | iperf3; `--set peer=HOST`; root | two sysctls |
| `nic` | receive ring, interrupt coalescing, streams | 16 | iperf3, ethtool; `--set peer=HOST --set iface=NAME`; root | the NIC's ring and coalescing |
| `cpu` | governor, turbo boost, threads | 16 | sysbench; cpufreq in `/sys`; root | every CPU's governor, the turbo switch |
| `memory` | transparent huge pages, their defrag, access pattern, block | 16 | sysbench; root | THP `enabled` and `defrag` |

Each is a **proposal**: the reason for every factor and level is its
`description` in the file, and `qd doe init` prints the table of them.
Edit levels, drop a factor or add one as with any config. The tools it
needs are listed in the file (`metadata.qd_needs`), and `qd doe check
CONFIG -s hosts.txt` checks that each host has every one of them before
anything is set.

**A value only you know.** A starter holds what it cannot know (the
peer iperf3 talks to, the NIC under test, the file fio writes) as a
fixed factor whose value is a placeholder in angle brackets. `qd doe
init` says which are still to give, `qd doe plan` repeats it, and `qd doe
run` and `qd doe check` refuse to start until each is given, naming the
command that gives it:

```
qd: qd doe run nic-screen.json: iface is not given yet (iface is <the NIC under test, as ip link names it>): qd doe init nic --set iface=VALUE --set peer=db08 --force
```

`--set NAME=VALUE` gives it when the config is written; `--force` writes
over a config already there, and the command it names keeps any value
given before. A config moved or renamed is edited where it is
(`fixed_factors`). `--set` will not take a placeholder as a value.

**Settings are the host's own.** `tcp`, `nic`, `cpu` and `memory` vary
host settings, as [Experimenting on a host's
settings](#experimenting-on-a-hosts-settings) describes: each is read
and kept before the first point, set and read back before each one,
and put back at the end, on Ctrl-C, on `--max-fail`'s stop and on a
host whose point failed; `qd doe restore NAME` puts back what a run
could not. Every one of them needs root: `--sudo`, or hosts logged
into as root.

#### `tcp`: what the sender runs

```bash
ssh db08 iperf3 -s -D                         # the peer: one server, one test at a time
qd doe init tcp --set peer=db08
qd doe run tcp-screen.json -s hosts.txt --sudo -j 1
qd doe analyze tcp-screen
```

Three factors at two levels, every combination, run twice:
`congestion` (`net.ipv4.tcp_congestion_control`, cubic or bbr),
`send_buffer` (the third value of `net.ipv4.tcp_wmem`, 4 MiB or 64
MiB, its first two kept as they were) and `streams` (`iperf3 -P`, 1 or
8). Each point is `iperf3 -c PEER -J -t 10 -O 2 -P STREAMS`, so the first
two seconds of slow start are left out. The responses are
`end.sum_received.bits_per_second` (throughput) and
`end.sum_sent.retransmits`. bbr needs the `tcp_bbr` module (`modprobe
tcp_bbr`): a host where the set does not take measures none of its bbr
points, and the run says so. `-j 1` runs the hosts in turn, because one
`iperf3 -s` serves one test at a time; give each host its own peer to
run them at once. The peer's receive buffers are its own: this screen
changes only the sender.

#### `nic`: what the receiving NIC does

```bash
ssh db08 iperf3 -s -D
qd doe init nic --set peer=db08 --set iface=ens1f1
qd doe check nic-screen.json -s hosts.txt
qd doe run nic-screen.json -s hosts.txt --sudo -j 1
qd doe analyze nic-screen -c throughput,cpu
```

The host under test receives (`iperf3 -R`). `rx_ring` is the receive
ring (`ethtool -G IFACE rx`, 512 or 4096), `rx_usecs` the interrupt
coalescing delay (`ethtool -C IFACE rx-usecs`, 4 or 64 us), and
`streams` 1 or 8, which spreads the flows over the NIC's queues. Adaptive
coalescing is turned off while it runs (`adaptive_rx`, a held setting),
so the delay set is the delay used, and is put back afterwards. The
responses are throughput, retransmits and the receiver's CPU
(`end.cpu_utilization_percent.host_total`), which is what a longer
coalescing delay saves. **Use a NIC that does not carry your ssh
session**: resizing the ring resets the link on most drivers, and each
set waits (up to 20 s) for the link to come back before the point
measures. The ring's levels must be within the pre-set maximums `ethtool
-g IFACE` lists; edit them for a NIC whose maximum is lower.

#### `cpu`: the frequency policy

```bash
qd doe init cpu
qd doe run cpu-screen.json -s hosts.txt --sudo
qd doe analyze cpu-screen
```

`governor` (performance or powersave, set on every CPU), `boost`
(turbo off or on: `cpufreq/boost`, or `intel_pstate/no_turbo` the other
way round) and `threads` (1 or 8), measured by `sysbench cpu
--time=10 --cpu-max-prime=20000`: `events per second` and the `95th
percentile` latency. A host without cpufreq (most virtual machines) or
without a turbo switch runs none of its points, and the run says why.
The energy-performance preference is left out: under intel_pstate or
amd-pstate in active mode the performance governor fixes it.

#### `memory`: transparent huge pages

```bash
qd doe init memory
qd doe run memory-screen.json -s hosts.txt --sudo
qd doe analyze memory-screen
```

A Plackett-Burman screen of `thp` (`transparent_hugepage/enabled`,
always or never), `defrag` (madvise or always), sysbench's `access` (seq
or rnd) and `block` (4M or 1G), measured by `sysbench memory` writing
16 GiB in total: the response is `total time`, the time to write it, so
less is better. (sysbench prints its rate inside a line provost cannot
take a number from, so the screen fixes the amount and times it.)
Huge pages matter most where memory is touched at random over more than
the TLB covers, which is why access and block are factors beside them.

#### `fio-latency`: a drive's tail

```bash
qd doe init fio-latency --set filename=/mnt/nvme1/qd-fio.dat
qd doe run fio-latency-screen.json -s host.txt     # about 19 minutes
qd doe analyze fio-latency-screen -c read_lat_p999,write_lat_p999
```

fio's screen above asks what moves IOPS; this one asks what moves the
99th and 99.9th percentile completion latency, at the low queue depths a
latency-bound service runs at: `bs` 4k or 16k, `iodepth` 1 or 8,
`numjobs` 1 or 4, `rwmixread` 50 or 90 (writes stall reads behind them)
and `ioengine` libaio or io_uring, always random and around the page
cache (`--direct=1`). The responses are fio's
`jobs.0.read.clat_ns.percentile.99.000000` and `.99.900000`, the same
for writes, and the IOPS beside them, so a setting that buys a shorter
tail by doing much less work shows. It writes only the file you name,
as fio's screen does.

#### doe's own templates: `qd doe init --from-doe`

doe carries templates of its own (`doe init --list` lists them all),
each a design with factors, levels and responses chosen for a question,
but measured by a simulation (`sim.sh`) rather than on a host. `qd doe
init --list` shows the systems ones; `--from-doe TEMPLATE` turns one into
a config qd can run, with your command in place of the simulation:

```bash
qd doe init --from-doe tcp_congestion_control    # its factors and responses; writes nothing
qd doe init tcc --from-doe tcp_congestion_control \
    --from 'iperf3 -c db08 -J -t 10 -C {congestion_algo} -w {rmem_max_kb}K' \
    --fix init_cwnd=10 --fix ecn=off \
    --maximize throughput_gbps=end.sum_received.bits_per_second -s hosts.txt
qd doe run tcc.json -s hosts.txt
```

It keeps the template's factors, levels, descriptions, design and
responses, and drops what belongs to the simulation: `test_script`, its
output directories, its runner, and the fixed values it held for its
model (link speed, MTU), which the command does not take. The command
must name every factor it keeps; `--fix NAME=VALUE` holds one out of the
design instead, and `--vary` changes a factor's levels or adds one (a
sysctl too), as for `--from`. A template's responses are named for its
simulation's output, so each needs the column of your command's output
that measures it: `--maximize RESPONSE=COLUMN` (or `--minimize`) gives
it, and `qd doe init` says which still have none. The pilot runs the
command once first, as for `--from`, and shows the columns provost
found; `--no-pilot` leaves it out.

### A screen of fio's parameters: `qd doe init fio`

Which of fio's settings matter for one drive (QD-067, the first step of
a tuning study: a central composite or Box-Behnken follow-up on the few
that matter comes after, with `qd doe next`, below):

```bash
qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat   # writes fio-screen.json
qd doe plan fio-screen.json                  # the 16 points doe lays out: 8, twice
echo db07 > host.txt                         # one host
qd doe run fio-screen.json -s host.txt --dry-run   # each point's fio command; runs and files nothing
qd doe run fio-screen.json -s host.txt       # about 19 minutes: 16 x (60 s + 10 s ramp)
qd doe analyze fio-screen                    # what moves each response
```

`--set NAME=VALUE` holds a fixed factor at a value of your own in the
file `qd doe init` writes: `filename`, the file fio writes on the drive
under test, and `size=4G` for a drive with less room. Without a
`filename`, the config is written with a `<...>` in its place, and `qd doe
run` and `check` refuse to start until it is given. `--set` refuses a
factor the design varies, and a name it does not hold. Leave out `-s
host.txt` to run on the machine qd runs on (`--via local`, no ssh).

A point runs past qd's 60 s default `--timeout`, so the config's
`metadata.qd_timeout` (180) raises it for `qd doe run`, which says so. A
longer `--timeout` given is kept.

`fio-screen.json` is a Plackett-Burman design of seven fio parameters at
two levels each, eight points, each run twice (`settings.block_count`
2, QD-079): 16 points in two blocks. It is a **proposal, for the owner to
approve or change before the first real run**; the reason for each
factor is its `description` in the file:

| Factor | Low / high | Why it is in the screen |
|---|---|---|
| `bs` | 4k / 128k | 4k is the small random I/O IOPS is quoted for, 128k the large I/O streaming work issues; it trades IOPS for bandwidth more than any other setting |
| `iodepth` | 1 / 32 | I/Os each job keeps in flight: 1 is latency-bound, 32 fills a SATA/SAS queue and goes a long way towards an NVMe drive's |
| `numjobs` | 1 / 8 | parallelism on the host side, which iodepth alone does not give an NVMe drive's many queues; 8 stays under a server's core count |
| `rwmixread` | 30 / 70 | the share of reads, kept off 0 and 100 so every point does both and every response is measured at every point (fio reports 0 for a direction that did no I/O, which would read as a measurement) |
| `rw` | `rw` / `randrw` | sequential or random, both mixed so `rwmixread` applies everywhere |
| `ioengine` | `libaio` / `io_uring` | both asynchronous, so iodepth means the same at both (a synchronous engine such as `psync` ignores it); io_uring needs Linux 5.1+ and a fio built with it (`fio --enghelp`) |
| `direct` | 0 / 1 | through the page cache, or around it (`O_DIRECT`): what most applications get, or what the drive does |

Held fixed (`fixed_factors`): the file, `size` 8G, `runtime` 60 s with
`time_based`, `ramp_time` 10 s; `--group_reporting` (one result for all
of a point's jobs) and `--output-format=json`, which provost parses into
columns. The command, `metadata.qd_command` in the file:

```
fio --name=qd-screen --filename={filename} --size={size} --time_based
    --runtime={runtime} --ramp_time={ramp_time} --group_reporting
    --output-format=json --rw={rw} --rwmixread={rwmixread} --bs={bs}k
    --iodepth={iodepth} --numjobs={numjobs} --ioengine={ioengine}
    --direct={direct}
```

The responses are read from those columns (the same with PyPI's provost
2.1.0 as with today's):

| Response | Column | |
|---|---|---|
| `read_iops`, `write_iops` | `jobs.0.read.iops`, `jobs.0.write.iops` | maximise |
| `read_bw`, `write_bw` | `jobs.0.read.bw_bytes`, `jobs.0.write.bw_bytes` (B/s) | maximise |
| `read_lat_mean`, `write_lat_mean` | `jobs.0.read.clat_ns.mean`, `jobs.0.write.clat_ns.mean` (ns) | minimise |
| `read_lat_p99`, `write_lat_p99` | `jobs.0.read.clat_ns.percentile.99.000000`, and write's (ns) | minimise |

The response to optimise is not chosen in advance: the screen ranks the
factors for all eight, and that ranking is what the follow-up's response
is chosen from. `qd doe analyze fio-screen -c read_iops,read_lat_p99`
analyses only some.

```
  what moves each response: doe's main effects as shares, largest first;
  big: inside doe's 80% Pareto line, with the level that is best for it
  read_iops       big: iodepth 67% (max 32), bs 33% (max 4)
                  then: numjobs 0%, rwmixread 0%, rw 0%, ioengine 0%, direct 0%
  write_iops      big: numjobs 71% (max 8), rwmixread 29% (max 30)
                  then: bs 0%, iodepth 0%, rw 0%, ioengine 0%, direct 0%
  read_lat_p99    big: rw 71% (min rw), ioengine 29% (min io_uring)
  ...
```

Read it knowing what a screen is:

- **Eight settings for seven factors leave nothing over**, so the
  screen runs each twice. The second pass is doe's measure of the
  drive's run-to-run noise: its ANOVA gives each factor an F and a
  p-value (one under 0.05 moves the response by more than the noise),
  and its `Block` row tests the passes against each other, so a drive
  that changed between them (a write cache filling, heat) shows. Run
  once (`block_count` 1, 8 points) the ANOVA has no p-values. A point
  that failed (fio exits non-zero; qd files its JSON, zeros and all,
  beside a status that is not ok) is left out of every response, never
  counted as 0, but a lost point biases every effect: run `qd doe run`
  again, and only the failed points are measured again, before
  analysing.
- **A main effect here may be an interaction**: Plackett-Burman's main
  effects are partly aliased with two-factor interactions (doe prints the
  alias structure). `libaio` is only asynchronous with `direct=1`, and
  bandwidth is IOPS times block size: interactions a screen cannot pull
  apart from the main effects. The follow-up design can.
- **`rw`, `ioengine` and `direct` are categorical.** A central composite
  or Box-Behnken follow-up cannot vary them; it holds each at its better
  level.
- **`direct=0` measures the page cache** as much as the drive, once the
  file fits in memory; 8G is a starting size, not a rule. Make it larger
  than the host's memory if buffered I/O should reach the drive.
- **fio writes the file**; it writes nothing else. Setting `filename` to a
  device (`/dev/nvme0n1`) writes the raw device and destroys what is on
  it: the typo guard refuses any fio command with a `/dev/` filename and
  a writing `--rw` unless `--yes` is given, in `qd doe run` as in `qd
  run`.
- A config made by `qd doe init` is yours: edit levels, drop a factor,
  add one (doe sizes the Plackett-Burman design to the factor count; 8
  to 11 factors make 12 settings, 24 points run twice), then `qd doe
  plan` it again.

### The follow-up: `qd doe next` and `qd doe run --like`

Once the screen has ranked the factors, a central composite or
Box-Behnken design on the few that matter finds the shape of the
response between their levels (QD-069, steps 3 and 4 of a tuning study):

```bash
qd doe next fio-screen -c read_iops          # writes fio-screen-read-iops-ccd.json
qd doe plan fio-screen-read-iops-ccd.json    # the 16 points doe lays out
qd doe run fio-screen-read-iops-ccd.json --like fio-screen
qd doe status fio-screen-read-iops-ccd       # its study: fio-screen
```

`qd doe next SCREEN -c RESPONSE` is for one response, chosen from what
`qd doe analyze` showed. It analyses the screen for it (doe's main
effects, as `analyze` ranks them) and writes the follow-up's config:

- **Which factors are varied.** The big ones, inside doe's 80% Pareto
  line, that are numbers, at most four. A surface over one factor has no
  shape to show, so when only one big factor is numeric, the next numeric
  factor that moved the response at all is added, and said.
  `--factors A,B,C` chooses them instead.
- **Categorical factors are never varied** (`rw`, `ioengine`, `direct`
  in the fio screen): a central composite or Box-Behnken varies a number
  between two levels. A big categorical factor, or one named in
  `--factors`, is held at its better level, with a line saying so. When
  nothing numeric moved the response (the fio screen's read p99, moved
  by `rw` and `ioengine` alone), there is nothing to fit a surface over,
  and qd says that and writes nothing.
- **Everything not varied is held** (doe's `fixed_factors`): at the
  level the screen found better for this response (maximised or
  minimised, as the config says), or, where the screen saw it move
  nothing, at its first level, and the table says which. What the screen
  held (the file, size, run time) is held as it was.
- **The design is doe's choice**: `doe suggest --goal response_surface`
  for that many numeric factors and `--budget` runs (30 by default, room
  for a central composite on two factors and a Box-Behnken on three or
  four). What doe suggests, and why, is shown; the point count is the one
  `doe generate` lays out (a central composite on two factors is 16
  points, eight of them centre points; a Box-Behnken on three is 15). If
  doe suggests something else for a small budget, qd says so and writes
  nothing.
- **The levels are the screen's own range**, not re-centred on the
  screen's best corner: the follow-up measures the region the screen
  measured, with middle levels. Moving the region is a judgement, so it
  is yours: edit the levels in the config, and `qd doe plan` it again.
  A doe older than 0.5.4 puts a Box-Behnken's middle level at the mean
  of the two (1 and 32 make 16.5), which a count such as `iodepth` or
  `numjobs` cannot take; qd warns, and upgrading doe, or making the two
  levels sum to an even number (2 and 32), fixes it. (doehelper 0.5.4
  rounds whole-number factors in both designs, DOE-005; its central
  composite always did.)
- The config keeps the screen's command and responses, and names the
  study it belongs to (`metadata.qd_study`, the screen's own name or its
  study) and what it follows (`metadata.qd_follows`). `-o FILE` names
  the file; one that is there already is not written over.

`qd doe run CONFIG --like SCREEN` runs the follow-up on exactly the hosts
the screen's points ran on, with their addresses and attributes, and
says so. It takes no `-s`, `-S`, `--layout` or `--rerun`: `--like` is
the host list. It holds what the screen held: a fixed factor the config
leaves out is taken from the screen, and one the config sets otherwise
(another `filename`, another drive) is refused. With no command after
`--` and none in the config, the screen's is used; another command is
run but warned about. A host the screen ran on that answers at none of
the follow-up's points is named at the end (`b answered at none of the
16 points run here (b unreachable) -- fio-screen ran there; has it
gone?`), and the run exits 1: its points there are not measured, never
skipped in silence. `qd doe status` shows the study a follow-up belongs
to.

### The response surface: `qd doe surface`

Once the follow-up is measured, doe fits a response surface to it and
finds where the best settings are (QD-071, step 6 of a tuning study):

```bash
qd doe surface fio-screen-read-iops-ccd                 # the follow-up's own response
qd doe surface fio-screen-read-iops-ccd -c read_lat_p99 # another one
qd doe surface fio-screen-read-iops-ccd --report        # and keep doe's surface plots
```

For a central composite on `iodepth` (4 to 36) and `numjobs` (1 to 9),
with the test suite's stand-in fio, whose read IOPS peaks at iodepth 24
and 6 jobs, the real doe gives:

```
qd doe surface -- ccd: read_iops (jobs.0.read.iops, maximise), 16 of 16 points measured
  model      doe's quadratic fit, each factor coded -1 to +1 over its levels:
             read_iops = 87697 + 6393 iodepth + 12023 numjobs + 15
             iodepth*numjobs - 12814 iodepth^2 - 23984 numjobs^2
  fit        quadratic: R2 1.0000; adjusted 1.0000; predicted 1.0000; lack of
             fit p=1.0000 (none detected)
  stationary a maximum, inside the design region: read_iops = 90002, give or
             take 56.35 (doe's cross-validated error; it gives no prediction
             interval)
    factor   stationary  coded   best inside  coded
    iodepth     23.9938  +0.250      23.9938  +0.250
    numjobs     6.00292  +0.251      6.00292  +0.251
  best       inside the design region (doe optimize): read_iops = 90002 at
             iodepth=23.9938 numjobs=6.00292
  so         the maximum is inside the design region: confirm it with a run at
             these settings
```

Every statistic is doe's. qd hands it the points' responses as `qd doe
analyze` does (blank, never 0, for a point not measured) and reads back
what doe found:

- **The model** is doe optimize's: the quadratic (or, with too few points
  for one, linear) polynomial it fitted, in doe's coding, each factor -1
  at its low level and +1 at its high one. doe prints the coefficients to
  four decimals.
- **The fit**: R², adjusted and predicted R² (doe's model adequacy), and
  the lack-of-fit test of doe's ANOVA where the design repeats points
  (its centre points). A small p means the model misses structure.
- **The stationary point**, where the surface is flat: what kind it is
  (a maximum, a minimum, a saddle, or a ridge, from the signs of doe's
  eigenvalues), where it is, in each factor's units and coded, whether
  it lies inside the design region (every factor between its two
  levels), and doe's predicted response there. doe gives no prediction
  interval; its cross-validated error (RMSE) is shown as how far off a
  prediction typically is.
- **The best point inside the region**, doe optimize's search of the
  fitted surface within the levels.
- **What it means**, said plainly. The optimum is *inside* when the
  stationary point is the kind wanted (a maximum for a response to
  maximise, a minimum for one to minimise) and lies inside the region:
  confirm it with a run there. It is *on the edge* when the best point
  inside the region sits at a factor's low or high level (`the best
  point inside the design region is on its edge (iodepth at its high
  level)`): the optimum is beyond the region, and another round, moved
  that way, is needed. `qd doe optimize` (below) moves it, round after
  round, until the optimum is inside and confirmed; or edit the levels
  in the config and run it yourself.

A count such as `iodepth` or `numjobs` takes whole numbers; doe rounds a
factor whose config says `"dtype": "int"`, and reports any other to six
figures.

`-c` takes one response, by name or column; with none, a follow-up's own
response (`metadata.qd_follows`), or the config's only one. `--agg`
reduces each point over its hosts as `analyze` does. `--report [DIR]`
keeps doe's report and plots as `qd doe analyze --report` does, its
response-surface plots (`rsm_RESPONSE_A_vs_B.png`, one per pair of
factors) among them, where `qd web` links them. `--json` prints the
figures, and the contours `qd web` draws, as JSON.

**In `qd web`**, a central composite or Box-Behnken design's page has a
"Response surface" card for the column it shows (any other design has a
button to fit one anyway): the same figures and verdict, and a contour
chart for each pair of numeric factors, picked from a list when there
are more than two. The contours are doe's fitted model evaluated by qd's
engine on a 25 by 25 grid over the design region (and its star points),
the other factors held at doe's best point; the engine also places the
contour levels and lines, so the page draws and computes nothing. The
dashed box is the design region, dots are the design's points (hollow
where a point is not measured), + is the stationary point and the
diamond the best point inside the region.

### A study, every run of it: `qd compare --study` and `qd web`

The screen, its follow-up and every later round are one **study** (QD-070,
step 5 of a tuning study). Their designs have different factors and
different points, so `qd compare --group` (one design's points) and
`--campaigns A B` (two designs, key by key) do not line them up; a study
does:

```bash
qd doe status fio-screen                       # the screen's points, then every design of its study
qd compare --study fio-screen                  # every run of every design, a row per run and host
qd compare --study fio-screen -c read_iops --sort -read_iops
qd compare --study fio-screen --where 'iodepth>=16' --format csv
qd compare --study fio-drives-screen --per model --group PM9A3   # one drive model's rows
qd web                                         # Studies: the same table, sortable and filterable, and a chart
```

- **Which designs.** A design is in the study its config names
  (`metadata.qd_study`, which `qd doe next` writes and `qd doe run --like`
  fills in), and a design that names none starts a study of its own name,
  so a screen's study is called what the screen is called. Nothing new is
  filed for it: a store written before studies existed reads as one study
  per design. `qd doe status SCREEN` lists the study's designs under the
  screen's own points once there are two; `qd doe status STUDY` for a
  study named for no design lists its designs alone.
- **The rows.** One per run and host (and drive, where the hosts named
  their drives: then `drive` and `drive_model` follow `host`): the
  design, the point, the host, then each response (`-c COL,COL`, a column or a config's response by
  name; by default every response the configs name a column for), then
  every factor, then the host's status and the run. A response is one
  number from that host's (or drive's) rows that are ok (the median, or
  `--agg`), on
  its family's base scale as `qd doe analyze` reads it. Every run is
  there once, a point measured again (`--redo`) as a second row.
- **The factors.** A factor is a column when any design varied it, or
  the designs held it at different levels. On a design's row it is the
  point's level where the design varied it and the level the design held
  where it did not (the follow-up's `rw=rw`, which the screen varied). A
  factor every design held at one level (the file, the size) is said
  once above the table, not repeated. A factor a design neither varied
  nor held is blank on its rows, and said.
- **Blank is not measured.** A host that failed a point has no response
  on its row, never 0, and its status says why.
- **One group's rows** (QD-085): `--per drive|model|host` and `--group
  NAME` narrow the rows to one drive, drive model or host, as `qd doe
  analyze` groups them. `--group` alone is a drive model where the hosts
  named drives, else a host; `--per` alone needs `--group` when there is
  more than one, and says which there are. By default, and with `--per
  fleet`, every row.
- `--where` and `--sort` work as in `qd show`; `--format csv` gives every
  column for a spreadsheet. `--last`, `--baseline`, `--peers`, `--key`
  and `--table` do not go with `--study`.

In `qd web` a study of two designs or more is listed above the campaigns
and designs. Its page lists the designs (what each varies and holds, how
far it got, what it follows), then every run in one table, sorted by a
click on a column's heading and filtered by the bar above it, a held
factor's level in grey italics; a row opens its run. Above the table, a
chart of a response against a factor (by default the factor the latest
design varied first), each design a colour: a dot per run and host, and
a line through the design's median at each level. Where the designs ran
on more than one host, a picker narrows the table and the chart to one
drive model, drive or host, as `--per --group` does. The server works
out the rows, their order, the filter, the points and the medians
(`/api/study`), with the same code as `qd compare --study`.

### Rounds until an optimum: `qd doe optimize`

The last step of a tuning study (QD-072): qd runs the rounds itself,
straight through, until it finds the best settings, and ends with the
command line that uses them.

```bash
qd doe optimize fio-screen -c read_iops --budget 60        # from the study's follow-up, every round
qd doe optimize fio-screen -c read_iops --budget 90        # out of budget, or interrupted: carry on
qd doe optimize fio-screen -c read_iops --budget 60 --json # the report as JSON
```

It starts from the study's central composite or Box-Behnken follow-up
(the latest one, or the design named instead of the study), measured as
`qd doe run --like` measures it, and runs every round on the hosts and
the target that design ran on, holding what it held. qd decides the
rounds and runs them; doe decides the points:

- **On the edge.** While doe's surface puts the best point inside the
  region on its edge (`qd doe surface` says so), qd walks doe's
  **steepest path** (`doe optimize --steepest`: ascent, or descent for a
  response to minimise) from the design's centre. doe's linear model
  gives ten steps, the factor that moves most moving a quarter of the
  region's width each; qd measures them one at a time and stops at the
  first that is no better than the best before it (the centre, at
  first). Then a new design of the same kind and size (doe generate),
  centred on the best point measured on the path or in the design, and
  the loop starts again from that.
- **Inside.** Once the optimum is inside the region (or the region
  cannot move: see the limits below), `doe next-batch` adds points near
  it (`--batch 4`, `--strategy refine`; for a response to minimise
  doe's `model_guided`, since doe's refine centres on the largest value
  seen), as more points of the same design, and doe fits the surface
  again. Then **confirmation runs** (`--confirm-runs 3`) at doe's best
  point inside the region (`doe optimize`), where qd evaluates doe's
  model for the prediction.
- **It stops** on the owner's rule: the confirmation runs' mean lies
  within doe's prediction, give or take twice doe's cross-validated
  error (doe gives no prediction interval), **and** that round improved
  the best response measured by under 2% (`--min-gain PCT`). Or when
  the budget is spent. Or when it cannot go on: a design whose points
  do not measure enough for a quadratic surface (the host answered
  none), no confirmation run measured, doe proposing nothing new. It
  says which, and why. The exit status is 0 when it found an optimum,
  1 when it stopped short of one, 130 when interrupted.

**The budget** (`--budget N`, which it needs) is every run the optimize
makes, each point of every round one run (`--count` measures a point
more times in the one run). It never passes it: a path stops when the
budget is spent, and a round it could not finish is not begun (a
region of 16 points when 15 runs are left). The runs of an earlier
`qd doe optimize` of the same study and response count, so the same
command with a larger budget carries on where the last stopped. fio's
writes count against a drive's endurance: the budget is the bound on
them, and `qd doe status STUDY` says what was spent where.

**Interrupted, it carries on.** Everything the loop decides it decides
again from the store, so the same command again carries on from where
it stopped: a point measured is never measured again, a round filed is
never filed again. A point Ctrl-C stopped is kept as not measured (and
its run counts against the budget) and is run again.

**Every round is a design of the study**, filed as `qd doe run` files
one: `STUDY-RESPONSE-path1`, `-region1`, `-confirm1`, ... with
`metadata.qd_round` saying what each was and what it follows; a
refinement adds points to the design it refines (`metadata.qd_refines`
says which). So `qd doe status STUDY`, `qd compare --study STUDY` and
qd web's study view show every run of every round, and a region's page
in qd web has its response surface like any central composite. The
design an optimize starts from keeps the response it is optimised for
(`metadata.qd_optimize`): one optimize a design, and another response
starts from its own follow-up (`qd doe next`).

**What a factor can be set to.** A count (both levels whole numbers:
`iodepth`, `numjobs`, `bs` in KiB) is rounded to a whole number and kept
at 1 or more; any other factor whose levels are not negative is kept at
0 or more; a factor's `qd_min` and `qd_max` in the config set its limits
(doe ignores them; fio's screen gives `rwmixread` 1 to 99, so every point
reads and writes). A path step is rounded and kept inside them, and a
step that comes to the same settings as the one before is dropped. A new
region keeps its size and is moved, not cut, to stay inside them, a
count's two levels summing to an even number so the middle is a whole
number. A region that would be one searched already is not laid again:
the optimum is at a limit, or between two regions, and the loop refines
and confirms where it is.

For the central composite of the response surface section above, but
with the stand-in fio's hill moved out to iodepth 60 and 6 jobs, the real
doe and the suite's stand-in fio give (each point's own line left out):

```
qd doe optimize -- ccd: read_iops (jobs.0.read.iops, maximise) from ccd, on a; 0 of a budget of 60 runs spent
qd doe optimize -- the best point inside ccd is on its edge (iodepth at its high level): doe's steepest ascent from its centre, 10 steps, walked until a step is no better (ccd-read-iops-path1)
  step 1: read_iops = 37280 (doe's line said 27824), better: on
  step 2: read_iops = 61200 (doe's line said 60950), better: on
  step 3: read_iops = 77220 (doe's line said 94076), better: on
  step 4: read_iops = 85340 (doe's line said 127202), better: on
  step 5: read_iops = 88460 (doe's line said 160328), better: on
  step 6: read_iops = 85280 (doe's line said 193454), no better than 88460: the path ends here
qd doe optimize -- a central composite around the best point measured, iodepth=60 numjobs=7 (read_iops = 88460, ccd-read-iops-path1 point 5): ccd-read-iops-region1, iodepth 44..76 numjobs 3..11
qd doe optimize -- the maximum is inside ccd-read-iops-region1: doe next-batch (refine) adds 4 points near it, points 17 to 20
qd doe optimize -- confirmation: 3 runs at iodepth=60 numjobs=6, where doe predicts read_iops = 89995 +/- 59.39 (ccd-read-iops-confirm1)

qd doe optimize -- ccd: read_iops, an optimum found
  why        the confirmation runs measured read_iops = 90020 (mean of 3),
             inside doe's prediction 89995 +/- 59.39, and the round improved
             the best measured by 1.7% (under 2%)
  budget     29 of 60 runs made (29 in this run)
  round  design                  kind     measured  runs  best   what
      0  ccd                     start    16/16       16  59680  central composite
      1  ccd-read-iops-path1     path     6/10         6  88460  doe's steepest path from ccd
      2  ccd-read-iops-region1   region   16/16       16  88520  central composite around iodepth=60 num…
      3  ccd-read-iops-region1   refine   4/4          4  86680  doe next-batch (refine)
      4  ccd-read-iops-confirm1  confirm  3/3          3  90040  doe predicts 89995 +/- 59.39

  recommend  the settings confirmed at doe's predicted maximum
    factor   starting  recommended
    iodepth        20           60
    numjobs         5            6
  held       filename=/srv/scratch/qd-fio.dat
  measured   read_iops = 90020, mean of 3 runs (90000 to 90040, sd 20)
  predicted  89995 +/- 59.39 (doe's model; the spread is twice its
             cross-validated error, as doe gives no prediction interval)
  starting   read_iops = 8500 at the centre of ccd: the recommendation is
             959.1% better
  optimum    a local maximum, the best of the region searched (iodepth 4 to
             76, numjobs 1 to 11), and the best the study has measured
             anywhere (45 points); a region not searched may still hold a
             better one
  command    fio --name=qd --filename=/srv/scratch/qd-fio.dat --size=1G
             --time_based --runtime=5 --group_reporting --output-format=json
             --rw=randrw --rwmixread=50 --bs=4k --iodepth=60 --numjobs=6
             --ioengine=libaio --direct=1
```

(The stand-in's start is far down its hill, hence 959%.)

**The report.** Why it stopped; every round in order (the start, each
path, region, refinement and confirmation), how many of its points were
measured, its runs and its best response; then the recommendation:

- **the settings**, beside the starting ones: those confirmed when the
  rule was met, else the best measured, said to be not confirmed, and
  every factor held;
- **measured**: the mean of its runs, their range and standard deviation;
- **predicted**: doe's model there, and twice its cross-validated error;
- **starting**: the start design's centre, as measured, and how much
  better (or worse) the recommendation is;
- **optimum**: local, the best of the region searched (each factor's
  lowest to highest point measured), and whether it is also the best the
  study has measured anywhere, the screen included, or where the study
  measured better (other held factors, say);
- **command**: the design's command with the recommended settings and
  every held factor, ready to run.

`--json` prints all of it as JSON (`stop`, `rounds`, `recommended`,
`starting`, `region`, `overall`). `-c` takes one response, by name or
column (by default the follow-up's own), and `--agg` reduces each point
over its hosts as `analyze` does. `--yes` lets a target that guard
refuses through (a `/dev` path), as `qd doe run` does. It takes no `-s`:
the hosts are the study's.

### Every drive on every host: `drives=` and `{drive}`

The study above runs on one drive of one host. QD-073 runs it on every
drive of every host: each design point is measured on each drive, and the
analysis, the follow-up, the surface and `qd doe optimize` read the
results per drive model (or per drive, per host, or the fleet as one).

```bash
cat > hosts.txt <<'HOSTS'
db07 drives=/srv/nvme0/qd-fio.dat,/srv/nvme1/qd-fio.dat drive_model=PM9A3
db08 drives=/srv/nvme0/qd-fio.dat,/srv/sata0/qd-fio.dat drive_model=PM9A3,ST4000
HOSTS
qd doe init fio-drives                         # the screen, --filename={drive}
qd doe run fio-drives-screen.json -s hosts.txt # every point on every drive, one at a time
qd doe analyze fio-drives-screen               # what moves each response, per drive model
qd doe next fio-drives-screen -c read_iops --group PM9A3   # a follow-up for one model
qd doe run fio-drives-screen-read-iops-pm9a3-ccd.json --like fio-drives-screen   # on its drives
qd doe surface fio-drives-screen-read-iops-pm9a3-ccd       # that model's surface
qd doe optimize fio-drives-screen -c read_iops --budget 120 # that model's optimum
```

**Naming the drives.** A host line names its drives with two
attributes: `drives=`, the file the command writes on each drive (a file
on the drive's filesystem, joined by commas), and `drive_model=`, one
model for all of them or one per drive in the same order. A file is
letters, digits and `@%+=:./-_` only, so it goes into the command as it
is. `{drive}` in the design's command is each drive's file
(`qd doe init fio-drives` writes fio's screen with `--filename={drive}`
and no `filename` of its own). A `/dev` path writes the raw device and
destroys what is on it: the guard refuses that without `--yes`, for
every drive, before any point runs, as it does for one.

qd refuses a command and a host list that disagree: `{drive}` with no
host naming drives, a host with none when the others have some, or
drives named and no `{drive}` to put them in (every drive would run the
same command).

**Each drive is a target**: the host, with `drive=FILE` and
`drive_model=MODEL` in place of the two lists, so both are columns of
every row, beside the host's other attributes and the point's factors.
`qd show`, `qd compare --group DESIGN -c jobs.0.read.iops` and qd web
read them like any column.

**One at a time, or together.** By default a point runs one drive at a
time on each host: a run for the first drive of every host, then one for
the second, the hosts side by side (`point 3/8 (...), drive 2 of 2: 2/2
ok`). That measures the drive itself, which is what tuning a drive's
settings wants. `--drives-together` starts all of a host's drives at
once, one run a point (`point 3/8 (...), 4 drives at once: 4/4 ok`): for
the bottlenecks a host's drives share, the PCIe lanes, the controller,
the CPU's threads. Together, a host is one task: `--jobs`, `--rate` and
`--max-fail` count hosts, never drives, so a host's drives are not split
up. A design keeps the way it was first run (it is in its config,
`metadata.qd_drives`), and a follow-up run `--like` its screen measures
its drives the same way.

**Carrying on.** A drive slot (or, together, a point) where a drive
answered is measured; one where none did runs again, so a drive that
failed throughout one slot is tried again by the same command, and the
rest are kept. `qd doe status` counts drives: `4/4` is every drive of
the point.

**Per drive, per model, per host, or the fleet.** `analyze`, `next`,
`surface` and `optimize` take:

- `--per drive|model|host|fleet`: what a group is. The default is
  `model` where the hosts named drives (a drive with no `drive_model` is
  a group of its own, `host:file`), `fleet` otherwise, which is the
  analysis as it was before drives: one value a point, the `--agg` of
  every row.
- `--group NAME`: one group (`PM9A3`, `db07`, `db07:/srv/nvme0/qd-fio.dat`).
  `analyze` and `surface` with no `--group` go through every group in
  turn; `next` and `optimize` need one when there are several, and say
  which there are. `--report` and `surface --json` are one analysis, so
  they need one too.
- `--block host|drive`: each host's (or drive's) value at a point is an
  observation of its own, in a block of its own, so doe's ANOVA takes
  the differences between them out as a Block row before it judges the
  factors. With `--per fleet --block drive`, that is one setting for the
  fleet with every drive's difference blocked out. It is also how a
  drives screen gets p-values: `qd doe init fio-drives` writes the screen
  run once (8 points), not twice as `fio` does, because a model's drives
  measure each point again, and a second pass on every drive would
  double a fleet's time.

**A follow-up is for one group.** `qd doe next SCREEN -c R --group PM9A3`
writes the follow-up for the PM9A3s (its name carries the group:
`SCREEN-read-iops-pm9a3-ccd`), and records the group in its config
(`metadata.qd_group`). `qd doe run FOLLOWUP --like SCREEN` then runs it
on every host and drive the screen ran on, of that group only: every
PM9A3, on every host that has one. The follow-up's `analyze`, `surface`
and `optimize` read that group by default. `--per fleet` writes one
follow-up for every drive at once.

**Optimize, per group.** `qd doe optimize` runs every round on the
drives of its group alone, names its rounds for it
(`STUDY-read-iops-pm9a3-path1`), and ends with the settings for that
group: the command keeps `{drive}`, and an `on` line lists the drives it
is for. Two models are two optimizes from the same design, each with its
own rounds and its own count of the budget. The budget counts runs, and
one drive at a time a point is a run per drive slot, so optimize says
how many runs a point takes and plans with that (`a point is 2 runs, a
drive at a time`).

**In `qd web`** (QD-085) a design's page reads one group at a time: a
picker chooses what a group is (drive model, drive, host, or nothing:
every row pooled, as `--per fleet`) and which group, and the Pareto, the
main-effects and interaction charts, the response surface and the points
table all follow it, each figure the engine's, the same as `qd doe
analyze --per P --group G` gives. It starts where the terminal does
(per drive model where the hosts named drives, the follow-up's own group
for a follow-up), with the first group. A group that measured nothing
shows as gaps, never zeros. A study's page has the same picker (see "A
study, every run of it" above).
