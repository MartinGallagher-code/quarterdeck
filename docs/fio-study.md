<!--
SPDX-License-Identifier: GPL-3.0-or-later
SPDX-FileCopyrightText: 2026 Martin J. Gallagher
-->

# A fio tuning study, start to finish

Which of fio's settings get the most out of a drive, and what are they?
This chapter takes one drive on one host from a first screen of seven
settings to the fio command line to use, in seven steps, each a qd
command run on what the step before it left in the store. Each step has
its own section in [Larger jobs](larger-jobs.md#designed-experiments-qd-doe),
which says everything it does; this is the order to run them in and what
to read in each answer. Part of [the manual](README.md).

```bash
qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat        # 1. the screen's config
qd doe check fio-screen.json -s host.txt                    #    is the host ready for it
qd doe run fio-screen.json -s host.txt                      #    its 8 points, twice
qd doe analyze fio-screen                                   #    what moves each response
qd doe analyze fio-screen -c read_iops --report             # 2. doe's charts; qd web draws its own
qd doe next fio-screen -c read_iops                         # 3. a follow-up on the big factors
qd doe run fio-screen-read-iops-ccd.json --like fio-screen  # 4. on the same host and drive
qd compare --study fio-screen -c read_iops                  # 5. every run of the study
qd doe surface fio-screen-read-iops-ccd                     # 6. where the best settings are
qd doe optimize fio-screen -c read_iops --budget 80         # 7. rounds until the optimum: the command to use
```

Before you start:

- **doe** does the statistics (`pip install doehelper`, Python 3.10+ and
  numpy, on the machine qd runs on); **provost** keeps the runs and reads
  fio's JSON into columns; **fio** is on the host.
- **fio writes the file you name, and only that**: `fixed_factors.filename`
  in the config (`qd doe init fio --set filename=FILE` writes it), a file
  on the drive's filesystem. A raw device
  (`/dev/nvme0n1`) destroys what is on it, and qd refuses a writing fio
  command on a `/dev/` path unless `--yes` is given.
- **It takes a while.** A point is a 60 s run after a 10 s ramp: the
  screen's 8 points, each run twice, are about 19 minutes, the
  follow-up's 16 about 19,
  and the rounds of step 7 as many runs as `--budget` allows (the example
  below made 29, about 35 minutes). Every run writes to the drive; the
  budget is the bound on how much.
- **One drive of one host.** The same study on every drive of every
  host, each drive model its own optimum (or one setting for the fleet),
  is
  [Larger jobs: "Every drive on every host"](larger-jobs.md#every-drive-on-every-host-drives-and-drive):
  the host lines name the drives, and `{drive}` in the command is each
  one's file.

## The first real run

What to run on one drive of one host the first time, in order, how long
each step takes, what to look at after it, and what to send back. These
are the commands the suite runs, in this order, on its stand-in fio
(`tests/test_fio_study.sh`, "the first real run, as the runbook gives
it", and again with every `-s host.txt` left out, "on this machine"), so
each one is known to parse and to run.

**What you need.** On the machine qd runs on: `pip install --upgrade
doehelper provost`. `qd doctor` lists them, and doe should be 0.5.4 or
later: it keeps a Box-Behnken's middle levels whole (DOE-005), and has
the fix for a withheld optimum (DOE-003). On the machine
with the drive you need fio, and a filesystem on the drive under test
with room for the file (`size`, 8 GiB; `--set size=4G` in the second
command for less). `qd doe check` checks the rest.

**Where it runs.** The commands below test a drive of another host,
`db07`, over ssh: put your host's name in `host.txt`, as ssh reaches it.
To test a drive of the machine qd itself runs on, leave out every
`-s host.txt` (and the `echo`): with no host named, qd runs fio on this
machine, without ssh, and the follow-up's `--like` runs where the screen
ran. The file is the one thing to choose: `--set filename=` names a file
on the drive under test, on its filesystem. Every drive of every host at
once is
[Every drive on every host](larger-jobs.md#every-drive-on-every-host-drives-and-drive).

```bash
qd store new fio-study && qd store use fio-study               # the study's own store
qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat           # the file fio writes, on the drive
echo db07 > host.txt                                           # the host, as ssh reaches it
qd doe check fio-screen.json -s host.txt                       # fix what it says until it is ready
qd doe run fio-screen.json -s host.txt --dry-run               # the 16 fio commands; nothing runs
qd doe run fio-screen.json -s host.txt                         # the screen: 8 points, twice
mkdir -p fio-study-results                                     # what to send back collects here
qd doe analyze fio-screen --report fio-study-results/screen | tee fio-study-results/screen.txt
qd doe next fio-screen -c read_iops                            # writes the follow-up's config
qd doe check fio-screen-read-iops-ccd.json --like fio-screen   # its points, on the same drive
qd doe run fio-screen-read-iops-ccd.json --like fio-screen     # the follow-up: 16 points
qd doe surface fio-screen-read-iops-ccd --report fio-study-results/follow-up | tee fio-study-results/follow-up.txt
qd doe optimize fio-screen -c read_iops --budget 60 | tee fio-study-results/optimize.txt
qd compare --study fio-screen --format csv -o fio-study-results/runs.csv
qd store export fio-study-results/fio-study.tgz                # every run, with fio's whole JSON
tar czf fio-study-results.tgz fio-study-results                # the one file to send back
```

How long each step takes, at the screen's settings (a point is a 10 s
ramp, then 60 s measured):

| Step | How long | What to look at |
|---|---|---|
| `qd doe check` | seconds | Every row `ok`, and the last line `ready`. Otherwise `TO FIX` says what to do for each problem; fix it and check again. |
| `--dry-run` | seconds | Each of the 16 commands has your file in it. |
| the screen | 16 × 70 s, about 19 minutes, and before the first point fio lays out the 8 GiB file (seconds on an NVMe drive, a minute or two on a disk) | `16 of 16 points measured`. A point that failed is named, and running the same command again measures only it. |
| `qd doe analyze` | seconds | The `big:` factors of each response, and doe's ANOVA table for each: a factor whose `p-value` is under 0.05 moves the response by more than the drive's own run-to-run noise. Its `Block` row compares the two passes: a small p-value there means the drive changed between them (a write cache filling, or heat), and the screen is worth running again before trusting it. Choose the response that matters for the drive's work, and give it to `qd doe next -c`. |
| `qd doe next` | seconds | The factors it varies, and the file it wrote: a `-ccd.json` (central composite) for 2 factors, a `-bbd.json` (Box-Behnken) for 3 or 4. With a doe older than 0.5.4 a Box-Behnken puts levels between two whole numbers (16.5), which qd warns of here and `qd doe check` refuses: upgrade doe, or set the file's `settings.operation` to `central_composite`. |
| the follow-up | 16 × 70 s, about 19 minutes | `16 of 16 points measured`. |
| `qd doe surface` | seconds | The `so` line: the best point is **inside** the region, or **on its edge** and another round is needed (`qd doe optimize`, next, does that round itself). |
| `qd doe optimize` | up to `--budget` runs: 60 × 70 s is 70 minutes. The suite's study used 29 runs, about 34 minutes. | `an optimum found` and the `command` line: the fio command to use. It exits 1 when it stops short, and says why. |

The whole study is about one to two hours on one drive. Every
run writes to the drive, within the file; `--budget` is the bound on how
much. The screen runs each point twice so that doe can tell an effect
from noise: with each point measured once, its ANOVA has no p-values.

**Another response.** The study follows read IOPS. For a drive whose work
is writes, or whose tail latency matters more than its rate, give
`qd doe next` and `qd doe optimize` another response instead:
`-c write_iops`, or `-c read_lat_p99`, and run the file `qd doe next`
says it wrote. The config says which way each response is better: a
latency is minimised, a rate or a bandwidth maximised.

**What to send back:** `fio-study-results.tgz`, the last command's file.
It holds:

| File | What it is |
|---|---|
| `screen.txt` | the screen's analysis: each response's big factors, and doe's ANOVA with p-values |
| `screen/` | doe's report on the screen: `report.html`, and a main-effects plot for each response |
| `follow-up.txt` | the response surface: where the best settings are, and whether they are inside the region |
| `follow-up/` | doe's report on the follow-up, with the surface's contour plot |
| `optimize.txt` | the rounds, the optimum, and the fio command to use |
| `runs.csv` | every run of the study, a row each: the design, the point, each setting, each response |
| `fio-study.tgz` | the store, from `qd store export`: every run with fio's whole JSON, the designs and the study, so a session can `qd store import` it and run any `qd doe` step on your numbers |

Send anything that surprised you as well, with the command and what it
said.

The output below is from the test suite's run of this study
(`tests/test_fio_study.sh`), with the real doe and a stand-in fio whose
read IOPS is a hill with its top at iodepth 60 and 6 jobs. A real drive's
numbers are noisier; what to read in them is the same.

## 1. The screen: which settings matter

```bash
qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat   # writes fio-screen.json
echo db07 > host.txt
qd doe check fio-screen.json -s host.txt     # fio, the file's room, O_DIRECT, engines, each point
qd doe run fio-screen.json -s host.txt --dry-run   # the 16 fio commands; runs and files nothing
qd doe run fio-screen.json -s host.txt       # 16 points, about 19 minutes
qd doe analyze fio-screen                    # every response; -c read_iops for one
```

`fio-screen.json` is a Plackett-Burman design: seven settings (`bs`,
`iodepth`, `numjobs`, `rwmixread`, `rw`, `ioengine`, `direct`) at two
levels each, in eight runs, and each run twice: the second pass is
doe's measure of the drive's run-to-run noise, so its ANOVA gives each
setting a p-value, and a `Block` row that shows a drive that changed
between the passes. `--dry-run` shows each point's fio command
with your file in it, and files nothing, so the config can still be
changed after it. The levels are a starting proposal; change
them in the file before the first run if your drive calls for others
([the screen](larger-jobs.md#a-screen-of-fios-parameters-qd-doe-init-fio)
gives the reason for each). `qd doe analyze` ranks the settings for each
of eight responses (read and write IOPS, bandwidth, mean and p99
latency):

```
  read_iops  big: iodepth 81% (max 32)
             then: numjobs 19%, ioengine 0%, bs 0%, rwmixread 0%, rw 0%, direct
             0%
```

doe's own analysis follows the ranking. Its ANOVA table for each
response is what the second pass buys (trimmed here):

```
  === ANOVA Table: read_iops ===
  Source                      DF           SS           MS          F    p-value
  Block                        1     400.0000     400.0000      2.667     0.1369
  bs                           1       0.0000       0.0000      0.000     1.0000
  iodepth                      1 2909523600.0000 2909523600.0000 19396824.000     0.0000
  numjobs                      1 159516900.0000 159516900.0000 1063446.000     0.0000
  rwmixread                    1     100.0000     100.0000      0.667     0.4353
  ...
```

A `p-value` under 0.05 is a setting that moves the response by more
than the drive's run-to-run noise: here iodepth and numjobs, and nothing
else. `Block` compares the two passes; a p-value under 0.05 there means
the drive measured differently the second time (a write cache filling,
heat), and the screen is worth running again before the ranking is
trusted. The stand-in fio's noise is a few IOPS, so its F values are
huge; a real drive's will be far smaller. Rows such as `bs*iodepth`
below these repeat a main effect's numbers: a screen cannot tell an
interaction from the main effect it is aliased with (doe prints the
alias structure).

**What you decide here: which response to optimise.** The screen does not
choose it for you. Pick the one that matters for the drive's work (read
IOPS for a database's random reads, say) and look at what moves it. A
setting with a big share is worth a closer look; the rest can be held.

## 2. Seeing the effects

```bash
qd doe analyze fio-screen -c read_iops --report   # doe's plots and HTML report, kept
qd web                                            # the screen's page: its charts
```

On the screen's page in `qd web`: a Pareto chart of the effect sizes, a
main-effects chart for each setting (the mean response at each level),
and an interaction chart for any two (lines that are not parallel are an
interaction). `--report` keeps doe's own report and plots, and the page
links it. A screen's main effects can hide interactions (eight settings
for seven factors leave nothing over to tell them apart, and running each
twice measures the noise, not the interactions): the follow-up is what
separates them ([seeing the effects](larger-jobs.md#designed-experiments-qd-doe)).

## 3. The follow-up: the big settings, between their levels

```bash
qd doe next fio-screen -c read_iops          # writes fio-screen-read-iops-ccd.json
```

qd analyses the screen for the one response and writes a central
composite or Box-Behnken design, doe's choice for that many settings:

```
qd doe -- wrote fio-screen-read-iops-ccd.json: central-composite on 2 factors, 16 points
  factor     level(s)                 effect  why
  iodepth    1 / 32                   81%     varied: the screen's range
  numjobs    1 / 8                    19%     varied: the screen's range
  ioengine   libaio                   0%      held: its better level
  bs         128                      0%      held: its better level
  ...
  direct     0                        0%      held: no effect seen, its first level
  note      numjobs added: the next largest numeric effect, so the surface has
            two dimensions
```

Only numeric settings are varied (a central composite cannot vary `rw`
or `ioengine`); everything else is held at the level the screen found
better, and what the screen held (the file, the size) stays held. A
setting whose effect rounds to 0%, and whose p-value in the screen's
ANOVA is not small, is held at whichever level measured a little
better: either would do, and the stand-in's noise chose these. The
file is yours to edit: another range, a setting added (`--factors`) or
taken out ([the follow-up](larger-jobs.md#the-follow-up-qd-doe-next-and-qd-doe-run---like)).

## 4. The follow-up, on the same host and drive

```bash
qd doe run fio-screen-read-iops-ccd.json --like fio-screen
```

`--like` runs it on exactly the hosts the screen ran on, with the
screen's command and the file it wrote, and refuses another file. A host
that has gone is named, and the run exits 1.

## 5. Every run of the study, side by side

```bash
qd doe status fio-screen                       # the study's designs, how far each got
qd compare --study fio-screen -c read_iops --sort -read_iops
qd web                                         # Studies: the same table, sortable, and a chart
```

The screen and every design that follows it are one study, named for the
screen. `qd compare --study` puts every run of all of them in one table,
each setting a column (a held setting shows the level it was held at):

```
qd compare --study fio-screen -- 2 designs, 32 rows (a run on one host each); ...
  fio-screen-read-iops-ccd: central composite, following fio-screen for
      read_iops, 16 of 16 points measured; varies iodepth numjobs; holds
      bs=128 direct=0 ioengine=libaio rw=rw rwmixread=30

  design                    point  host  read_iops  bs   iodepth  numjobs  ...
  fio-screen                    1  a         53950    4        1        8  ...
```

Step 7's rounds join the same study, so this is also where you watch
them ([a study](larger-jobs.md#a-study-every-run-of-it-qd-compare---study-and-qd-web)).

## 6. The response surface: where the best settings are

```bash
qd doe surface fio-screen-read-iops-ccd
qd doe surface fio-screen-read-iops-ccd --report   # and doe's surface plots, for qd web
```

doe fits a quadratic surface to the follow-up and finds where it is
flat:

```
  stationary a maximum, outside the design region: read_iops = 90150, give or
             take 58.68 (doe's cross-validated error; it gives no prediction
             interval)
    factor   stationary  coded   best inside  coded
    iodepth     60.3548  +2.829           32  +1.000
    numjobs      6.0282  +0.437      6.01517  +0.433
  so         the best point inside the design region is on its edge (iodepth
             at its high level): the maximum lies beyond it, so another round
             is needed, moved that way
```

Read the last line first. **Inside**: the optimum is in the region
measured, and one confirmation run there settles it. **On its edge**: the
best is beyond the levels measured (here, more iodepth than the screen's
32), and another round is needed. A design's page in `qd web` draws the
surface as contours, with the design's points, the stationary point and
the best point inside ([the response surface](larger-jobs.md#the-response-surface-qd-doe-surface)).

## 7. Rounds until the optimum, and the command to use

```bash
qd doe optimize fio-screen -c read_iops --budget 80
```

qd runs the rounds itself, straight through: while the best point is on
the region's edge, doe's steepest-ascent path, one step at a time until
a step is no better; then a new central composite around the best point
measured; once the optimum is inside, more points near it (doe's
next-batch), then three confirmation runs at doe's predicted optimum.

```
qd doe optimize -- the best point inside fio-screen-read-iops-ccd is on its edge (iodepth at its high level): doe's steepest ascent from its centre, ...
  step 1: read_iops = 76740 (doe's line said 75016), better: on
  ...
  step 6: read_iops = 89610 (doe's line said 109915), no better than 89730: the path ends here
qd doe optimize -- a central composite around the best point measured, iodepth=55 numjobs=6 ...: fio-screen-read-iops-region1, iodepth 40..72 numjobs 3..11
qd doe optimize -- the maximum is inside fio-screen-read-iops-region1: doe next-batch (refine) adds 4 points near it, points 17 to 20
qd doe optimize -- confirmation: 3 runs at iodepth=60 numjobs=6, where doe predicts read_iops = 90013 +/- 77.74 (fio-screen-read-iops-confirm1)

qd doe optimize -- fio-screen: read_iops, an optimum found
  why        the confirmation runs measured read_iops = 90007 (mean of 3),
             inside doe's prediction 90013 +/- 77.74, and the round improved
             the best measured by 0.3% (under 2%)
  budget     29 of 80 runs made (29 in this run)
  recommend  the settings confirmed at doe's predicted maximum
    factor   starting  recommended
    iodepth        16           60
    numjobs         4            6
  measured   read_iops = 90007, mean of 3 runs (89960 to 90040, sd 41.63)
  starting   read_iops = 69422 at the centre of fio-screen-read-iops-ccd: the
             recommendation is 29.7% better
  optimum    a local maximum, the best of the region searched (iodepth 1 to
             72, numjobs 1 to 11), and the best the study has measured
             anywhere (61 points); a region not searched may still hold a
             better one
  command    fio --name=qd-screen --filename=/srv/scratch/qd-fio.dat --size=8G
             --time_based --runtime=60 --ramp_time=10 --group_reporting
             --output-format=json --rw=rw --rwmixread=30 --bs=128k
             --iodepth=60 --numjobs=6 --ioengine=libaio --direct=0
```

**The answer is the `command` line**: the screen's command with the
recommended settings and everything the study held. It stops when the
confirmation runs agree with doe's prediction and the last round gained
under 2%, or when the budget is spent; the exit status is 0 only for a
confirmed optimum. Out of budget, the same command with a larger
`--budget` carries on where it stopped, and so does one that was
interrupted ([rounds until an optimum](larger-jobs.md#rounds-until-an-optimum-qd-doe-optimize)).

Read the `optimum` line before using the answer: it is the best of the
region searched, a local optimum. Settings the screen held (`bs`, `rw`,
`direct`) were never varied after it, so the answer is the best for those
held levels. A study for another response (write IOPS, p99 latency)
starts again at step 3 with its own `qd doe next -c`.

**When it stops short.** Confirmation runs that disagree with doe's
prediction, or a round that still gained 2% or more, mean another round
of points near the optimum and another confirmation. When the budget runs
out first, or doe proposes nothing new, qd says why, recommends the best
settings measured (marked not confirmed) and exits 1. doe 0.5.0 and
0.5.1 can also report no best point for a region whose fit is good, when
their optimiser flags the search as not converged (DOE-003, fixed in
doehelper 0.5.2); qd then stops with "doe optimize found no best point
inside ... to confirm". The best point measured is still recommended, and
a `qd run` of its command at those settings is the confirmation.
