#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd doe check (QD-079): each host (and each drive) asked, before a
# design's first point, whether it can run it -- fio there, the test
# file's directory, room on its filesystem, O_DIRECT, every ioengine among
# the levels, every point's command through fio --parse-only -- and a
# level fio would silently truncate refused by qd itself.  It files
# nothing, writes only a 4 KiB scratch file beside the test file, and
# removes that.  fio is the helper's stand_in_fio, answering as fio 3.36
# does; dd and df are stand-ins here (FAKE_NO_DIRECT, FAKE_DF_AVAIL_KIB),
# so a case's answer does not turn on the machine's own /tmp, and one case
# uses the machine's own.  doe is the helper's stand_in_doe.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# what qd said, its lines joined: wrapping does not split a phrase
flat() { tr '\n' ' ' < "$1" | tr -s ' '; }

# host a, ready for fio's screen: fio, the drive's directory, 100 GiB free
ready_host() {
    stand_in_doe
    stand_in_fio
    install_fake_ssh
    stand_in_host_tools
    fake_host a
    echo a > host.txt
    mkdir -p "$TEST_TMPDIR/drive"
    qd doe init fio --set "filename=$TEST_TMPDIR/drive/qd-fio.dat" > /dev/null
    export FAKE_DF_AVAIL_KIB=104857600
}

# a key of fio-screen.json set to a JSON value: setcfg 'c["x"]["y"]' '"v"'
setcfg() {
    "$PY" - "$1" "$2" <<'EOF'
import json, sys
c = json.load(open("fio-screen.json"))
exec(sys.argv[1] + " = json.loads(sys.argv[2])")
json.dump(c, open("fio-screen.json", "w"), indent=2)
EOF
}

# the check's row for CHECK on its host: "ok", "FAIL" or "skip", and the rest
row() { grep -E "^    (ok|FAIL|skip|note) +$1 " "${2:-out}" | head -n 1; }

check() { qdf_rc doe check fio-screen.json -s host.txt "$@" > out 2> err; }

t_a_ready_host() {
    ready_host
    check
    assert_status "$QD_RC" 0
    f="$(flat out)"
    assert_contains "$f" "qd doe fio-screen -- check: 16 points to measure, on 1 host; the design is not run, and nothing is filed"
    assert_contains "$(row program)" "ok    program "
    assert_contains "$(row program)" "fio-3.36"
    assert_contains "$(row directory)" "$TEST_TMPDIR/drive, on /srv/fake (ext4)"
    assert_contains "$(row space)" "100 GiB free; the file needs 8 GiB"
    assert_contains "$f" "ok O_DIRECT 4 KiB written with O_DIRECT, and removed"
    assert_contains "$(row io_uring)" "ok "
    assert_contains "$(row libaio)" "ok "
    # the screen runs each of its 8 settings twice (QD-079): fio parses
    # each command once
    assert_contains "$(row points)" "8 of 8 commands parse (fio --parse-only), the 16 points' distinct ones"
    assert_contains "$f" "time 16 points of 70 s (a 10 s ramp, then 60 s measured): about 19 minutes of fio on each host"
    assert_contains "$f" "qd doe fio-screen -- check: ready on 1 host: qd doe run measures the 16 points"
    assert_not_contains "$f" "FAIL"
    # one ssh, for the one host
    assert_eq "$(ssh_calls)" 1
}

# what it leaves: nothing.  The scratch file was written (dd's 4 KiB, then
# a 4 KiB fio job for each engine) and removed, the test file never made,
# the store never made, and a run afterwards is the design's first
t_writes_nothing_it_keeps() {
    ready_host
    check
    assert_status "$QD_RC" 0
    assert_contains "$(cat "$TEST_TMPDIR/dd.log")" "of=$TEST_TMPDIR/drive/.qd-check."
    assert_contains "$(cat "$TEST_TMPDIR/dd.log")" "bs=4096 count=1 oflag=direct"
    assert_eq "$(ls -A "$TEST_TMPDIR/drive")" ""
    [ ! -e "$QD_STORE" ] || fail "the check made the store $QD_STORE"
    qdf_rc doe run fio-screen.json -s host.txt -q > run.out 2> run.err
    assert_status "$QD_RC" 0
    assert_contains "$(cat run.out)" "16 of 16 points measured"
    # once every point is measured, there is nothing left to check;
    # --redo checks them all again
    check
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "check: nothing left to run (--redo checks every point again)"
    check --redo
    assert_status "$QD_RC" 0
    assert_contains "$(flat out)" "check: ready on 1 host: qd doe run measures the 16 points"
}

t_no_fio() {
    ready_host
    rm "$FAKE_BIN/fio"
    PATH="$(path_without fio)" check
    assert_status "$QD_RC" 1
    assert_contains "$(row program)" "FAIL  program "
    assert_contains "$(row program)" "fio is not installed: not on the PATH"
    assert_contains "$(row points)" "not checked: no fio"
    f="$(flat out)"
    assert_contains "$f" "program (a): install it on the host"
    assert_contains "$f" "check: 1 problem, on 1 host: fix it, then check again"
}

t_no_directory() {
    ready_host
    rmdir "$TEST_TMPDIR/drive"
    check
    assert_status "$QD_RC" 1
    assert_contains "$(row directory)" "FAIL  directory  $TEST_TMPDIR/drive does not exist"
    assert_contains "$(row O_DIRECT)" "not checked: nowhere to write the 4 KiB scratch file"
    assert_contains "$(flat out)" "directory (a): create it on the drive under test"
    # nothing was written, and nothing made
    [ ! -e "$TEST_TMPDIR/drive" ] || fail "the check made the directory"
    [ ! -s "$TEST_TMPDIR/dd.log" ] || fail "dd ran: $(cat "$TEST_TMPDIR/dd.log")"
}

# the size against the free space, less what of the file is there already
t_too_little_space() {
    ready_host
    export FAKE_DF_AVAIL_KIB=1048576
    check
    assert_status "$QD_RC" 1
    assert_contains "$(row space)" "FAIL  space"
    assert_contains "$(flat out)" "1 GiB free; the file needs 8 GiB, 7 GiB more than is free"
    assert_contains "$(flat out)" "space (a): free that much on the drive, or make fixed_factors.size smaller"
    # a file of 7.5 GiB there already: fio reuses it, and 1 GiB is enough
    truncate -s 7680M "$TEST_TMPDIR/drive/qd-fio.dat"
    check
    assert_status "$QD_RC" 0
    assert_contains "$(flat out)" "1 GiB free; the file needs 8 GiB, 7.5 GiB of it there already"
    rm "$TEST_TMPDIR/drive/qd-fio.dat"
    # a size fio does not count in bytes is said, not guessed at
    export FAKE_DF_AVAIL_KIB=1024
    setcfg 'c["fixed_factors"]["size"]' '"50%"'
    check
    assert_status "$QD_RC" 0
    assert_contains "$(row space)" "skip  space      not checked: --size=50% is not a number of bytes"
}

t_no_o_direct() {
    ready_host
    export FAKE_NO_DIRECT=1
    check
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "FAIL O_DIRECT $TEST_TMPDIR/drive refuses O_DIRECT (direct=1 is a level): dd: failed to open"
    assert_contains "$(flat out)" "O_DIRECT (a): put the file on a filesystem that takes O_DIRECT"
    assert_eq "$(ls -A "$TEST_TMPDIR/drive")" ""
    # no direct=1 among the levels: not asked
    "$PY" - <<'PYEOF'
import json
c = json.load(open("fio-screen.json"))
c["factors"] = [f for f in c["factors"] if f["name"] != "direct"]
c["fixed_factors"]["direct"] = "0"
json.dump(c, open("fio-screen.json", "w"), indent=2)
PYEOF
    check
    assert_status "$QD_RC" 0
    assert_eq "$(row O_DIRECT)" ""
}

# an engine fio was not built with fails the engine's job and the parse
# of every point that names it; one the kernel refuses, only the job
t_a_missing_ioengine() {
    ready_host
    FIO_NO_ENGINE=io_uring check
    assert_status "$QD_RC" 1
    assert_contains "$(row io_uring)" "FAIL  io_uring   fio cannot use it here: fio: engine io_uring not loadable"
    assert_contains "$(row libaio)" "ok "
    assert_contains "$(row points)" "FAIL  points"
    assert_contains "$(row points)" "fio: engine io_uring not loadable"
    assert_contains "$(flat out)" "io_uring (a): install a fio built with it"
    assert_contains "$(flat out)" "points (a): fix that level"
    FIO_ENGINE_DENIED=io_uring check
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "FAIL io_uring fio cannot use it here: fio: pid=4242, err=1/file:engines/io_uring.c:1049, func=io_queue_init, error=Operation not permitted"
    assert_contains "$(row points)" "ok    points     8 of 8"
    assert_contains "$(flat out)" "kernel.io_uring_disabled 0"
}

t_a_point_fio_refuses() {
    ready_host
    setcfg 'c["factors"][4]["levels"]' '["rw", "randrww"]'
    check
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "fio: failed parsing rw=randrww"
    # 4 commands refused, each run by a point of each pass: a row for
    # each command, naming both its points
    n="$(grep -c 'FAIL  points' out)"
    assert_eq "$n" 4
    n="$(grep -c 'FAIL  points     points [0-9]*, [0-9]*: ' out)"
    assert_eq "$n" 4
    assert_contains "$(flat out)" "points (a): fix that level (or the command) in the config"
}

# fio's parse takes --numjobs=4.5 (and runs 4 jobs): qd refuses it itself
t_a_fractional_level() {
    ready_host
    "$PY" - <<'EOF'
import json
c = json.load(open("fio-screen.json"))
c["metadata"]["name"] = "bbd"
c["factors"] = [f for f in c["factors"] if f["name"] in ("iodepth", "numjobs", "rwmixread")]
c["fixed_factors"].update({"bs": "4", "rw": "randrw", "ioengine": "libaio", "direct": "1"})
c["settings"] = {"operation": "box_behnken", "block_count": 1}
json.dump(c, open("bbd.json", "w"), indent=2)
EOF
    qdf_rc doe check bbd.json -s host.txt > out 2> err
    assert_status "$QD_RC" 1
    f="$(flat out)"
    # its 3 centre points run one command: fio parses it once
    assert_contains "$(row points)" "ok    points     13 of 13 commands parse (fio --parse-only), the 15 points' distinct ones"
    assert_contains "$f" "the design FAIL levels iodepth 16.5, numjobs 4.5: fio takes a whole number there"
    assert_contains "$f" "use settings.operation central_composite"
    assert_contains "$f" "check: 1 problem, in the design: fix it, then check again"
    # a central composite on the same ranges keeps them whole
    sed -i 's/"box_behnken"/"central_composite"/' bbd.json
    qdf_rc doe check bbd.json -s host.txt > out 2> err
    assert_status "$QD_RC" 0
}

t_a_point_longer_than_the_timeout() {
    ready_host
    setcfg 'c["metadata"]["qd_timeout"]' '30'
    check
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "FAIL timeout a point runs 70s and --timeout is 60s: qd would stop it part way"
}

# a device: refused without --yes, as qd doe run refuses it; with --yes
# the check still writes nothing there
t_a_device() {
    ready_host
    setcfg 'c["fixed_factors"]["filename"]' '"/dev/nvme9n9"'
    check
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "fio writing a raw device"
    assert_eq "$(ssh_calls)" 0
    setcfg 'c["fixed_factors"]["filename"]' '"/dev/null"'
    check --yes
    assert_status "$QD_RC" 0
    assert_contains "$(row file)" "skip  file      /dev/null is a device: the check writes nothing to it"
    [ ! -s "$TEST_TMPDIR/dd.log" ] || fail "dd ran: $(cat "$TEST_TMPDIR/dd.log")"
    assert_not_contains "$(flat out)" "lays out"
}

t_cannot_write_there() {
    ready_host
    [ "$(id -u)" != 0 ] || { echo "  (root writes anywhere: not checked as root)"; return 0; }
    chmod 555 "$TEST_TMPDIR/drive"
    check
    chmod 755 "$TEST_TMPDIR/drive"
    assert_status "$QD_RC" 1
    assert_contains "$(row write)" "FAIL  write"
    assert_contains "$(flat out)" "cannot write in $TEST_TMPDIR/drive as $(id -un)"
}

t_an_unreachable_host() {
    ready_host
    fake_host_unreachable b
    printf 'a\nb\n' > host.txt
    check
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "on 2 hosts"
    assert_contains "$(flat out)" "b FAIL host ssh: connect to host b port 22: Connection timed out"
    assert_contains "$(flat out)" "check: 1 problem, on 1 of 2 hosts"
}

t_a_fio_without_parse_only() {
    ready_host
    FIO_NO_PARSE_ONLY=1 check
    assert_status "$QD_RC" 0
    assert_contains "$(flat out)" "skip points not checked: this fio has no --parse-only (fio: unrecognized option '--parse-only')"
}

# every drive of every host (drives=, QD-073): one check a drive
t_on_drives() {
    ready_host
    mkdir -p "$TEST_TMPDIR/d0" "$TEST_TMPDIR/d1"
    qd doe init fio-drives > /dev/null
    echo "a drives=$TEST_TMPDIR/d0/f.dat,$TEST_TMPDIR/d1/f.dat drive_model=X1" > host.txt
    qdf_rc doe check fio-drives-screen.json -s host.txt > out 2> err
    assert_status "$QD_RC" 0
    f="$(flat out)"
    assert_contains "$f" "8 points to measure, on 2 drives"
    assert_contains "$f" "a:$TEST_TMPDIR/d0/f.dat ok program"
    assert_contains "$f" "a:$TEST_TMPDIR/d1/f.dat ok program"
    assert_contains "$f" "each of a host's 2 drives in turn: about 19 minutes in all"
    rmdir "$TEST_TMPDIR/d1"
    qdf_rc doe check fio-drives-screen.json -s host.txt > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(flat out)" "FAIL directory $TEST_TMPDIR/d1 does not exist"
    assert_contains "$(flat out)" "check: 1 problem, on 1 of 2 drives"
}

# a design of something else: only its program is looked for
t_another_command() {
    ready_host
    cat > net.json <<'EOF'
{"metadata": {"name": "net"},
 "factors": [{"name": "streams", "levels": ["1", "8"], "type": "continuous"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
    qdf_rc doe check net.json -s host.txt -- 'iperf3-not-here -c peer -P {streams}' > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(row program)" "FAIL  program  iperf3-not-here is not installed"
    qdf_rc doe check net.json -s host.txt -- 'echo {streams}' > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(flat out)" "check: ready on 1 host: qd doe run measures the 2 points"
    assert_not_contains "$(flat out)" "directory"
}

# the machine's own dd and df, at a size any disk has room for: what the
# rows say turns on this machine, so only that they were read is checked
t_with_this_machines_dd_and_df() {
    ready_host
    rm "$FAKE_BIN/dd" "$FAKE_BIN/df"
    unset FAKE_DF_AVAIL_KIB
    setcfg 'c["fixed_factors"]["size"]' '"4k"'
    check
    assert_contains "$(row directory)" "ok    directory  $TEST_TMPDIR/drive, on /"
    assert_contains "$(row space)" "ok    space"
    assert_contains "$(row space)" "free; the file needs 4 KiB"
    case "$(row O_DIRECT)" in
        *"ok    O_DIRECT"* | *"FAIL  O_DIRECT"*"refuses O_DIRECT"*) ;;
        *) fail "O_DIRECT was not read: $(row O_DIRECT)" ;;
    esac
    assert_eq "$(ls -A "$TEST_TMPDIR/drive")" ""
}

# --dry-run: the check's own command, run nowhere
t_dry_run() {
    ready_host
    check --dry-run
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "sh -c"
    assert_contains "$(cat out)" "QDCHECK"
    assert_eq "$(ssh_calls)" 0
}

# The suite can fail: with the space check made to pass whatever the free
# space, the case that has too little sees it.
t_mutation_without_the_space_check_fails() {
    ready_host
    mkdir -p "$TEST_TMPDIR/mut"
    cp -R "$QD_DIR/quarterdeck" "$QD_DIR/qd" "$TEST_TMPDIR/mut/"
    "$PY" - "$TEST_TMPDIR/mut/quarterdeck/doecheck.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
cut = "    if avail >= gap:\n"
if cut not in s:
    sys.exit("the mutation no longer applies to doecheck.py")
open(p, "w", encoding="utf-8").write(s.replace(cut, "    if True:\n"))
EOF
    export FAKE_DF_AVAIL_KIB=1048576
    QD_DIR="$TEST_TMPDIR/mut" check
    if [ "$QD_RC" = 0 ] && ! (assert_contains "$(row space)" "FAIL  space") 2> /dev/null; then
        return 0
    fi
    fail "the mutant still failed the space check: the suite cannot see it go"
}

run_test "a ready host: every check ok, exit 0"                t_a_ready_host
run_test "it keeps nothing: no scratch file, test file or store" t_writes_nothing_it_keeps
run_test "no fio on the host"                                  t_no_fio
run_test "the test file's directory is not there"              t_no_directory
run_test "too little space for the file"                       t_too_little_space
run_test "a filesystem without O_DIRECT"                       t_no_o_direct
run_test "an ioengine fio cannot use"                          t_a_missing_ioengine
run_test "a point fio's parse refuses"                         t_a_point_fio_refuses
run_test "a fractional level fio would truncate"               t_a_fractional_level
run_test "a point longer than --timeout"                       t_a_point_longer_than_the_timeout
run_test "a device: refused, and never written"                t_a_device
run_test "a directory this user cannot write"                  t_cannot_write_there
run_test "an unreachable host"                                 t_an_unreachable_host
run_test "a fio without --parse-only"                          t_a_fio_without_parse_only
run_test "every drive of a host (drives=)"                     t_on_drives
run_test "a design of another command"                         t_another_command
run_test "this machine's own dd and df"                        t_with_this_machines_dd_and_df
run_test "--dry-run runs nothing"                              t_dry_run
run_test "mutation: no space check, and the suite fails"       t_mutation_without_the_space_check_fails
finish
