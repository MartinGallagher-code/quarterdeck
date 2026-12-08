#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd doe init fio: QD-067's Plackett-Burman screen of fio's parameters on
# one drive of one host.  fio is played by the helper's stand_in_fio, whose
# JSON answer is a known function of its options (the factors it was
# built to depend on are listed above it in test_helper.bash), so the
# screen's ranking must name exactly those.  doe is the helper's
# stand_in_doe, and the real one too where it is installed; provost is the
# real one, which parses fio's JSON into the columns the responses read.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"
use_fixtures

# the screen's starting config, its fio file on a scratch directory
# (--set, QD-079: no editing the config by hand)
screen() {
    stand_in_fio
    install_fake_ssh
    fake_host a
    echo a > hosts.txt
    qd doe init fio --set "filename=${1:-/srv/scratch/qd-fio.dat}" > init.out
}

# the screen, run on host a: made once, and copied into each case that
# starts from it
ran_screen() {
    stand_in_doe
    screen
    qdf doe run fio-screen.json -s hosts.txt -q > /dev/null
}

# the line of the ranking that starts with a response, and the one after
ranking() { sed -n "/^  $1 /{N;p;}" "${2:-an.out}"; }

# the analysis, its runs of spaces made one
flat_an() { tr -s ' ' < an.out; }

t_init_writes_the_screen() {
    stand_in_doe
    qd doe init fio > out
    assert_file_exists fio-screen.json
    assert_contains "$(cat out)" "wrote fio-screen.json: plackett-burman, 7 factors, each setting run twice (block_count 2)"
    assert_contains "$(cat out)" "iodepth    1 / 32"
    assert_contains "$(cat out)" "filename   /mnt/DRIVE/qd-fio.dat  held fixed"
    assert_contains "$(cat out)" "qd doe run fio-screen.json -s hosts.txt"
    # every factor carries its reason; every response the column it is read from
    "$PY" - <<'EOF'
import json
c = json.load(open("fio-screen.json"))
assert c["settings"] == {"operation": "plackett_burman", "block_count": 2}, \
    c["settings"]
names = [f["name"] for f in c["factors"]]
assert names == ["bs", "iodepth", "numjobs", "rwmixread", "rw", "ioengine",
                 "direct"], names
for f in c["factors"]:
    assert len(f["levels"]) == 2 and len(f["description"]) > 40, f
assert set(c["fixed_factors"]) == {"filename", "size", "runtime", "ramp_time"}
for r in c["responses"]:
    assert r["column"].startswith("jobs.0.") and r["optimize"], r
assert "{bs}k" in c["metadata"]["qd_command"]
EOF
    # the plan says run needs no command: the config has one
    out="$(qd doe plan fio-screen.json)"
    # run twice (QD-079): the 8 settings in block 1, and again in block 2
    assert_contains "$out" "fio-screen: 16 points of 7 factors"
    assert_eq "$(printf '%s\n' "$out" | awk '$2 == 1' | wc -l | tr -d ' ')" 8
    assert_eq "$(printf '%s\n' "$out" | awk '$2 == 2' | wc -l | tr -d ' ')" 8
    assert_eq "$(printf '%s\n' "$out" | awk '$2 == 1 {$1 = ""; $2 = ""; print}' | sort)" \
        "$(printf '%s\n' "$out" | awk '$2 == 2 {$1 = ""; $2 = ""; print}' | sort)"
    assert_contains "$out" "qd doe run fio-screen.json -s hosts.txt "
    assert_not_contains "$out" "COMMAND"
    # an edited config is never written over
    qd_rc doe init fio 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "fio-screen.json is there already"
    qd_rc doe init iperf 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "no starting config 'iperf': fio"
    # --set holds a fixed factor at a value in what init writes (QD-079)
    mkdir set && cd set || return 1
    qd doe init fio --set filename=/mnt/nvme1/qd-fio.dat --set size=4G > out
    assert_contains "$(cat out)" "filename   /mnt/nvme1/qd-fio.dat  held fixed"
    assert_contains "$(cat out)" "size       4G                     held fixed"
    "$PY" -c '
import json
f = json.load(open("fio-screen.json"))["fixed_factors"]
assert f == {"filename": "/mnt/nvme1/qd-fio.dat", "size": "4G",
             "runtime": "60", "ramp_time": "10"}, f
'
    rm fio-screen.json out
    # a factor the design varies, a name it does not hold, no value: each
    # refused, and nothing written
    qd_rc doe init fio --set bs=8 2> ../err
    assert_status "$QD_RC" 2
    assert_contains "$(cat ../err)" "--set bs: the fio design varies bs"
    assert_contains "$(cat ../err)" "one of filename, ramp_time, runtime, size"
    qd_rc doe init fio --set sise=4G 2> ../err
    assert_status "$QD_RC" 2
    assert_contains "$(cat ../err)" "--set sise: the fio design holds no sise fixed; it holds filename, ramp_time, runtime, size"
    for bad in size size= =4G; do
        qd_rc doe init fio --set "$bad" 2> ../err
        assert_status "$QD_RC" 2
        assert_contains "$(cat ../err)" "--set takes NAME=VALUE"
    done
    # fio-drives' files are each host's drives=, not a fixed factor
    qd_rc doe init fio-drives --set filename=/x 2> ../err
    assert_status "$QD_RC" 2
    assert_contains "$(cat ../err)" "its drives' files are each host's drives="
    [ -z "$(ls)" ] || fail "a refused --set wrote $(ls)"
    # and only init writes a config
    qd doe init fio > /dev/null
    qd_rc doe plan fio-screen.json --set size=4G 2> ../err
    assert_status "$QD_RC" 2
    assert_contains "$(cat ../err)" "--set holds a fixed factor in the config qd doe init writes"
}

t_the_screen_files_every_point_with_fio_columns() {
    stand_in_doe
    screen
    qdf_rc doe run fio-screen.json -s hosts.txt -q > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    # a point runs longer than qd's 60 s default: the config's qd_timeout
    # raises --timeout, and says so
    assert_contains "$(cat err)" "--timeout 180s, as the config's metadata.qd_timeout asks"
    assert_contains "$(cat out)" "next: qd doe analyze fio-screen"
    assert_eq "$(grep -c '1/1 ok' out)" "16"
    # the command was the config's, its fixed factors and levels put in
    grep -q 'fio --name=qd-screen --filename=/srv/scratch/qd-fio.dat --size=8G --time_based --runtime=60 --ramp_time=10 --group_reporting --output-format=json --rw=' "$FAKE_SSH_LOG" ||
        fail "the command run was not the config's: $(tail -1 "$FAKE_SSH_LOG")"
    # a point's row: its factor levels, and fio's JSON as provost parses it
    csv="$(qd show latest --cols host,bs,iodepth,numjobs,rwmixread,rw,ioengine,direct,jobs.0.read.iops,jobs.0.write.clat_ns.percentile.99.000000 --format csv)"
    assert_contains "$csv" "host,bs,iodepth,numjobs,rwmixread,rw,ioengine,direct,jobs.0.read.iops,jobs.0.write.clat_ns.percentile.99.000000"
    assert_eq "$(printf '%s\n' "$csv" | sed -n 2p | cut -d, -f1)" "a"
    for c in jobs.0.read.iops jobs.0.write.iops jobs.0.read.bw_bytes \
             jobs.0.read.clat_ns.mean; do
        [ -n "$(qd show latest --cols "$c" --format csv | sed -n 2p)" ] ||
            fail "no $c in the point's row"
    done
}

t_the_analysis_ranks_the_planted_factors_per_response() {
    fixture ran ran_screen
    qd doe analyze fio-screen > an.out
    assert_contains "$(cat an.out)" "8 responses per point"
    assert_contains "$(cat an.out)" "read_lat_p99=jobs.0.read.clat_ns.percentile.99.000000"
    # each response's big factors are the ones stand_in_fio depends on, in
    # the order of their effects, with the level that is better for it
    assert_contains "$(ranking read_iops)" "big: iodepth 67% (max 32), bs 33% (max 4)"
    assert_contains "$(ranking write_iops)" "big: numjobs 71% (max 8), rwmixread 29% (max 30)"
    assert_contains "$(ranking read_lat_mean)" "big: iodepth 80% (min 1)"
    assert_contains "$(ranking read_lat_mean)" "then: numjobs 20%"
    assert_contains "$(ranking read_lat_p99)" "big: rw 71% (min rw), ioengine 29% (min io_uring)"
    assert_contains "$(ranking write_lat_mean)" "big: numjobs 100% (min 1)"
    assert_contains "$(ranking write_lat_p99)" "big: direct 74% (min 1), rw 26% (min rw)"
    # and they differ where the stand-in makes them differ
    assert_not_contains "$(ranking read_iops)" "numjobs 71%"
    assert_not_contains "$(ranking write_iops | head -1)" "iodepth"
    # all of them went to doe in one go, each with its main effects
    for r in read_iops write_iops read_bw write_bw read_lat_mean \
             read_lat_p99 write_lat_mean write_lat_p99; do
        assert_contains "$(cat an.out)" "=== Main Effects: $r ==="
    done
    assert_eq "$(grep -c '^read_iops ' "$FAKE_BIN/doe-values")" "16"
}

# -c picks responses: a column, or a response of the config by name
t_c_picks_the_responses() {
    fixture ran ran_screen
    out="$(qd doe analyze fio-screen -c jobs.0.read.iops)"
    assert_contains "$out" "jobs.0.read.iops per point (median over the hosts"
    assert_contains "$out" "big: iodepth 67% (max 32), bs 33% (max 4)"
    assert_not_contains "$out" "write_iops"
    out="$(qd doe analyze fio-screen -c read_iops,write_lat_p99)"
    assert_contains "$out" "2 responses per point"
    assert_contains "$out" "=== Main Effects: write_lat_p99 ==="
    assert_not_contains "$out" "=== Main Effects: read_bw ==="
    # a column no point has is said, not analysed as zeros
    qd_rc doe analyze fio-screen -c jobs.0.nothing 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "only 0 of the design's 16 points have a jobs.0.nothing"
}

# a point where fio failed: fio still prints its JSON, every figure 0,
# and none of those zeros reaches doe -- the point is blank, left out
t_a_failed_point_is_left_out_not_zero() {
    stand_in_doe
    screen
    # one setting of the stand-in's design, and only one, has all three:
    # its point in each of the two blocks
    FIO_FAIL="--bs=128k --iodepth=32 --numjobs=8" \
        qdf_rc doe run fio-screen.json -s hosts.txt -q > out
    assert_status "$QD_RC" 1
    assert_eq "$(grep -c '0/1 ok' out)" "2"
    assert_contains "$(cat out)" "14 of 16 points measured"
    # the zeros were filed, as fio printed them, beside a status that is not ok
    grep '0/1 ok' out | sed 's/.*(\(.*\))$/\1/' > failed.txt
    while IFS= read -r run; do
        row="$(qd show "$run" --cols status,jobs.0.error,jobs.0.read.iops --format csv < /dev/null | sed -n 2p)"
        case "$row" in
            ok,*) fail "the failed point's row is ok: $row" ;;
            *,22,0 | *,22,0.0) ;;
            *) fail "the failed point's row: $row" ;;
        esac
    done < failed.txt
    qd doe analyze fio-screen > an.out
    points="$(qd doe status fio-screen | awk '/0\/1$/ {print $1}')"
    assert_eq "$(printf '%s\n' "$points" | wc -l | tr -d ' ')" 2
    # their rows of responses are blank, and doe was handed 14 points, no zeros
    for point in $points; do
        assert_eq "$(grep -cE "^ +$point\$" an.out)" "1"
        assert_eq "$(grep -c " $point " "$FAKE_BIN/doe-values")" "0"
    done
    assert_contains "$(cat an.out)" "Partial mode: analyzing 14/16 completed runs"
    assert_eq "$(grep -c '^read_iops ' "$FAKE_BIN/doe-values")" "14"
    assert_eq "$(grep -cE ' (0|0\.0)$' "$FAKE_BIN/doe-values")" "0"
    assert_contains "$(ranking read_iops)" "big: iodepth"
    # run again, the failed points (and only they) are measured again
    qdf_rc doe run fio-screen.json -s hosts.txt -q > out
    assert_status "$QD_RC" 0
    assert_eq "$(grep -c '1/1 ok' out)" "2"
    assert_contains "$(cat out)" "16 of 16 points measured"
}

# fio writing a device destroys what is on it: refused without --yes,
# before any point runs; reading one, or writing a file, is not
t_a_raw_device_write_needs_yes() {
    stand_in_doe
    screen /dev/nvme0n1
    qdf_rc doe run fio-screen.json -s hosts.txt -q 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "it looks like fio writing a raw device"
    assert_contains "$(cat err)" "qd doe run --yes"
    assert_eq "$(ssh_calls)" "0"
    qd_rc doe status fio-screen 2> err
    assert_contains "$(cat err)" "no design"
    qdf_rc doe run fio-screen.json -s hosts.txt -q --yes > out
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    # a read of the device is no write
    qdf_rc run -s hosts.txt -q -- fio --filename=/dev/nvme0n1 --rw=randread --output-format=json > /dev/null
    assert_status "$QD_RC" 0
    qdf_rc run -s hosts.txt -q -- fio --rw=randwrite --filename=/dev/sdb 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "fio writing a raw device"
}

# what a design holds fixed is part of it: another file is another design
t_another_fixed_factor_is_another_design() {
    fixture ran ran_screen
    sed -i.bak 's#"size": "8G"#"size": "16G"#' fio-screen.json
    qdf_rc doe run fio-screen.json -s hosts.txt -q 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "was run with other fixed factors (filename=/srv/scratch/qd-fio.dat ramp_time=10 runtime=60 size=8G)"
    qdf_rc doe run fio-screen.json -s hosts.txt -q --name fio-16g > out
    assert_status "$QD_RC" 0
    grep -q -- '--size=16G' "$FAKE_SSH_LOG" || fail "the new design did not use size 16G"
    # and a {name} that is neither factor nor held fixed is still refused
    qdf_rc doe run fio-screen.json -s hosts.txt --name typo -- 'fio --bs={bs}k --size={sise}' 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "{sise}, which is not a factor of the design"
    assert_contains "$(cat err)" "held fixed: filename, ramp_time, runtime, size"
}

t_with_the_real_doe() {
    if ! command -v doe > /dev/null 2>&1; then
        echo "  (doe is not installed here: pip install doehelper)"
        return 0
    fi
    unset QD_DOE
    screen
    qdf doe run fio-screen.json -s hosts.txt -q > out
    assert_contains "$(cat out)" "16 of 16 points measured"
    qd doe analyze fio-screen > an.out
    assert_contains "$(cat an.out)" "=== Alias Structure: Plackett Burman ==="
    # run twice (QD-079), the screen's ANOVA has a row for the passes
    # (blocks), as it does not run once.  This stand-in fio answers the
    # same twice, so there is no noise to test against here and doe prints
    # no F; test_fio_study.sh's noisy one shows the p-values.
    assert_contains "$(cat an.out)" "=== ANOVA Table: read_iops ==="
    assert_contains "$(flat_an)" "Block 1 "
    assert_contains "$(ranking read_iops)" "big: iodepth 67% (max 32), bs 33% (max 4)"
    assert_contains "$(ranking write_iops)" "big: numjobs 71% (max 8), rwmixread 29% (max 30)"
    assert_contains "$(ranking read_lat_p99)" "big: rw 71% (min rw), ioengine 29% (min io_uring)"
    assert_contains "$(ranking write_lat_p99)" "big: direct 74% (min 1), rw 26% (min rw)"
}

run_test "init fio writes the screen's config"         t_init_writes_the_screen
run_test "the screen files every point, fio's columns" t_the_screen_files_every_point_with_fio_columns
run_test "the planted factors rank first, per response" t_the_analysis_ranks_the_planted_factors_per_response
run_test "-c picks the responses"                       t_c_picks_the_responses
run_test "a failed point is left out, not zero"         t_a_failed_point_is_left_out_not_zero
run_test "fio writing a raw device needs --yes"         t_a_raw_device_write_needs_yes
run_test "another fixed factor, another design"         t_another_fixed_factor_is_another_design
run_test "with the real doe, where installed"           t_with_the_real_doe
finish
