#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# A designed experiment on a host's own settings (QD-081): qd doe run
# reads and keeps each setting before the first point, sets every point's
# values and reads them back, and puts the kept values back -- at the end,
# on a host whose point failed, on --max-fail's stop and on Ctrl-C -- and
# qd doe restore puts back what a run could not.
#
# The hosts are the fake ssh's directories.  sysctl is a stand-in that
# keeps each setting as a file, sysctl/KEY, in the host's directory: a
# KEY.max file caps what a set takes (the value read back is not the one
# set), KEY.ro refuses the set, and no file at all is a key the host does
# not have.  bench is the measurement: its mbps follow the host's
# net.core.rmem_max, so a point measured at the wrong value shows.  Both
# log every call.  doe is the helper's stand_in_doe; provost the real one.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

KEY=net.core.rmem_max
OWN=212992
BIG=4194304

# the stand-ins, and hosts a and b with the key at its own value.  BENCH_FAIL
# "HOST:STREAMS:VALUE ..." fails bench there, BENCH_CUT makes the host
# unreachable once it has answered there, and BENCH_SLOW HOST:STREAMS:VALUE
# touches HOST/started and sleeps (to be interrupted).
setup_settings() {
    install_fake_ssh
    stand_in_doe
    cat > "$FAKE_BIN/sysctl" <<'EOF'
#!/bin/sh
d="$PWD/sysctl" h="$(basename "$PWD")"
case "$1" in
  -n) echo "$h -n $2" >> "$TEST_TMPDIR/sysctl.log"
      [ -f "$d/$2" ] || { echo "sysctl: cannot stat /proc/sys/$2: No such file or directory" >&2; exit 255; }
      cat "$d/$2";;
  -w) k="${2%%=*}" v="${2#*=}"
      echo "$h -w $2 (was $(cat "$d/$k" 2> /dev/null))" >> "$TEST_TMPDIR/sysctl.log"
      [ -f "$d/$k" ] || { echo "sysctl: cannot stat /proc/sys/$k: No such file or directory" >&2; exit 255; }
      [ -f "$d/$k.ro" ] && { echo "sysctl: permission denied on key \"$k\"" >&2; exit 255; }
      [ -f "$d/$k.max" ] && [ "$v" -gt "$(cat "$d/$k.max")" ] && v="$(cat "$d/$k.max")"
      printf '%s\n' "$v" > "$d/$k"
      echo "$k = $v";;
esac
EOF
    cat > "$FAKE_BIN/bench" <<'EOF'
#!/bin/sh
h="$(basename "$PWD")" r="$(sysctl -n net.core.rmem_max)"
echo "$h $1 $r" >> "$TEST_TMPDIR/bench.log"
case " ${BENCH_FAIL:-} " in *" $h:$1:$r "*) echo "bench: no peer" >&2; exit 3;; esac
case " ${BENCH_CUT:-} " in *" $h:$1:$r "*) touch .unreachable;; esac
[ "$h:$1:$r" = "${BENCH_SLOW:-}" ] && { touch started; sleep 8; }
echo "mbps: $((r / 1000 + $1))"
EOF
    chmod +x "$FAKE_BIN/sysctl" "$FAKE_BIN/bench"
    export PATH="$FAKE_BIN:$PATH"
    : > "$TEST_TMPDIR/sysctl.log"
    : > "$TEST_TMPDIR/bench.log"
    for h in a b; do own_host "$h"; done
    cat > net.json <<EOF
{"metadata": {"name": "net", "qd_command": "bench {streams}"},
 "factors": [{"name": "streams", "levels": ["1", "4"], "type": "continuous"},
             {"name": "$KEY", "levels": ["$OWN", "$BIG"],
              "type": "continuous", "qd_setting": "sysctl:$KEY"}],
 "responses": [{"name": "mbps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
}

# a host with the key at its own value
own_host() {
    fake_host "$1"
    mkdir -p "$FAKE_ROOT/$1/sysctl"
    echo "$OWN" > "$FAKE_ROOT/$1/sysctl/$KEY"
}

# the key's value on a host now
val() { cat "$FAKE_ROOT/$1/sysctl/$KEY"; }

# the sets made on hosts, and the measurements
sets() { grep -c -- ' -w ' "$TEST_TMPDIR/sysctl.log" || true; }
benched() { cat "$TEST_TMPDIR/bench.log"; }

# qd.doe_settings as CSV: host, factor, event, held, found, detail
setting_rows() {
    qd show ds:qd.doe_settings --cols host,factor,event,held,found,detail \
        --format csv
}

interrupt_when() {
    local file="$1"; shift
    set +e
    "$PY" -c 'import os, signal, subprocess, sys, time
p = subprocess.Popen(sys.argv[2:], preexec_fn=lambda: signal.signal(
    signal.SIGINT, signal.SIG_DFL))
end = time.time() + 60
while not os.path.exists(sys.argv[1]) and time.time() < end \
        and p.poll() is None:
    time.sleep(0.05)
time.sleep(0.3)
if p.poll() is None:
    p.send_signal(signal.SIGINT)
sys.exit(p.wait())' "$file" "$@"
    QD_RC=$?
    set -e
}

t_each_point_sets_reads_back_and_puts_back() {
    setup_settings
    qdf_rc doe run net.json -S a,b > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "qd doe net -- kept $KEY on 2 hosts: $KEY=$OWN"
    assert_contains "$(cat out)" "4 of 4 points measured"
    # put back at the end (where the last point left the host's own value,
    # it is read and left alone)
    assert_contains "$(cat out)" " (the run ended)"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
    # read on both hosts before anything was set
    assert_eq "$(head -2 "$TEST_TMPDIR/sysctl.log" | sort)" "a -n $KEY
b -n $KEY"
    # every point measured at the value it set, on both hosts
    assert_eq "$(benched | sort | tr '\n' ' ')" \
        "a 1 $OWN a 1 $BIG a 4 $OWN a 4 $BIG b 1 $OWN b 1 $BIG b 4 $OWN b 4 $BIG "
    # the value read back is a column beside the factors
    csv="$(qd show latest --cols host,streams,$KEY,$KEY.actual,mbps --format csv)"
    assert_contains "$csv" "host,streams,$KEY,$KEY.actual,mbps"
    # on every row: read back what was set, and measured at it
    assert_eq "$(printf '%s\n' "$csv" | awk -F, 'NR > 1 && ($3 != $4 || $5 != int($3 / 1000) + $2)')" ""
    assert_eq "$(printf '%s\n' "$csv" | grep -c '^[ab],')" 2
    # kept before the first point, put back at the end: in the store
    rows="$(setting_rows)"
    assert_contains "$rows" "a,$KEY,kept,$OWN,,"
    assert_contains "$rows" "b,$KEY,kept,$OWN,,"
    assert_contains "$rows" "a,$KEY,restored,$OWN,"
    assert_contains "$rows" ",the run ended"
    assert_contains "$(qd doe status net)" "settings sysctl:$KEY; put back everywhere it ran"
    # qd doe restore has nothing to do, and does nothing
    n="$(sets)"
    qdf_rc doe restore net > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "qd doe net -- the settings are as kept on 2 hosts: nothing to put back"
    assert_eq "$(sets)" "$n"
}

t_a_setting_that_does_not_take_is_not_measured() {
    setup_settings
    echo 1000000 > "$FAKE_ROOT/b/sysctl/$KEY.max"
    qdf_rc doe run net.json -S a,b > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(cat err)" " of net is not measured on b: $KEY=$BIG did not take: it reads 1000000"
    assert_contains "$(cat out)" "failed there): $KEY 1000000 -> $OWN on b"
    # b measured only the points at its own value; a every point
    assert_not_contains "$(benched)" "b 4 1000000"
    assert_not_contains "$(benched)" "b 1 1000000"
    assert_eq "$(benched | grep -c '^a ')" 4
    assert_eq "$(benched | grep -c '^b ')" 2
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
}

t_a_host_whose_settings_cannot_be_read_runs_no_point() {
    setup_settings
    fake_host c                 # no such key
    fake_host_unreachable d
    qdf_rc doe run net.json -S a,c,d > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(cat err)" "qd: c runs no point of net: its settings could not be read (sysctl:$KEY: sysctl: cannot stat /proc/sys/$KEY: No such file or directory)"
    assert_contains "$(cat err)" "qd: d runs no point of net: its settings could not be read (sysctl:$KEY:"
    assert_contains "$(cat out)" "kept $KEY on 1 host: $KEY=$OWN"
    assert_eq "$(benched | grep -vc '^a ')" 0
    assert_eq "$(grep -c '^c -w' "$TEST_TMPDIR/sysctl.log")" 0
    assert_not_contains "$(setting_rows)" "c,$KEY"
    # nobody can read it: nothing runs at all
    qdf_rc doe run net.json -S c,d --name net2 > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "no host could read the design's settings (sysctl:$KEY): nothing was set, and no point ran"
}

# the case the mutation below must make fail: b's point fails, and b is
# put back there and then, before the next point -- said, and filed
failed_point_put_back() {
    export BENCH_FAIL="b:4:$BIG"
    qdf_rc doe run net.json -S a,b > out 2> err
    unset BENCH_FAIL
    assert_status "$QD_RC" 1 &&
        assert_contains "$(cat out)" "failed there): $KEY $BIG -> $OWN on b" &&
        assert_contains "$(setting_rows)" "b,$KEY,restored,$OWN,$BIG,point " &&
        assert_eq "$(val a) $(val b)" "$OWN $OWN"
}

t_a_failed_point_puts_that_host_back_at_once() {
    setup_settings
    failed_point_put_back
    # b went on to the next points
    assert_eq "$(benched | grep -c '^b ')" 4
    assert_contains "$(cat out)" " (the run ended)"
}

t_max_fail_stops_the_design_and_puts_back() {
    setup_settings
    export BENCH_FAIL="a:4:$BIG"
    qdf_rc doe run net.json -S a,b -j 1 --max-fail 0 > out 2> err
    unset BENCH_FAIL
    assert_status "$QD_RC" 1
    assert_contains "$(cat out)" "qd doe net -- put back (the run stopped): $KEY $BIG -> $OWN on a, b"
    assert_contains "$(cat out)" "measured; stopped at point "
    assert_contains "$(cat out)" "(--max-fail 0:"
    # nothing ran after the stop, b not at that point
    assert_eq "$(benched | tail -1)" "a 4 $BIG"
    assert_not_contains "$(benched)" "b 4 $BIG"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
    assert_contains "$(qd doe status net)" "put back everywhere it ran"
}

t_ctrl_c_puts_back_and_carries_on() {
    setup_settings
    export BENCH_SLOW="b:1:$BIG"
    interrupt_when "$FAKE_ROOT/b/started" "$PY" "$QD_DIR/qd" doe run \
        --ssh "$FAKE_BIN/ssh" net.json -S a,b > out 2> err
    unset BENCH_SLOW
    assert_status "$QD_RC" 130
    assert_contains "$(cat err)" "of net, and the settings put back: the same command again carries on from the first point not measured"
    assert_contains "$(cat err)" "interrupted (Ctrl-C) at point "
    assert_contains "$(cat out)" "put back (the run stopped): $KEY $BIG -> $OWN on a, b"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
    assert_contains "$(qd doe status net)" "put back everywhere it ran"
    # the same command carries on: points 3 and 4, then puts back again
    qdf_rc doe run net.json -S a,b > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "4 of 4 points measured"
    [ "$(grep -c '/4 (' out)" -lt 4 ] || fail "every point ran again: $(cat out)"
    assert_contains "$(cat out)" " (the run ended)"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
}

t_restore_puts_back_what_a_run_could_not() {
    setup_settings
    # b goes away after it measures point 1: nothing can put it back
    export BENCH_CUT="b:4:$BIG"
    qdf_rc doe run net.json -S a,b > out 2> err
    unset BENCH_CUT
    assert_status "$QD_RC" 1
    assert_contains "$(cat err)" "error: $KEY was not put back on b (to $OWN):"
    assert_contains "$(cat err)" "qd doe restore net -s b puts it back once b can be reached"
    assert_eq "$(val a) $(val b)" "$OWN $BIG"
    assert_contains "$(setting_rows)" "b,$KEY,failed,$OWN,,"
    assert_contains "$(qd doe status net)" "NOT put back on b: qd doe restore net"
    # another design may not keep b's changed value as b's own
    sed 's/"name": "net"/"name": "other"/' net.json > other.json
    qdf_rc doe run other.json -S a,b > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "b: the design net changed sysctl:$KEY there and has not put it back"
    assert_contains "$(cat err)" "qd doe restore net -s b"
    assert_eq "$(benched | grep -c .)" 6
    # restore: b is put back once it can be reached, a left alone
    rm "$FAKE_ROOT/b/.unreachable"
    qdf_rc doe restore net -S zz > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "zz"
    qdf_rc doe restore net --dry-run > out 2> err
    assert_status "$QD_RC" 0
    assert_eq "$(val b)" "$BIG"
    qdf_rc doe restore net > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "qd doe net -- put back: $KEY $BIG -> $OWN on b"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
    assert_contains "$(setting_rows)" "b,$KEY,restored,$OWN,$BIG,qd doe restore"
    assert_contains "$(qd doe status net)" "put back everywhere it ran"
    # a second restore changes nothing
    n="$(sets)"
    qdf_rc doe restore net > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "nothing to put back"
    assert_eq "$(sets)" "$n"
}

t_read_only_refuses_and_an_allow_list_sees_the_settings() {
    setup_settings
    qdf_rc doe run net.json -S a,b --read-only > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "read-only (--read-only, QD_READ_ONLY): the design net sets host settings (sysctl:$KEY), which changes the hosts"
    assert_eq "$(cat "$TEST_TMPDIR/sysctl.log" "$TEST_TMPDIR/bench.log")" ""
    # an allow-list that has the measurement but not the settings
    printf 'bench *\n' > allow.txt
    qdf_rc doe run net.json -S a,b --allow allow.txt > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "sysctl -n $KEY"
    assert_eq "$(cat "$TEST_TMPDIR/sysctl.log" "$TEST_TMPDIR/bench.log")" ""
    printf 'sysctl -n %s\n' "$KEY" >> allow.txt
    qdf_rc doe run net.json -S a,b --allow allow.txt > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "sysctl -w $KEY=$BIG"
    assert_eq "$(cat "$TEST_TMPDIR/sysctl.log" "$TEST_TMPDIR/bench.log")" ""
    printf 'sysctl -w %s=*\n' "$KEY" >> allow.txt
    qdf_rc doe run net.json -S a,b --allow allow.txt > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "4 of 4 points measured"
    # restore passes the same checks
    qdf_rc doe restore net --read-only > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "read-only"
}

t_a_dry_run_says_what_it_would_set() {
    setup_settings
    qdf_rc doe run net.json -S a,b --dry-run > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "plan: reads $KEY on each host before the first point (sysctl -n $KEY)"
    assert_contains "$(cat out)" "plan: point 1 sets sysctl -w $KEY=$BIG"
    assert_eq "$(cat "$TEST_TMPDIR/sysctl.log" "$TEST_TMPDIR/bench.log")" ""
}

t_a_command_pair_and_a_held_setting() {
    setup_settings
    for h in a b; do echo reno > "$FAKE_ROOT/$h/cc"; done
    cat > cc.json <<EOF
{"metadata": {"name": "cc", "qd_command": "bench 2; echo \"algo: \$(cat cc)\"",
              "qd_settings": {"$KEY": {"qd_setting": "sysctl:$KEY"}}},
 "factors": [{"name": "cc", "levels": ["cubic", "bbr"], "type": "categorical",
              "qd_get": "cat cc", "qd_set": "printf '%s\\\\n' {value} > cc"}],
 "fixed_factors": {"$KEY": "$BIG"},
 "responses": [{"name": "mbps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
    qdf_rc doe run cc.json -S a,b > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "kept cc, $KEY on 2 hosts: cc=reno; $KEY=$OWN"
    assert_contains "$(cat out)" "2 of 2 points measured"
    # the fixed one held at every point, the varied one set
    assert_eq "$(benched | sort | uniq | tr '\n' ' ')" "a 2 $BIG b 2 $BIG "
    csv="$(qd show latest --cols host,cc,cc.actual,algo --format csv)
$(qd show latest~1 --cols host,cc,cc.actual,algo --format csv)"
    assert_contains "$csv" "a,bbr,bbr,bbr"
    assert_contains "$csv" "a,cubic,cubic,cubic"
    assert_contains "$(cat out)" "put back (the run ended): cc "
    assert_contains "$(cat out)" "put back (the run ended): $KEY $BIG -> $OWN on a, b"
    # both put back, and a restore finds nothing to do: the command
    # pair came back from the store as it was written
    assert_eq "$(cat "$FAKE_ROOT/a/cc") $(val a)" "reno $OWN"
    qdf_rc doe restore cc > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "nothing to put back"
}

t_init_from_varies_a_sysctl() {
    setup_settings
    rm net.json
    mkdir -p sysctl && echo "$OWN" > "sysctl/$KEY"     # for the pilot, here
    qd_rc doe init net --from 'bench {streams}' --vary streams=1..4 \
        --vary "sysctl:$KEY=$OWN..$BIG" --maximize mbps > out 2> err
    assert_status "$QD_RC" 0
    assert_file_exists net.json
    assert_contains "$(cat out)" "the pilot leaves the host's settings as they are"
    assert_contains "$(tr '\n' ' ' < out | tr -s ' ')" "(qd doe restore net, if a run stops where it cannot)"
    assert_eq "$(sets)" 0
    assert_eq "$("$PY" -c 'import json, sys; c = json.load(open("net.json")); print([(f["name"], f["levels"], f.get("qd_setting")) for f in c["factors"]])')" \
        "[('streams', ['1', '4'], None), ('$KEY', ['$OWN', '$BIG'], 'sysctl:$KEY')]"
    # the pilot set nothing, and says only the levels it ran at
    assert_eq "$("$PY" -c 'import json; print(json.load(open("net.json"))["metadata"]["qd_pilot"]["levels"])')" "{'streams': '2'}"
    assert_contains "$(cat out)" "at streams=2: bench 2"
    assert_contains "$("$PY" -c 'import json; print(json.load(open("net.json"))["factors"][1]["description"])')" "(--vary sysctl:$KEY=$OWN..$BIG): qd doe run reads it on each host before the first point, sets it at each point, and puts it back at the end. Varied from $OWN to $BIG: both ends"
    qdf_rc doe run net.json -S a,b > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" " (the run ended)"
    assert_eq "$(val a) $(val b)" "$OWN $OWN"
}

t_optimize_refuses_a_design_that_sets_host_settings() {
    setup_settings
    # a central composite, filed and not run (optimize starts from one)
    sed 's/"full_factorial"/"central_composite"/' net.json > ccd.json
    "$PY" - "$QD_DIR" ccd.json <<'PYEOF'
import os, sys
sys.path.insert(0, sys.argv[1])
from quarterdeck import doe, filing, store
cfg = doe.read_config(sys.argv[2])
seed = doe.seed_of(cfg)
st = store.Store(os.environ["QD_STORE"])
doe.file_design(st, filing.Provost(st), "net", doe.command_of(cfg), seed,
                None, cfg, doe.generate(cfg, seed))
PYEOF
    qd_rc doe optimize net -c mbps --budget 8 > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "net sets host settings ($KEY), which optimize does not set yet"
}

t_doe_next_carries_the_settings_on() {
    setup_settings
    # a third factor, a sysctl the bench does not feel: held in the
    # follow-up, where the one it feels is varied
    for h in a b; do echo "$OWN" > "$FAKE_ROOT/$h/sysctl/net.core.wmem_max"; done
    "$PY" - net.json <<'PYEOF'
import json, sys
c = json.load(open(sys.argv[1]))
c["factors"].append({"name": "net.core.wmem_max", "type": "continuous",
                     "levels": ["212992", "4194304"],
                     "qd_setting": "sysctl:net.core.wmem_max"})
json.dump(c, open(sys.argv[1], "w"))
PYEOF
    qdf_rc doe run net.json -S a,b -q > /dev/null 2>&1
    assert_status "$QD_RC" 0
    qd_rc doe next net -c mbps > out 2> err
    assert_status "$QD_RC" 0
    assert_file_exists net-mbps-ccd.json
    assert_eq "$("$PY" -c 'import json; c = json.load(open("net-mbps-ccd.json")); print([(f["name"], f.get("qd_setting")) for f in c["factors"]], c["fixed_factors"], c["metadata"]["qd_settings"])')" \
        "[('$KEY', 'sysctl:$KEY'), ('streams', None)] {'net.core.wmem_max': '$OWN'} {'net.core.wmem_max': {'qd_setting': 'sysctl:net.core.wmem_max'}}"
    # run where the screen ran, it sets both: the held one at every point
    qdf_rc doe run net-mbps-ccd.json --like net --dry-run > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "plan: holds net.core.wmem_max at $OWN at every point: sysctl -w net.core.wmem_max=$OWN"
    assert_contains "$(cat out)" "plan: reads $KEY, net.core.wmem_max on each host before the first point"
}

# The suite can fail: with the put-back after a failed point taken out,
# the case that fails a point sees it go.
t_mutation_without_the_failed_point_put_back_fails() {
    setup_settings
    mkdir -p "$TEST_TMPDIR/mut"
    cp -R "$QD_DIR/quarterdeck" "$QD_DIR/qd" "$TEST_TMPDIR/mut/"
    "$PY" - "$TEST_TMPDIR/mut/quarterdeck/cli.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
cut = '                hset.put_back(failed_here, "point %d failed there" % rid)\n'
if cut not in s:
    sys.exit("the mutation no longer applies to cli.py")
open(p, "w", encoding="utf-8").write(s.replace(cut, "                pass\n"))
EOF
    if (QD_DIR="$TEST_TMPDIR/mut" failed_point_put_back) 2> /dev/null; then
        fail "the mutant still put b back after its failed point: the suite cannot see it go"
    fi
}

# A setting's spec is filed escaped, since provost 2.1.0's TSV reader drops
# double quotes (QD-087).  Every form a store can hold reads back as the
# same setting: escaped (this qd), plain JSON (rows filed before it), and
# provost 2.1.0's quote-stripped one, which is the damage it guards against.
t_a_kept_spec_reads_back_in_every_form() {
    "$PY" - "$QD_DIR" <<'PYEOF' || fail "a spec did not read back as its setting"
import sys
sys.path.insert(0, sys.argv[1])
from quarterdeck import doe


class Host(object):
    name, attrs = "a", {}

    def token(self, plain=False):
        return "a"


for s in (doe.Setting("buf", "sysctl", key="net.core.rmem_max"),
          doe.Setting("q", "command", get='printf "%s\\n" "$(cat q)"',
                      put='echo "{value}" > q')):
    filed = doe.setting_row("d", Host(), s, doe.KEPT, "1")[
        doe.SETTING_COLUMNS.index("spec")]
    assert '"' not in filed, filed
    assert doe.spec_text(filed) == s.spec(), (filed, doe.spec_text(filed))
    assert doe.spec_text(s.spec()) == s.spec()
    got = doe.setting_from_row({"spec": doe.spec_text(filed)})
    assert got.identity() == s.identity(), got.identity()
    stripped = s.spec().replace('"', "")
    assert doe.spec_text(stripped) == stripped
PYEOF
}

run_test "each point sets, reads back and puts back"           t_each_point_sets_reads_back_and_puts_back
run_test "a setting that does not take is not measured"        t_a_setting_that_does_not_take_is_not_measured
run_test "a host whose settings cannot be read runs no point"  t_a_host_whose_settings_cannot_be_read_runs_no_point
run_test "a failed point puts that host back at once"          t_a_failed_point_puts_that_host_back_at_once
run_test "--max-fail stops the design and puts back"           t_max_fail_stops_the_design_and_puts_back
run_test "Ctrl-C puts back, and the run carries on"            t_ctrl_c_puts_back_and_carries_on
run_test "qd doe restore puts back what a run could not"       t_restore_puts_back_what_a_run_could_not
run_test "--read-only refuses; --allow sees the settings"      t_read_only_refuses_and_an_allow_list_sees_the_settings
run_test "--dry-run says what it would set"                    t_a_dry_run_says_what_it_would_set
run_test "a get/set command pair, and a held setting"          t_a_command_pair_and_a_held_setting
run_test "init --from --vary sysctl:KEY=LOW..HIGH"             t_init_from_varies_a_sysctl
run_test "optimize refuses a design that sets host settings"   t_optimize_refuses_a_design_that_sets_host_settings
run_test "doe next carries the settings to its follow-up"     t_doe_next_carries_the_settings_on
run_test "a kept spec reads back, escaped or not"             t_a_kept_spec_reads_back_in_every_form
run_test "mutation: no put-back after a failed point fails"    t_mutation_without_the_failed_point_put_back_fails

finish
