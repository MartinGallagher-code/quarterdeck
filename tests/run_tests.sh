#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# run_tests.sh -- run every test_*.sh in this directory, several at once.
#
# Usage: run_tests.sh [-j N] [--shard K/N] [NAME...]   e.g. run_tests.sh run diff
#        run_tests.sh --list [--shard K/N] [NAME...]
#        QD_TEST_ONLY=TEXT run_tests.sh store   only cases whose name has TEXT
#
#   -j N         run N suites at a time (QD_TEST_JOBS=N does the same); the
#                default is this machine's core count.  Each suite's output
#                is kept until that suite ends and then printed whole, in
#                name order, so two suites never interleave; every five
#                quiet minutes (QD_TEST_QUIET=SECONDS) it names the suites
#                still running, and, stopped, prints their output so far.
#                -j 1 is the serial run, each suite's output as it comes,
#                and so is naming one suite.
#   --shard K/N  run share K of N of the suites, as CI does on N runners.
#                The suites are dealt by their seconds in TIMES below, the
#                longest first, each to the share with the fewest seconds so
#                far: every machine deals the same suites to the same share,
#                each suite to exactly one (tests/check_shards.sh checks).
#   --list       print the suites that would run, one a line; run none.
#
# Exit status: 0 when every suite passed, 1 when one failed, 2 on bad usage
# or with no provost.
#
# No network and no second machine: ssh and scp are replaced by a shim that
# runs the "remote" command locally in a sandbox per fake host, and the
# toolchain (mx, iperf-orchestrator, agree) by small stand-ins that write
# what the real ones write.  The web suite talks to its own server on
# loopback.  Every case has a temp dir, a store and a web port range of its
# suite's own, which is why suites can run side by side.

set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 2

usage() { sed -n '/^# run_tests.sh --/,/^# or with no provost/p' run_tests.sh | sed 's/^# \{0,1\}//'; }

# Each suite's seconds, measured: they set the order the suites start in,
# the longest first, so the longest is not left to begin last, and how
# --shard deals them out.  A suite not listed counts as UNLISTED seconds
# until it is (tests/test_runner.sh fails until it is).  The output is in
# name order whatever this says.  Measured in CI on 2026-12-08 (QD-079),
# as QD-024 first measured them: each suite's seconds in each kind of job
# that runs the suite, its parts added up, then the mean of the kinds.
# Since QD-076 there are four: Python 3.9, 3.13 and 3.6, from
# quarterdeck#81's run, and provost 2.1.0 (on main only until QD-094), from
# main's run at 0.52.1, with the three suites QD-079 lengthened (fio_study
# 1.77, doe_fio 1.46, doe_next 1.09 times, as they grew in the other
# three) scaled to match.  The figures before (quarterdeck#77's run, then
# QD-073's and QD-079's additions) dealt provost 2.1.0's third share 23.8
# minutes of its 25 on main, and with QD-079's longer suites would have
# dealt it 25.4; these deal its longest 22.6, and 3.13's longest 9.4 of
# 15 (each share's seconds over 3.9, the four cores' measured speed-up),
# at the speed of the runs measured.  A runner's speed varies: on
# quarterdeck#81's next run every 3.13 suite took about a third longer,
# and its longest share 12.1 minutes, where the old figures' longest
# would have taken about 15.
# doe_from (QD-080) is quarterdeck#82's run, 85 to 89 s in 3.9, 3.13
# and 3.6, scaled by doe_check's figure over its seconds in that run
# for provost 2.1.0.
# doe_settings (QD-081) is doe_from's figure scaled by the two suites'
# seconds in one local check.sh run (159 and 176 s against 80 and 107).
# A run's last line, `seconds:`, gives every suite's, to measure them
# again from.
TIMES="demo:420 doe:245 doe_fio:260 doe_next:441 doe_surface:276 peers:144 web:185 via:210 run:218 xstore:27 local:113 compare:93 ask:70 probe:181 operator:78 report:34 campaign:57 rm:23 do:57 remote:39 preamble:78 view:26 changes:110 pacing:110 store:34 stop:34 policy:32 read:20 join:24 ssh:44 export:20 runner:28 split:14 diff:14 check:93 analyze:4 cleanup:2 concepts:2 help:11 coverage:32 odd:64 again:78 survey:444 setup:18 saved:50 study:104 doe_optimize:789 fio_study:543 doe_drives:963 doe_check:61 doe_from:100 doe_settings:180 doe_starters:205 doe_new:160 doe_do:90 completion:18"
UNLISTED=30

# With --shard K/N, a suite listed here is split into that many parts (or
# N, if fewer), each a share of its cases (QD_TEST_PART=I/P: the Ith case,
# then every Pth), each part dealt to a different share: no suite outlasts
# the rest of its share's.  A suite whose cases start a server can be split
# too, since its parts never run on one machine.  Without --shard, every
# suite runs whole.
PARTS="demo:2 doe:3 peers:3 web:3 via:3 run:2 xstore:2 compare:2 probe:2 survey:2 doe_next:2 doe_surface:2 study:2 doe_optimize:3 fio_study:2 doe_drives:3"

# This machine's cores: Linux, then POSIX, then macOS and the BSDs.
cores() {
    local n
    n=$(nproc 2> /dev/null) || n=$(getconf _NPROCESSORS_ONLN 2> /dev/null) ||
        n=$(sysctl -n hw.ncpu 2> /dev/null) || n=1
    case "$n" in "" | *[!0-9]* | 0) n=1 ;; esac
    echo "$n"
}

njobs="${QD_TEST_JOBS:-}"
shard=""
sharded=0
list=0
while [ $# -gt 0 ]; do
    case "$1" in
        -h | --help) usage; exit 0 ;;
        -j) [ $# -ge 2 ] || { echo "-j wants a number of suites" >&2; exit 2; }
            njobs="$2"; shift 2 ;;
        -j*) njobs="${1#-j}"; shift ;;
        --shard) [ $# -ge 2 ] || { echo "--shard wants K/N, as in 2/3" >&2; exit 2; }
            shard="$2"; sharded=1; shift 2 ;;
        --shard=*) shard="${1#--shard=}"; sharded=1; shift ;;
        --list) list=1; shift ;;
        --) shift; break ;;
        -*) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
        *) break ;;
    esac
done
[ -n "$njobs" ] || njobs=$(cores)
case "$njobs" in
    *[!0-9]* | 0*)
        echo "-j wants a whole number of suites, 1 or more: $njobs" >&2
        exit 2 ;;
esac
# K/N: whole numbers, 1 <= K <= N, at most four digits each
if [ "$sharded" = 1 ]; then
    k="${shard%%/*}"
    nshards="${shard#*/}"
    case "$k/$nshards" in
        "$shard") ;;
        *) k="" ;;
    esac
    case "$k" in "" | *[!0-9]* | 0* | ?????*) k="" ;; esac
    case "$nshards" in "" | *[!0-9]* | 0* | ?????*) k="" ;; esac
    if [ -z "$k" ] || [ "$k" -gt "$nshards" ]; then
        echo "--shard wants K/N, whole numbers with 1 <= K <= N: $shard" >&2
        exit 2
    fi
fi

if [ $# -gt 0 ]; then
    suites=()
    for name in "$@"; do
        f="test_${name#test_}"
        f="${f%.sh}.sh"
        [ -f "$f" ] || { echo "no such suite: $f" >&2; exit 2; }
        suites+=("$f")
    done
else
    suites=(test_*.sh)
fi

# lookup TABLE NAME DEFAULT: NAME's number in a "name:number ..." table
lookup() {
    local t
    for t in $1; do
        [ "${t%%:*}" = "$2" ] && { echo "${t#*:}"; return; }
    done
    echo "$3"
}

# What runs: a unit is a whole suite, or with --shard a part of one.
#   files[i]  the suite's file        part[i]  I/P, or empty for the whole
#   label[i]  what the log calls it   wt[i]    its seconds, from TIMES
files=()
part=()
label=()
wt=()
for f in "${suites[@]}"; do
    name="${f#test_}"
    name="${name%.sh}"
    sec=$(lookup "$TIMES" "$name" "$UNLISTED")
    p=1
    if [ "$sharded" = 1 ]; then
        p=$(lookup "$PARTS" "$name" 1)
        [ "$p" -le "$nshards" ] || p=$nshards
    fi
    if [ "$p" -le 1 ]; then
        files+=("$f"); part+=(""); label+=("$name"); wt+=("$sec")
        continue
    fi
    j=1
    while [ "$j" -le "$p" ]; do
        files+=("$f"); part+=("$j/$p"); label+=("$name:$j/$p")
        wt+=($(((sec + p - 1) / p)))
        j=$((j + 1))
    done
done

# The indices of the units, the longest first, then by label: the same
# order on every machine, whatever order the shell globbed them in.
by_time() {
    local i
    for i in "${!files[@]}"; do
        echo "${wt[$i]} ${label[$i]} $i"
    done | LC_ALL=C sort -k1,1nr -k2,2 | awk '{ print $3 }'
}

# --shard K/N: deal every unit, the longest first, to the share with the
# fewest seconds so far (the first such share on a tie) that holds no
# other part of its suite, and keep share K.
if [ "$sharded" = 1 ]; then
    load=()
    held=()
    keep=()
    g=0
    while [ "$g" -lt "$nshards" ]; do load[g]=0; held[g]=" "; g=$((g + 1)); done
    for i in $(by_time); do
        best=-1
        g=0
        while [ "$g" -lt "$nshards" ]; do
            case "${held[g]}" in
                *" ${files[$i]} "*) ;;
                *) if [ "$best" -lt 0 ] || [ "${load[g]}" -lt "${load[best]}" ]; then
                       best=$g
                   fi ;;
            esac
            g=$((g + 1))
        done
        # a suite named twice, in more copies than there are shares: the
        # lightest share, whatever it holds
        if [ "$best" -lt 0 ]; then
            best=0
            g=1
            while [ "$g" -lt "$nshards" ]; do
                [ "${load[g]}" -lt "${load[best]}" ] && best=$g
                g=$((g + 1))
            done
        fi
        load[best]=$((load[best] + wt[i]))
        held[best]="${held[best]}${files[$i]} "
        [ "$best" -eq $((k - 1)) ] && keep[i]=1
    done
    # keep share K's units, in name order; an empty array is unset to bash
    # 3.2's set -u, so none is ever expanded
    kf=(); kp=(); kl=(); kw=()
    for i in "${!files[@]}"; do
        [ -n "${keep[i]:-}" ] || continue
        kf+=("${files[$i]}"); kp+=("${part[$i]}"); kl+=("${label[$i]}"); kw+=("${wt[$i]}")
    done
    files=(); part=(); label=(); wt=()
    if [ ${#kf[@]} -gt 0 ]; then
        files=("${kf[@]}"); part=("${kp[@]}"); label=("${kl[@]}"); wt=("${kw[@]}")
    fi
fi
n=${#files[@]}

if [ "$list" = 1 ]; then
    [ "$n" -eq 0 ] && exit 0
    for i in "${!files[@]}"; do echo "${label[$i]}"; done
    exit 0
fi

QD_DIR="$(cd .. && pwd)"
export QD_DIR
export PY="${PY:-python3}"

# qd files everything through provost: the suites need a real one
QD_PROVOST="${QD_PROVOST:-$(command -v provost 2>/dev/null || true)}"
export QD_PROVOST
if [ -z "$QD_PROVOST" ]; then
    echo "no provost: pip install provost, or point QD_PROVOST at one" >&2
    exit 2
fi
# shellcheck disable=SC2086  # QD_PROVOST may be a command line
if [ "${QD_PROVOST_BATCH:-1}" != 0 ] && $QD_PROVOST batch --help > /dev/null 2>&1; then
    echo "provost: $QD_PROVOST (batch: a run is one commit)"
else
    echo "provost: $QD_PROVOST (one capture at a time)"
fi

if [ "$sharded" = 1 ]; then
    if [ "$n" -eq 0 ]; then
        echo "shard $k/$nshards: no suites (more shares than suites)"
        echo "nothing to run"
        exit 0
    fi
    names=""
    for i in "${!files[@]}"; do names="$names ${label[$i]}"; done
    echo "shard $k/$nshards:$names"
fi
[ "$njobs" -le "$n" ] || njobs=$n

# -- one at a time: each suite's output as it comes --------------------------

if [ "$njobs" -le 1 ]; then
    echo
    total_failed=0
    for i in "${!files[@]}"; do
        echo "${label[$i]}"
        QD_TEST_PART="${part[$i]}" bash "${files[$i]}" ||
            total_failed=$((total_failed + 1))
        echo
    done
    if [ "$total_failed" -gt 0 ]; then
        echo "$total_failed suite(s) failed"
        exit 1
    fi
    echo "all suites passed"
    exit 0
fi

# -- several at a time -------------------------------------------------------
#
# Bash 3.2 (macOS) has no `wait -n`, so this is a loop over slots: a suite
# runs in a subshell that writes its exit status and seconds to N.rc when it
# ends, and the loop starts another whenever one of those turns up.

echo "suites: $n, $njobs at a time"
echo

tmp="${TMPDIR:-/tmp}"
out=$(mktemp -d "${tmp%/}/qd-suites.XXXXXX") || exit 2
trap 'rm -rf "$out"' EXIT

# Index i is a suite's place in files, which is the order its output is
# printed in.  state: 0 waiting, 1 running, 2 ended.
# order: the indices, the longest suite first.
order=()
pid=()
state=()
secs=()
began=()
for i in $(by_time); do order+=("$i"); done
for i in "${!files[@]}"; do state[i]=0; done

start_suite() {
    local i=$1
    began[i]=$SECONDS
    (
        QD_TEST_PART="${part[$i]}" bash "${files[$i]}" < /dev/null > "$out/$i.out" 2>&1
        echo "$? $((SECONDS - began[i]))" > "$out/$i.rc.part"
        mv "$out/$i.rc.part" "$out/$i.rc"
    ) &
    pid[i]=$!
    state[i]=1
}

# The suites still running, each with its seconds so far: said every
# QUIET seconds nothing is printed, and when the run is stopped, because a
# suite's output is printed only once it ends, in name order, and a job
# killed at its time limit would otherwise never say which suite it was
# waiting on (QD-094).
quiet="${QD_TEST_QUIET:-300}"
said=0
running_now() {
    local i
    for i in "${!files[@]}"; do
        [ "${state[$i]}" = 1 ] || continue
        echo "  ${label[$i]} ($((SECONDS - began[i])) s)"
    done
}

# A suite's subshell, the suite, its case and whatever that case started
# (a web server among them): every process under PID, found with ps.
tree() {
    local p kids
    echo "$1"
    kids=$(ps -A -o pid= -o ppid= 2> /dev/null | awk -v p="$1" '$2 == p { print $1 }')
    for p in $kids; do tree "$p"; done
}

# Interrupted: stop every suite still running, whole, so nothing is left
# behind -- each case's own trap still removes its temp dir.
stop() {
    trap '' INT TERM
    local i
    echo
    echo "stopped after $SECONDS s; still running:"
    running_now
    for i in "${!files[@]}"; do
        [ "${state[$i]}" = 1 ] || continue
        echo
        echo "${label[$i]} (so far)"
        tail -n 40 "$out/$i.out"
    done
    for i in "${!files[@]}"; do
        [ "${state[$i]}" = 1 ] || continue
        # shellcheck disable=SC2046  # one pid per word
        kill -TERM $(tree "${pid[$i]}") 2> /dev/null
    done
    wait
    echo "interrupted" >&2
    exit "$1"
}
trap 'stop 130' INT
trap 'stop 143' TERM

next=0
running=0
printed=0
total_failed=0
SECONDS=0
while [ "$printed" -lt "$n" ]; do
    while [ "$running" -lt "$njobs" ] && [ "$next" -lt "$n" ]; do
        start_suite "${order[$next]}"
        next=$((next + 1))
        running=$((running + 1))
    done
    moved=0
    for i in "${!files[@]}"; do
        [ "${state[$i]}" = 1 ] || continue
        if [ ! -f "$out/$i.rc" ]; then
            # still running -- unless it went without saying how it ended
            kill -0 "${pid[$i]}" 2> /dev/null && continue
            if [ ! -f "$out/$i.rc" ]; then
                echo "  the suite ended without saying how" >> "$out/$i.out"
                echo "1 0" > "$out/$i.rc"
            fi
        fi
        read -r r s < "$out/$i.rc"
        wait "${pid[$i]}" 2> /dev/null
        secs[i]=$s
        state[i]=2
        running=$((running - 1))
        [ "$r" = 0 ] || total_failed=$((total_failed + 1))
        moved=1
    done
    # every suite whose turn it is, in name order
    while [ "$printed" -lt "$n" ] && [ "${state[$printed]}" = 2 ]; do
        echo "${label[$printed]}"
        cat "$out/$printed.out"
        echo
        printed=$((printed + 1))
        moved=1
        said=$SECONDS
    done
    if [ "$running" -gt 0 ] && [ $((SECONDS - said)) -ge "$quiet" ]; then
        echo "still running after $SECONDS s:"
        running_now
        echo
        said=$SECONDS
    fi
    [ "$moved" = 1 ] || sleep 0.2
done

took=$(for i in "${!files[@]}"; do
    echo "${secs[$i]} ${label[$i]}"
done | LC_ALL=C sort -k1,1nr -k2,2)
longest=$(echo "$took" | head -n 3 | awk '{ printf "%s%s %d s", (NR > 1 ? ", " : ""), $2, $1 }')
echo "time: $SECONDS s for $n suites, $njobs at a time (longest: $longest)"
# every suite's seconds in TIMES's form, to measure TIMES again from; a
# part says which (doe:2/3:56), and a suite's parts add up to its seconds
echo "seconds: $(echo "$took" | awk '{ printf "%s%s:%d", (NR > 1 ? " " : ""), $2, $1 }')"

if [ "$total_failed" -gt 0 ]; then
    echo "$total_failed suite(s) failed"
    exit 1
fi
echo "all suites passed"
