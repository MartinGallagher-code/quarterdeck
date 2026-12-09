#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd doe init NAME --from COMMAND (QD-080): a designed experiment on any
# command, from one line.  The command is a stand-in benchmark whose
# answer depends on its arguments: throughput 3 x streams + window / 512
# (streams is the planted factor, window a small one), retransmits that
# fall as the window grows, and a latency that does not move.  doe is the
# helper's stand_in_doe, and the real one too where it is installed;
# provost is the real one, which reads the benchmark's JSON into the
# columns the pilot offers.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# bench STREAMS WINDOW [PROTO]: the stand-in benchmark, which logs each
# run to bench.log.  BENCH_FAIL=1 exits 3; BENCH_WORDS=1 prints no number.
bench() {
    cat > "$FAKE_BIN/bench" <<'EOF'
#!/bin/sh
echo "$*" >> "$TEST_TMPDIR/bench.log"
[ "${BENCH_FAIL:-}" = 1 ] && { echo "bench: no peer" >&2; exit 3; }
[ "${BENCH_WORDS:-}" = 1 ] && { echo "all good"; exit 0; }
s="$1" w="$2"
printf '{"throughput_gbps": %d.5, "retransmits": %d, "latency_us": 41.2, "proto": "%s"}\n' \
    "$((s * 3 + w / 512))" "$((5000 / w))" "${3:-tcp}"
EOF
    chmod +x "$FAKE_BIN/bench"
    export PATH="$FAKE_BIN:$PATH"
    : > "$TEST_TMPDIR/bench.log"
}

CMD='bench {streams} {window}'
VARY=(--vary streams=1..16 --vary window=64..4096)

# a key of a config, as JSON
cfg() { "$PY" -c 'import json,sys; c = json.load(open(sys.argv[1])); exec("print(json.dumps(" + sys.argv[2] + ", sort_keys=True))")' "$1" "$2"; }

# the runs of the bench, as the log has them
runs() { cat "$TEST_TMPDIR/bench.log"; }

t_init_from_writes_a_config_plan_run_and_analyze_take() {
    bench
    stand_in_doe
    qd doe init net --from "$CMD --proto {proto}" "${VARY[@]}" \
        --fix proto=tcp --maximize throughput_gbps > out 2> err
    assert_file_exists net.json
    assert_contains "$(cat out)" "wrote net.json: fractional-factorial, 2 factors, 4 points (--goal screen: which settings matter)"
    # the pilot ran once, at the middle of each range, and was kept nowhere
    assert_eq "$(runs)" "8 2080 --proto tcp"
    assert_contains "$(cat out)" "the pilot: the command once, at the middle levels, on"
    assert_contains "$(tr -s " " < out)" " 1 throughput_gbps 28.5"
    [ ! -e "$QD_STORE" ] || fail "the pilot filed into the store: $QD_STORE"
    # the config: the command, a factor per {name}, the fixed one, the
    # response with its column, and doe suggest's design and its reasons
    assert_eq "$(cfg net.json 'c["metadata"]["qd_command"]')" '"bench {streams} {window} --proto {proto}"'
    assert_eq "$(cfg net.json '[(f["name"], f["levels"], f["type"], f.get("dtype")) for f in c["factors"]]')" \
        '[["streams", ["1", "16"], "continuous", "int"], ["window", ["64", "4096"], "continuous", "int"]]'
    assert_eq "$(cfg net.json 'c["fixed_factors"]')" '{"proto": "tcp"}'
    assert_eq "$(cfg net.json '[(r["name"], r["column"], r["optimize"]) for r in c["responses"]]')" \
        '[["throughput_gbps", "throughput_gbps", "maximize"]]'
    assert_eq "$(cfg net.json 'c["settings"]')" '{"block_count": 1, "min_resolution": 4, "operation": "fractional_factorial"}'
    assert_contains "$(cfg net.json 'c["metadata"]["qd_suggest"]')" '"budget": 30, "doe_goal": "screening"'
    assert_contains "$(cfg net.json 'c["metadata"]["qd_suggest"]["why"]')" "Resolution IV"
    assert_contains "$(cfg net.json 'c["factors"][0]["description"]')" "--vary streams=1..16"
    assert_contains "$(cfg net.json 'c["responses"][0]["description"]')" "as --maximize throughput_gbps said"
    assert_eq "$(cfg net.json 'c["metadata"]["qd_pilot"]["levels"]')" '{"streams": "8", "window": "2080"}'
    # the plan, its run count and the time from the pilot's
    assert_contains "$(cat out)" "how long   about"
    assert_contains "$(cat out)" "4 points x"
    assert_contains "$(cat out)" "qd doe run net.json -s hosts.txt"
    # plan, run and analyze take it as it is
    assert_contains "$(qd doe plan net.json)" "net: 4 points of 2 factors, fractional_factorial"
    qd doe run net.json > out 2> err
    assert_contains "$(cat out)" "4 of 4 points measured"
    assert_eq "$(runs | wc -l | tr -d ' ')" "5"
    qd doe analyze net > an.out
    assert_contains "$(tr -s ' ' < an.out)" "throughput_gbps big: streams"
    # nothing is written over
    qd_rc doe init net --from "$CMD" "${VARY[@]}" --maximize throughput_gbps 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "net.json is there already: move it, -o another file, or --force to write over it"
    assert_eq "$(runs | wc -l | tr -d ' ')" "5"
    qd doe init net --from "$CMD" --vary streams=2..4 --vary window=64..128 \
        --maximize throughput_gbps --force > /dev/null 2>&1
    assert_eq "$(cfg net.json 'c["factors"][0]["levels"]')" '["2", "4"]'
}

# choices are categorical; a pilot runs a choice's first; a range of
# numbers that are not whole has no dtype, and its middle is halfway
t_choices_and_fractions() {
    bench
    stand_in_doe
    qd doe init p --from "bench {streams} 512 {proto} {scale}" \
        --vary proto=tcp,udp --vary streams=2..5 --vary scale=0.5..2 \
        --minimize retransmits -o other.json > out 2>&1
    assert_file_exists other.json
    [ ! -e p.json ] || fail "-o was not where it wrote"
    # the command's order, whatever --vary's
    assert_eq "$(cfg other.json '[(f["name"], f["levels"], f["type"], f.get("dtype")) for f in c["factors"]]')" \
        '[["streams", ["2", "5"], "continuous", "int"], ["proto", ["tcp", "udp"], "categorical", null], ["scale", ["0.5", "2"], "continuous", null]]'
    assert_eq "$(runs)" "3 512 tcp 1.25"
    assert_eq "$(cfg other.json '[(r["name"], r["optimize"]) for r in c["responses"]]')" '[["retransmits", "minimize"]]'
    assert_contains "$(tr -s " " < out)" " proto tcp / udp choices"
    assert_contains "$(tr -s " " < out)" " scale 0.5 .. 2 numbers"
}

t_every_refusal_names_its_problem_and_writes_nothing() {
    bench
    stand_in_doe
    no() {
        local want="$1"
        shift
        qd_rc doe init r --from "$@" 2> err > out
        assert_status "$QD_RC" 2 || { cat err; return 1; }
        assert_contains "$(cat err)" "$want" || return 1
        [ ! -e r.json ] || fail "r.json was written: $*"
    }
    no "the command names {window}, which no --vary or --fix gives: --vary window=LOW..HIGH (or A,B,C) to vary it, --fix window=VALUE to hold it" \
        "$CMD" --vary streams=1..16
    no "--vary rate: the command has no {rate} (it names {streams}, {window})" \
        "$CMD" "${VARY[@]}" --vary rate=1..2
    no "--fix rate: the command has no {rate}" "$CMD" "${VARY[@]}" --fix rate=1
    no "--vary streams=8..1: LOW..HIGH, the low end first (--vary streams=1..8)" \
        "$CMD" --vary streams=8..1 --vary window=64..4096
    no "--vary streams=4..4: one level, and a factor varies between two; to hold it there, --fix streams=4" \
        "$CMD" --vary streams=4..4 --vary window=64..4096
    no "--vary streams=4: one level" "$CMD" --vary streams=4 --vary window=64..4096
    no "--vary streams=x..4: a range is two numbers, LOW..HIGH (x is not one)" \
        "$CMD" --vary streams=x..4 --vary window=64..4096
    no "--vary streams=a,b,a: a is there twice" "$CMD" --vary streams=a,b,a --vary window=64..4096
    no "--vary streams=a,,b: an empty choice" "$CMD" --vary streams=a,,b --vary window=64..4096
    no "--vary takes NAME=LOW..HIGH or NAME=A,B,C: not 'streams'" "$CMD" --vary streams --vary window=64..4096
    no "--vary 9s: a name is a letter or _" "$CMD" --vary 9s=1..2 --vary window=64..4096
    no "--fix streams: streams is given twice (--vary)" "$CMD" "${VARY[@]}" --fix streams=1
    no "nothing varies: --vary NAME=LOW..HIGH (or A,B,C) for at least one {name} of the command" \
        "$CMD" --fix streams=1 --fix window=64
    no "--from wants the command a point runs" "" --vary streams=1..2
    # a name qd's own rows use, and {drive}, which is each host's drive
    no "--vary host: every point's rows have a column host already (qd's own)" \
        "bench {host} {window}" --vary host=1..2 --vary window=64..4096
    no "--vary point: every point's rows have a column point already" \
        "bench {point} {window}" --vary point=1..2 --vary window=64..4096
    no "--vary drive: {drive} is each host's drive (drives=FILE,... on its host line), never a factor" \
        "bench {drive} {window}" --vary drive=1..2 --vary window=64..4096
    # what the goal's designs cannot take
    no "--vary streams=a,b,c: a screen tries two levels of each setting (doe's fractional factorial or Plackett-Burman), and streams has 3: give two choices, or hold it with --fix streams=a" \
        "$CMD" --vary streams=a,b,c --vary window=64..4096
    no "--goal optimum fits a surface over numbers, and streams is a choice (a,b): hold it with --fix streams=a, or find which settings matter first with --goal screen" \
        "$CMD" --vary streams=a,b --vary window=64..4096 --goal optimum
    no "--goal optimum fits a surface, and streams is the only setting varied" \
        "$CMD" --vary streams=1..4 --fix window=64 --goal optimum
    no "--budget wants a number of runs above 0" "$CMD" "${VARY[@]}" --budget 0
    no "--no-pilot: then --maximize COL or --minimize COL names the response" \
        "$CMD" "${VARY[@]}" --no-pilot
    no "throughput_gbps is named twice as a response" \
        "$CMD" "${VARY[@]}" --maximize throughput_gbps --minimize throughput_gbps
    no "--set holds a fixed factor of a ready-made config (qd doe init fio); with --from, --fix NAME=VALUE holds one" \
        "$CMD" "${VARY[@]}" --set streams=1
    no "it takes no --dry-run (--no-pilot runs nothing)" "$CMD" "${VARY[@]}" --dry-run
    # a design's name as qd would file it
    qd_rc doe init Net --from "$CMD" "${VARY[@]}" 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "a design's name is lower-case letters, digits, '.', '_' and '-' (net, say)"
    # the flags are init --from's alone
    qd_rc doe plan x.json --vary streams=1..2 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "--vary is for qd doe init NAME --from 'COMMAND {name}'"
    qd_rc doe init fio --maximize x 2> err
    assert_contains "$(cat err)" "--maximize/--minimize is for qd doe init NAME --from"
    # none of these ran the command
    assert_eq "$(runs)" ""
}

# off a terminal, with no --maximize or --minimize, the pilot's numbers
# are listed and nothing is written: the flag is named
t_the_pilot_lists_its_numbers_and_off_a_terminal_names_the_flag() {
    bench
    stand_in_doe
    qd_rc doe init net --from "$CMD" "${VARY[@]}" > out 2> err < /dev/null
    assert_status "$QD_RC" 2
    assert_contains "$(tr -s ' ' < out)" "1 throughput_gbps 28.5"
    assert_contains "$(tr -s ' ' < out)" "2 retransmits 2"
    assert_contains "$(tr -s ' ' < out)" "3 latency_us 41.2"
    # a word is no number
    assert_not_contains "$(cat out)" "proto"
    assert_contains "$(cat err)" "which number is the response? --maximize COL or --minimize COL (the pilot found throughput_gbps, retransmits, latency_us): nothing is asked, as nothing is attached to this terminal, and nothing was written"
    [ ! -e net.json ] || fail "net.json was written"
    # a column the pilot did not find is refused, naming what it found
    qd_rc doe init net --from "$CMD" "${VARY[@]}" --maximize mbps 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "mbps is not a number the pilot found; it found throughput_gbps, retransmits, latency_us"
    [ ! -e net.json ] || fail "net.json was written"
}

# a pilot that fails, or answers with no number, writes nothing
t_a_failed_or_wordy_pilot_writes_nothing() {
    bench
    stand_in_doe
    BENCH_FAIL=1 qd_rc doe init net --from "$CMD" "${VARY[@]}" --maximize x 2> err > out
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "the pilot did not answer ok on"
    assert_contains "$(cat err)" "failed (bench: no peer). Nothing was written: fix the command, or with --no-pilot name the response (--maximize COL)"
    BENCH_WORDS=1 qd_rc doe init net --from "$CMD" "${VARY[@]}" 2> err > out
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "provost found no number in the pilot's answer"
    [ ! -e net.json ] || fail "net.json was written"
    [ ! -e "$QD_STORE" ] || fail "the pilot filed into the store: $QD_STORE"
}

t_no_pilot_with_maximize_runs_nothing() {
    bench
    stand_in_doe
    qd doe init net --from "$CMD" "${VARY[@]}" --no-pilot \
        --maximize mbps --minimize latency_us > out 2>&1
    assert_eq "$(runs)" ""
    assert_eq "$(cfg net.json '[(r["name"], r["column"], r["optimize"]) for r in c["responses"]]')" \
        '[["mbps", "mbps", "maximize"], ["latency_us", "latency_us", "minimize"]]'
    assert_contains "$(cfg net.json 'c["responses"][0]["description"]')" "not seen yet (--no-pilot)"
    assert_eq "$(cfg net.json '"qd_pilot" in c["metadata"]')" "false"
    assert_contains "$(cat out)" "how long   not known: --no-pilot ran nothing to time"
}

# on a fleet, the pilot runs on the first host only; the estimate counts
# the hosts a point runs on, --jobs at a time
t_the_pilot_runs_on_the_first_host() {
    bench
    stand_in_doe
    install_fake_ssh
    printf 'a\nb\nc\n' > hosts.txt
    for h in a b c; do fake_host "$h"; done
    qdf doe init net --from "$CMD" "${VARY[@]}" -s hosts.txt -j 2 \
        --maximize throughput_gbps > out 2>&1
    assert_eq "$(cfg net.json 'c["metadata"]["qd_pilot"]["host"]')" '"a"'
    assert_eq "$(runs)" "8 2080"
    assert_contains "$(cat out)" "the pilot: the command once, at the middle levels, on a;"
    assert_contains "$(tr -s ' \n' '  ' < out)" "each on 3 hosts 2 at a time (--jobs)"
}

# the pilot goes past the danger guard as a design's points do
t_the_danger_guard_stops_a_pilot_without_yes() {
    bench
    stand_in_doe
    qd_rc doe init net --from "$CMD --truncate" "${VARY[@]}" \
        --maximize throughput_gbps 2> err < /dev/null
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "refusing to run this on a fleet: it looks like truncate"
    assert_contains "$(cat err)" "qd doe init net --from 'bench {streams} {window} --truncate' ... --yes"
    assert_eq "$(runs)" ""
    [ ! -e net.json ] || fail "net.json was written"
    qd doe init net --from "$CMD --truncate" "${VARY[@]}" \
        --maximize throughput_gbps --yes > /dev/null 2>&1
    assert_eq "$(runs)" "8 2080 --truncate"
    assert_file_exists net.json
}

# at a terminal, with no --maximize or --minimize, it asks: which of the
# numbers, then for each whether higher is better
t_at_a_terminal_it_asks_for_the_response() {
    bench
    stand_in_doe
    "$PY" - "$PY" "$QD_DIR/qd" <<'EOF' > pty.out
import os, pty, select, subprocess, sys, time
py, qd = sys.argv[1:3]
answers = [b"9,x\n", b"1,latency_us\n", b"\n", b"n\n"]
prompts = (b"(several: 1,3): ", b"[Y/n] ")
master, slave = pty.openpty()
p = subprocess.Popen([py, qd, "doe", "init", "net", "--from",
                      "bench {streams} {window}", "--vary", "streams=1..16",
                      "--vary", "window=64..4096"],
                     stdin=slave, stdout=slave, stderr=slave)
os.close(slave)
out, sent, end = b"", 0, time.time() + 120
while time.time() < end:
    r = select.select([master], [], [], 0.2)[0]
    if r:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        asked = sum(out.count(q) for q in prompts)
        while sent < asked and sent < len(answers):
            os.write(master, answers[sent])
            sent += 1
    elif p.poll() is not None:
        break
else:
    p.kill()
    out += b"\nTIMED OUT\n"
rc = p.wait()
sys.stdout.write(out.decode("utf-8", "replace"))
sys.stdout.write("\nrc=%d\n" % rc)
EOF
    out="$(cat pty.out)"
    assert_not_contains "$out" "TIMED OUT"
    assert_contains "$out" "9, x: a # from 1 to 3, or a column the pilot found"
    assert_contains "$out" "throughput_gbps: is higher better (maximize it)? [Y/n]"
    assert_contains "$out" "latency_us: is higher better (maximize it)? [Y/n]"
    assert_contains "$out" "wrote net.json"
    assert_contains "$out" "rc=0"
    assert_eq "$(cfg net.json '[(r["column"], r["optimize"]) for r in c["responses"]]')" \
        '[["throughput_gbps", "maximize"], ["latency_us", "minimize"]]'
    assert_contains "$(cfg net.json 'c["responses"][1]["description"]')" "as chosen at the pilot"
}

# --goal optimum asks doe suggest for a response surface, and takes only
# the central composite or Box-Behnken that qd doe surface fits
t_goal_optimum_and_budget_go_to_doe_suggest() {
    bench
    stand_in_doe
    qd doe init opt --from "$CMD" "${VARY[@]}" --goal optimum \
        --maximize throughput_gbps > out 2>&1
    assert_contains "$(cat out)" "wrote opt.json: central-composite, 2 factors, 16 points (--goal optimum: the best settings)"
    assert_eq "$(cfg opt.json 'c["settings"]')" '{"block_count": 1, "operation": "central_composite", "replicate_center": 5}'
    assert_contains "$(cfg opt.json 'c["metadata"]["qd_suggest"]["why"]')" "Central composite on 2 continuous factors"
    qd doe run opt.json -q > /dev/null 2>&1
    assert_contains "$(qd doe surface opt 2>&1)" "throughput_gbps"
    qd_rc doe init small --from "$CMD" "${VARY[@]}" --goal optimum --budget 5 \
        --maximize throughput_gbps 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "doe suggest, for 2 numeric factors with a budget of 5 runs, chose full factorial, not a central composite or Box-Behnken"
    assert_contains "$(cat err)" "(a larger --budget gives it room for one)"
    [ ! -e small.json ] || fail "small.json was written"
    # a screen's budget goes to doe suggest too
    qd doe init few --from "$CMD" "${VARY[@]}" --budget 8 --no-pilot \
        --maximize throughput_gbps > /dev/null 2>&1
    assert_eq "$(cfg few.json 'c["settings"]')" '{"block_count": 1, "min_resolution": 3, "operation": "fractional_factorial"}'
    assert_eq "$(cfg few.json 'c["metadata"]["qd_suggest"]["budget"]')" "8"
}

# {drive} is left to each host's drives: the pilot runs on the first drive
# of the first host
t_the_pilot_of_a_drive_command_runs_on_one_drive() {
    bench
    stand_in_doe
    install_fake_ssh
    fake_host a
    echo "a drives=/srv/d0/f,/srv/d1/f" > hosts.txt
    qdf doe init dr --from "bench {streams} {window} {drive}" "${VARY[@]}" \
        -s hosts.txt --maximize throughput_gbps > out 2>&1
    assert_eq "$(runs)" "8 2080 /srv/d0/f"
    assert_eq "$(cfg dr.json 'c["metadata"]["qd_pilot"]["drive"]')" '"/srv/d0/f"'
    assert_contains "$(tr -s ' \n' '  ' < out)" "each drive in turn (2 a host)"
    # a host naming no drives cannot run it
    echo a > hosts.txt
    qdf_rc doe init dr2 --from "bench {streams} {window} {drive}" "${VARY[@]}" \
        -s hosts.txt --maximize throughput_gbps 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "the command names {drive}, but no host names its drives"
}

# the real doe, where installed: the design is the one doe suggest picks
# for the factor count and the goal, and the planted factor ranks first
# a screen of one number has no surface to follow it: qd doe next says
# so, and why, where doe would be asked for a central composite of one
# factor and fail (pyDOE3's ccdesign wants two)
t_next_on_a_screen_of_one_number_says_why() {
    bench
    stand_in_doe
    qd doe init one --from "bench {streams} 512" --vary streams=1..16 \
        --no-pilot --maximize throughput_gbps > /dev/null 2>&1
    qd doe run one.json > /dev/null 2>&1
    qd_rc doe next one -c throughput_gbps > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "nothing to fit a surface over but streams: a central composite or Box-Behnken varies two numbers or more. the screen varied no other number: qd doe analyze one -c throughput_gbps gives streams's best level"
    [ -z "$(ls one-*.json 2>/dev/null)" ] || fail "a follow-up was written: $(ls one-*.json)"
    # another number that did not move it is not taken on its own, and
    # --factors takes it on
    qd doe init two --from "bench {streams} 512 tcp {scale}" \
        --vary streams=1..16 --vary scale=1..2 \
        --no-pilot --maximize throughput_gbps > /dev/null 2>&1
    qd doe run two.json > /dev/null 2>&1
    qd_rc doe next two -c throughput_gbps > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "streams is the only number that moved throughput_gbps in the screen; --factors streams,scale varies scale too"
    qd_rc doe next two -c throughput_gbps --factors streams > out 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "--factors names one; name another of the screen's numbers too (--factors streams,scale)"
    qd doe next two -c throughput_gbps --factors streams,scale > out 2> err
    assert_contains "$(cat out)" "central-composite on 2 factors"
}

t_with_the_real_doe() {
    if ! command -v doe > /dev/null 2>&1; then
        echo "  (doe is not installed here: pip install doehelper)"
        return 0
    fi
    unset QD_DOE
    bench
    want="$(doe suggest --factors 2 --budget 30 --goal screening | sed -n 's/^ *operation *: //p')"
    qd doe init net --from "$CMD" "${VARY[@]}" --maximize throughput_gbps > out 2>&1
    assert_eq "$(cfg net.json 'c["settings"]["operation"]')" "\"$want\""
    qd doe run net.json -q > /dev/null 2>&1
    qd doe analyze net > an.out
    assert_contains "$(tr -s ' ' < an.out)" "throughput_gbps big: streams"
    want="$(doe suggest --factors 2 --budget 30 --goal response_surface | sed -n 's/^ *operation *: //p')"
    qd doe init opt --from "$CMD" "${VARY[@]}" --goal optimum --no-pilot \
        --maximize throughput_gbps > /dev/null 2>&1
    assert_eq "$(cfg opt.json 'c["settings"]["operation"]')" "\"$want\""
    # doe keeps a whole-number range's levels whole (dtype int)
    assert_not_contains "$(qd doe plan opt.json)" ".5 "
}

run_test "init --from: a config plan, run, analyze take" t_init_from_writes_a_config_plan_run_and_analyze_take
run_test "choices, fractions and -o"                     t_choices_and_fractions
run_test "every refusal names it and writes nothing"     t_every_refusal_names_its_problem_and_writes_nothing
run_test "the pilot lists numbers; off a tty, the flag"  t_the_pilot_lists_its_numbers_and_off_a_terminal_names_the_flag
run_test "a failed or wordy pilot writes nothing"        t_a_failed_or_wordy_pilot_writes_nothing
run_test "--no-pilot with --maximize runs nothing"       t_no_pilot_with_maximize_runs_nothing
run_test "the pilot runs on the first host"              t_the_pilot_runs_on_the_first_host
run_test "the danger guard stops a pilot without --yes"  t_the_danger_guard_stops_a_pilot_without_yes
run_test "at a terminal it asks for the response"        t_at_a_terminal_it_asks_for_the_response
run_test "--goal optimum and --budget go to doe suggest" t_goal_optimum_and_budget_go_to_doe_suggest
run_test "a drive command's pilot runs on one drive"     t_the_pilot_of_a_drive_command_runs_on_one_drive
run_test "next on a screen of one number says why"       t_next_on_a_screen_of_one_number_says_why
run_test "with the real doe, where installed"            t_with_the_real_doe
finish
