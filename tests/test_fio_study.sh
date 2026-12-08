#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# A fio tuning study, start to finish (QD-066): the seven steps of
# docs/fio-study.md run one after another on one drive of one host, each
# from what the step before it left in the store -- the Plackett-Burman
# screen (QD-067), its effects in qd web (QD-068), the follow-up qd doe
# next writes and qd doe run --like measures (QD-069), the study compared
# (QD-070), the response surface (QD-071) and qd doe optimize's rounds to
# the settings to use (QD-072).  Each step has its own suite; this one
# checks that they join up.  fio is the helper's stand_in_fio with
# FIO_PEAK: read IOPS a hill whose top is at iodepth 60 and 6 jobs,
# outside the screen's range (iodepth 1 to 32), flattened (scale=0.2) so
# that it stays above 0 over the whole screen, as a drive's does.  doe is
# the helper's stand_in_doe, and the real one too where it is installed.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# what qd said, its lines joined: wrapping does not split a phrase
flat() { tr '\n' ' ' < "$1" | tr -s ' '; }

# how many times fio has run, in all (stand_in_fio counts them with FIO_PEAK)
calls() { wc -c < "$FAKE_BIN/fio-calls" | tr -d ' '; }

# a key of a config, as JSON
cfg() { "$PY" -c 'import json,sys; c = json.load(open(sys.argv[1])); exec("print(json.dumps(" + sys.argv[2] + ", sort_keys=True))")' "$1" "$2"; }

FU=fio-screen-read-iops-ccd

# steps 1 to 7, in order, on host a; with $1=web, qd web's views of each
# step as well.  With $1=real, the real doe: whether it prints its best
# point inside a region (doe optimize's "Surface optimum") turns on
# scipy's L-BFGS-B saying it converged, which differs from one machine to
# the next for the same fit (doe 0.5.0, on CI's runners and not here), so
# steps 6 and 7 check only what does not turn on it.
the_study() {
    stand_in_fio
    install_fake_ssh
    fake_host a
    echo a > host.txt
    export FIO_PEAK="iodepth=60,numjobs=6,scale=0.2"

    # 1. the screen: eight settings of seven fio factors, each run twice,
    # ranked
    qd doe init fio --set filename=/srv/scratch/qd-fio.dat > /dev/null
    qdf_rc doe run fio-screen.json -s host.txt -q > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    qd doe analyze fio-screen -c read_iops > an.out
    assert_contains "$(flat an.out)" "read_iops big: iodepth"
    assert_contains "$(flat an.out)" "(max 32)"

    # 3. the follow-up on the big numeric factors, the rest held
    qd doe next fio-screen -c read_iops > next.out
    assert_contains "$(flat next.out)" "wrote $FU.json: central-composite on 2 factors, 16 points"
    assert_eq "$(cfg $FU.json '[x["name"] for x in c["factors"]]')" '["iodepth", "numjobs"]'
    assert_eq "$(cfg $FU.json 'c["fixed_factors"]["filename"]')" '"/srv/scratch/qd-fio.dat"'
    # every other setting of the screen is held at one of its two levels.
    # This fio's read IOPS moves with them by its noise alone (bs, rw) or
    # by a few IO/s (direct, ioengine, rwmixread), so which level is the
    # one the noise favoured, and that changes from run to run
    assert_eq "$(cfg $FU.json 'sorted(f["name"] for f in json.load(open("fio-screen.json"))["factors"] if f["name"] not in ("iodepth", "numjobs") and c["fixed_factors"].get(f["name"]) in f["levels"])')" \
        '["bs", "direct", "ioengine", "rw", "rwmixread"]'
    assert_eq "$(cfg $FU.json 'c["metadata"]["qd_study"]')" '"fio-screen"'

    # 4. measured where the screen was, holding what it held
    qdf_rc doe run $FU.json --like fio-screen -q > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(flat out)" "like fio-screen: on its host a"
    assert_contains "$(cat out)" "16 of 16 points measured"

    # 5. the study, every run of both designs
    qd compare --study fio-screen -c read_iops > cmp.out
    assert_contains "$(flat cmp.out)" "2 designs, 32 rows"

    # 6. the surface: a maximum beyond the region, so another round
    qd doe surface $FU > surf.out
    assert_contains "$(flat surf.out)" "a maximum, outside the design region"
    if [ "${1:-}" = real ]; then
        real_optimize
        return 0
    fi
    assert_contains "$(flat surf.out)" "on its edge (iodepth at its high level)"

    # 7. qd runs the rounds itself, to the settings to use
    qdf_rc doe optimize fio-screen -c read_iops --budget 80 -q > opt.out 2> err
    assert_status "$QD_RC" 0
    f="$(flat opt.out)"
    assert_contains "$f" "from $FU, on a; 0 of a budget of 80 runs spent"
    assert_contains "$f" "doe's steepest ascent from its centre"
    assert_contains "$f" "qd doe optimize -- fio-screen: read_iops, an optimum found"
    assert_contains "$f" "the settings confirmed at doe's predicted maximum"
    assert_contains "$f" "iodepth 16 60"
    assert_contains "$f" "numjobs 4 6"
    # the command: the screen's own, with the screen's held settings, the
    # follow-up's held levels and the recommended ones
    cmd="$(sed -n '/^  command/,$p' opt.out | sed '/^$/,$d' | sed 's/^  command//' | tr -s ' \n' '  ')"
    local held
    read -r -a held <<< "$(cfg $FU.json '" ".join("--%s=%s%s" % (k, c["fixed_factors"][k], "k" if k == "bs" else "") for k in ("rw", "bs", "ioengine", "direct", "rwmixread"))' | tr -d '"')"
    assert_eq "${#held[@]}" 5
    for x in --filename=/srv/scratch/qd-fio.dat --size=8G --runtime=60 \
             "${held[@]}" --iodepth=60 --numjobs=6; do
        assert_contains "$cmd" " $x "
    done
    case "$cmd" in *"{"*) fail "a placeholder left in the command: $cmd" ;; esac
    # every round is a design of the study: the screen, the follow-up, the
    # path, the region (and its refinement), the confirmation
    qd doe status fio-screen > st.out
    for d in fio-screen $FU fio-screen-read-iops-path1 fio-screen-read-iops-region1 \
             fio-screen-read-iops-confirm1; do
        assert_contains "$(cat st.out)" "$d "
    done
    qd compare --study fio-screen -c read_iops --format csv > all.csv
    rows="$(($(wc -l < all.csv) - 1))"
    assert_eq "$rows" "$(calls)"
    # done: the same command again runs nothing more
    n="$(calls)"
    qdf_rc doe optimize fio-screen -c read_iops --budget 80 --json > rep.json
    assert_status "$QD_RC" 0
    assert_eq "$(calls)" "$n"
    assert_eq "$(cfg rep.json '[c["stop"]["reason"], c["ran"], c["recommended"]["settings"]["iodepth"], c["recommended"]["settings"]["numjobs"]]')" \
        '["converged", 0, "60", "6"]'

    [ "${1:-}" = web ] || return 0
    # 2, 5 and 6 in qd web: the screen's effects, the study's every run,
    # the region's surface -- each figure the engine's
    "$PY" "$QD_DIR/qd" web -n -q --port 18200 > web.out 2> web.err &
    echo $! > web.pid
    URL=""
    for _ in $(seq 1 50); do
        URL="$(sed -n 's/^qd web: \(http:[^ ]*\).*/\1/p' web.err | tail -1)"
        [ -n "$URL" ] && break
        sleep 0.1
    done
    [ -n "$URL" ] || { cat web.err; fail "the server did not start"; }
    assert_eq "$(api '/api/design?name=fio-screen&c=jobs.0.read.iops' '[d["measured"], d["total"], d["pareto"][0]["term"], len(d["main"])]')" \
        '[16, 16, "iodepth", 7]'
    assert_eq "$(api '/api/groups' '[(s["name"], len(s["designs"])) for s in d["studies"]]')" '[["fio-screen", 5]]'
    assert_eq "$(api '/api/study?study=fio-screen&c=read_iops' 'd["total"]')" "$rows"
    assert_eq "$(api "/api/surface?name=fio-screen-read-iops-region1" '[d["stationary"]["kind"], d["verdict"]["where"]]')" \
        '["maximum", "inside"]'
    kill "$(cat web.pid)" 2> /dev/null || true
}

# a key of the JSON qd web answers at PATH, as JSON
api() {
    "$PY" - "$URL" "$1" "$2" <<'EOF'
import json, sys, urllib.request, urllib.error
base, path, expr = sys.argv[1:4]
try:
    with urllib.request.urlopen(base.rstrip("/") + path) as r:
        d = json.loads(r.read().decode("utf-8"))
except urllib.error.HTTPError as e:
    d = dict(json.loads(e.read().decode("utf-8")), status=e.code)
print(json.dumps(eval(expr, {"d": d}), sort_keys=True))
EOF
}

# step 7 with the real doe: within its budget, every round filed in the
# study, and the settings it recommends (confirmed, or the best measured
# where doe gave no best point to confirm) at the hill's top
real_optimize() {
    qdf_rc doe optimize fio-screen -c read_iops --budget 80 -q > opt.out 2> err
    case "$QD_RC" in 0|1) ;; *) cat opt.out err; fail "qd doe optimize exited $QD_RC" ;; esac
    qdf_rc doe optimize fio-screen -c read_iops --budget 80 --json > rep.json
    "$PY" - rep.json <<'PYEOF'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["spent"] <= r["budget"] == 80, (r["spent"], r["budget"])
assert r["stop"]["reason"] in ("converged", "stalled"), r["stop"]
kinds = [x["kind"] for x in r["rounds"]]
assert kinds[:2] == ["start", "path"], kinds
s = r["recommended"]["settings"]
assert 50 <= float(s["iodepth"]) <= 70 and 5 <= float(s["numjobs"]) <= 7, s
assert "--iodepth=%s " % s["iodepth"] in r["recommended"]["command"] + " ", r["recommended"]
PYEOF
    qd compare --study fio-screen -c read_iops --format csv > all.csv
    assert_eq "$(($(wc -l < all.csv) - 1))" "$(calls)"
}

t_the_whole_study() {
    stand_in_doe
    the_study web
}

t_with_the_real_doe() {
    if ! command -v doe > /dev/null 2>&1; then
        echo "  (doe is not installed here: pip install doehelper)"
        return 0
    fi
    unset QD_DOE
    the_study real
    # the screen run twice (QD-079): this stand-in fio's noise between the
    # passes is what doe tests each effect against, so its ANOVA has an F
    # and a p-value on each row, and a row for the passes (Block)
    assert_eq "$(awk '/=== ANOVA Table: read_iops/ {f = 1} f && $1 == "iodepth" {print NF; exit}' an.out)" 6
    assert_eq "$(awk '/=== ANOVA Table: read_iops/ {f = 1} f && $1 == "Block" {print NF; exit}' an.out)" 6
    # doe's own report, with the screen's plots, kept for qd web
    qd doe analyze fio-screen -c read_iops --report rep > /dev/null
    assert_file_exists rep/report.html
}

# The runbook's commands (docs/fio-study.md, "The first real run"), one a
# line, the comments gone.
runbook_commands() {
    "$PY" - "$QD_DIR/docs/fio-study.md" <<'PYEOF'
import sys
text = open(sys.argv[1], encoding="utf-8").read().split("\n## The first real run\n", 1)[1]
block = text.split("```bash\n", 1)[1].split("```", 1)[0]
for ln in block.splitlines():
    cmd = ln.split("  #", 1)[0].strip()
    if cmd and not cmd.startswith("#"):
        print(cmd)
PYEOF
}

# Run the commands in file $1 as the runbook gives them, each in a shell
# of its own with pipefail (a step piped to tee fails if it does), its
# output in stepN.out and stepN.err, N its line; the host db07 is a, and
# the drive's mount point the test's own directory.  A step that exits
# other than 0 fails the case.
run_runbook() {
    local n=0 cmd rc
    while IFS= read -r cmd; do
        n=$((n + 1))
        cmd="${cmd//db07/a}"
        cmd="${cmd//\/mnt\/nvme1/$TEST_TMPDIR/drive}"
        set +e
        PY="$PY" QD_DIR="$QD_DIR" bash -c \
            "set -o pipefail; qd() { \"\$PY\" \"\$QD_DIR/qd\" \"\$@\"; }; $cmd" \
            > "step$n.out" 2> "step$n.err" < /dev/null
        rc=$?
        set -e
        if [ "$rc" != 0 ]; then
            cat "step$n.out" "step$n.err"
            fail "step $n exited $rc: $cmd"
        fi
    done < "$1"
    echo "$n" > steps
}

runbook_setup() {
    stand_in_doe
    stand_in_fio
    stand_in_host_tools
    mkdir -p "$TEST_TMPDIR/drive"
    export FAKE_DF_AVAIL_KIB=104857600
    export FIO_PEAK="iodepth=60,numjobs=6,scale=0.2"
    unset QD_STORE QD_SERVERS
}

# The first real run, as docs/fio-study.md gives it (QD-079): every
# command of its block, in order, on one host (a, for the doc's db07),
# must exit 0: the check says ready before the screen and before the
# follow-up, the rounds find the optimum, and what to send back holds the
# reports, the analyses, every run as CSV and the store.
t_the_runbook() {
    runbook_setup
    install_fake_ssh
    fake_host a
    export QD_SSH="$FAKE_BIN/ssh" QD_SCP="$FAKE_BIN/scp"
    runbook_commands > runbook.txt
    assert_eq "$(wc -l < runbook.txt | tr -d ' ')" 16
    assert_contains "$(sed -n 2p runbook.txt)" "qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat"
    run_runbook runbook.txt
    assert_eq "$(cat steps)" 16
    # the file the runbook named is the screen's, and the follow-up's
    assert_eq "$(cfg fio-screen.json 'c["fixed_factors"]["filename"]')" "\"$TEST_TMPDIR/drive/qd-fio.dat\""
    assert_eq "$(cfg $FU.json 'c["fixed_factors"]["filename"]')" "\"$TEST_TMPDIR/drive/qd-fio.dat\""
    assert_contains "$(flat step4.out)" "check: ready on 1 host: qd doe run measures the 16 points"
    assert_contains "$(flat step5.out)" "dry run: 16 of 16 points would be measured"
    assert_contains "$(flat step6.out)" "16 of 16 points measured"
    assert_contains "$(flat step9.out)" "wrote $FU.json: central-composite on 2 factors, 16 points"
    assert_contains "$(flat step10.out)" "check: ready on 1 host: qd doe run measures the 16 points"
    assert_contains "$(flat step11.out)" "16 of 16 points measured"
    assert_contains "$(flat step13.out)" "fio-screen: read_iops, an optimum found"
    assert_contains "$(flat step13.out)" "--iodepth=60 --numjobs=6"
    echo "  (the runbook's study: $(calls) fio runs; $(grep -o 'budget *[0-9]* of 60 runs made' step13.out | head -n 1))"
    # what to send back: the analyses as qd printed them, doe's reports,
    # every run as CSV, and the store
    local r=fio-study-results
    assert_contains "$(flat $r/screen.txt)" "read_iops big: iodepth"
    assert_eq "$(cat $r/screen.txt)" "$(cat step8.out)"
    assert_file_exists $r/screen/report.html
    assert_file_exists $r/screen/main_effects_read_iops.png
    assert_contains "$(flat $r/follow-up.txt)" "stationary"
    assert_file_exists $r/follow-up/report.html
    assert_contains "$(flat $r/optimize.txt)" "--iodepth=60 --numjobs=6"
    # runs.csv: a row for each run of the study, the screen's 16, the
    # follow-up's 16 and each round's (the checks' fio runs are not runs)
    local rounds
    rounds=$(grep -o 'budget *[0-9]* of 60 runs made' step13.out | head -n 1 | awk '{print $2}')
    "$PY" - "$r/runs.csv" > csv.out <<'PYEOF'
import csv, sys
rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8")))
print("rows %d" % len(rows))
print("columns %s" % " ".join(k for k in ("design", "point", "host", "read_iops", "iodepth", "numjobs", "bs") if k in rows[0]))
print("screen %d" % sum(1 for r in rows if r["design"] == "fio-screen"))
print("follow-up %d" % sum(1 for r in rows if r["design"] == "fio-screen-read-iops-ccd"))
PYEOF
    assert_contains "$(cat csv.out)" "columns design point host read_iops iodepth numjobs bs"
    assert_contains "$(cat csv.out)" "screen 16"
    assert_contains "$(cat csv.out)" "follow-up 16"
    assert_eq "$(sed -n 1p csv.out)" "rows $((32 + rounds))"
    tar -tzf $r/fio-study.tgz > list.txt
    [ -s list.txt ] || fail "fio-study.tgz is empty"
    tar -tzf fio-study-results.tgz | sort > sent.txt
    local f
    for f in screen.txt follow-up.txt optimize.txt runs.csv fio-study.tgz \
             screen/report.html follow-up/report.html; do
        assert_contains "$(cat sent.txt)" "$r/$f"
    done
    # the checks wrote nothing they kept
    assert_eq "$(ls -A "$TEST_TMPDIR/drive")" ""
}

# The same runbook on the machine qd runs on (QD-079): every -s host.txt
# left out, and the echo that writes it, as the doc says.  With no host
# named qd runs fio here, without ssh, and the follow-up's --like runs
# where the screen did.  Up to the follow-up: the rounds are the case
# above's.
t_the_runbook_here() {
    runbook_setup
    # no ssh at all: a run that reached for it would fail
    export QD_SSH="$TEST_TMPDIR/no-ssh" QD_SCP="$TEST_TMPDIR/no-scp"
    runbook_commands | grep -v '^echo ' | sed 's/ -s host\.txt//' \
        | sed -n '1,10p' > here.txt
    assert_eq "$(grep -c 'host\.txt' here.txt)" 0
    run_runbook here.txt
    assert_eq "$(cat steps)" 10
    assert_contains "$(flat step3.out)" "check: ready on 1 host: qd doe run measures the 16 points"
    assert_contains "$(flat step3.err)" "(--via local)"
    assert_contains "$(flat step5.out)" "16 of 16 points measured"
    assert_contains "$(flat step7.out)" "read_iops big: iodepth"
    assert_file_exists fio-study-results/screen/report.html
    assert_contains "$(flat step8.out)" "wrote $FU.json: central-composite on 2 factors, 16 points"
    assert_contains "$(flat step9.out)" "check: ready on 1 host: qd doe run measures the 16 points"
    assert_contains "$(flat step10.out)" "16 of 16 points measured"
    assert_eq "$(ls -A "$TEST_TMPDIR/drive")" ""
}

run_test "the whole study, from the screen to the settings to use"  t_the_whole_study
run_test "the first real run, as the runbook gives it"              t_the_runbook
run_test "the first real run on this machine, with no host named"   t_the_runbook_here
run_test "with the real doe, where installed"                        t_with_the_real_doe
finish
