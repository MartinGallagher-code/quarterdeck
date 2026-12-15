#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd doe new (QD-083): a designed experiment by answering questions.  Its
# answers become `qd doe init NAME --from ...`'s, so a case answers on a
# pseudo-terminal (Python's pty, as test_setup.sh does) and checks that
# the config is the one that line writes.  The command is test_doe_from's
# stand-in benchmark; doe is the helper's stand_in_doe; provost the real
# one, which reads the benchmark's JSON for the pilot.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# the stand-in benchmark, logging each run to bench.log
bench() {
    cat > "$FAKE_BIN/bench" <<'EOF'
#!/bin/sh
echo "$*" >> "$TEST_TMPDIR/bench.log"
s="$1" w="$2"
printf '{"throughput_gbps": %d.5, "retransmits": %d, "latency_us": 41.2}\n' \
    "$((s * 3 + w / 512))" "$((5000 / w))"
EOF
    chmod +x "$FAKE_BIN/bench"
    export PATH="$FAKE_BIN:$PATH"
    : > "$TEST_TMPDIR/bench.log"
    # a directory of its own, so a case can see everything written
    mkdir -p "$TEST_TMPDIR/work"
    cd "$TEST_TMPDIR/work" || return 1
}

CMD='bench {streams} {window}'

# a key of a config, as JSON
cfg() { "$PY" -c 'import json,sys; c = json.load(open(sys.argv[1])); exec("print(json.dumps(" + sys.argv[2] + ", sort_keys=True))")' "$1" "$2"; }

# a config as JSON with the pilot's seconds (and the timeout it sets) left
# out: everything else of two configs for the same answers is the same
same_part() {
    "$PY" -c '
import json, sys
c = json.load(open(sys.argv[1]))
c["metadata"].pop("qd_timeout", None)
(c["metadata"].get("qd_pilot") or {}).pop("seconds", None)
print(json.dumps(c, sort_keys=True))' "$1"
}

runs() { cat "$TEST_TMPDIR/bench.log"; }

# wizard ANSWER... -- QD-ARGS...: qd doe new (WIZ_VERB=init: qd doe
# init) at a terminal, each answer
# typed once a question is waiting (^C sends Ctrl-C); the screen, then
# rc=N, in wiz.out
wizard() {
    "$PY" - "$PY" "$QD_DIR/qd" "$@" <<'EOF' > wiz.out
import os, pty, select, signal, subprocess, sys, time
py, qd = sys.argv[1:3]
rest = sys.argv[3:]
i = rest.index("--")
answers, argv = rest[:i], rest[i + 1:]
master, slave = pty.openpty()
# SIGINT as a terminal's shell leaves it: a suite run in the background
# starts with it ignored, and Python then never raises KeyboardInterrupt,
# so the ^C below was lost and read as the input ending (QD-087)
p = subprocess.Popen([py, qd, "doe", os.environ.get("WIZ_VERB", "new")] + argv,
                     stdin=slave, stdout=slave, stderr=slave,
                     preexec_fn=lambda: signal.signal(
                         signal.SIGINT, signal.SIG_DFL))
os.close(slave)
out, sent, end, last = b"", 0, time.time() + 120, time.time()
while time.time() < end:
    r = select.select([master], [], [], 0.1)[0]
    if r:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        last = time.time()
    elif p.poll() is not None:
        break
    elif (time.time() - last > 0.3 and out.endswith(b" ") and
          out.rstrip(b" ").endswith((b":", b"]"))):
        # a question is waiting: the next answer, or Ctrl-D when none
        a = answers[sent] if sent < len(answers) else None
        if a == "^C":
            # what Ctrl-C at a terminal sends; the pty is not the
            # child's controlling terminal, so its ^C would be a letter
            p.send_signal(signal.SIGINT)
        else:
            os.write(master, b"\x04" if a is None else a.encode() + b"\n")
        sent += 1
        last = time.time()
else:
    p.kill()
    out += b"\nTIMED OUT\n"
rc = p.wait()
sys.stdout.write(out.decode("utf-8", "replace").replace("\r\n", "\n"))
sys.stdout.write("\nrc=%d\n" % rc)
EOF
    assert_not_contains "$(cat wiz.out)" "TIMED OUT"
    assert_not_contains "$(cat wiz.out)" "Traceback"
}

# the answers for CMD: the command, both suggested ranges, no sysctl, a
# screen, the name net, no more options, the pilot, its first number,
# higher is better
ANSWERS=("$CMD" "" "" "" "1" "net" "" "" "1" "")

t_at_a_terminal_it_writes_what_init_from_writes() {
    bench
    stand_in_doe
    mkdir a b
    (cd a && wizard "${ANSWERS[@]}" --)
    out="$(cat a/wiz.out)"
    assert_contains "$out" "1. What do you want to measure?"
    assert_contains "$out" "2. What do you want to vary?"
    assert_contains "$out" "{streams} [1..16]:"
    assert_contains "$out" "{window} [64..4096]:"
    assert_contains "$out" "3. What do you want to learn?"
    assert_contains "$out" "4. Where?"
    assert_contains "$out" "on this machine"
    assert_contains "$out" "5. A pilot run"
    assert_contains "$out" "which to improve?"
    assert_contains "$out" "wrote net.json: fractional-factorial, 2 factors, 4 points"
    # the end: the run count, the time, the next two commands
    assert_contains "$out" "how long"
    assert_contains "$out" "qd doe run net.json"
    assert_contains "$out" "qd doe analyze net"
    assert_contains "$out" "rc=0"
    # it ran the pilot once, and nothing else
    assert_eq "$(runs)" "8 2080"
    # the line it prints writes the same config
    line="$(grep -A1 "The same in one line" a/wiz.out | tail -1)"
    assert_eq "$(printf '%s' "$line" | sed 's/^ *//')" \
        "qd doe init net --from 'bench {streams} {window}' --vary streams=1..16 --vary window=64..4096 --maximize throughput_gbps"
    # init --from with the same flags, its response chosen at the pilot
    # the same way
    (cd b && WIZ_VERB=init wizard "1" "" -- net --from "$CMD" \
        --vary streams=1..16 --vary window=64..4096)
    assert_file_exists a/net.json
    assert_file_exists b/net.json
    assert_eq "$(same_part a/net.json)" "$(same_part b/net.json)"
    assert_eq "$(cfg a/net.json '[(r["column"], r["optimize"]) for r in c["responses"]]')" \
        '[["throughput_gbps", "maximize"]]'
}

t_a_held_setting_and_the_goal_optimum() {
    bench
    stand_in_doe
    wizard "$CMD --proto {proto}" "2..12" "" "=tcp" "" "2" "opt" "" "" "1,2" "" "n" --
    out="$(cat wiz.out)"
    assert_contains "$out" "{proto} (a guess: give the range you mean) [1..16]:"
    assert_contains "$out" "wrote opt.json: central-composite"
    assert_eq "$(cfg opt.json 'c["fixed_factors"]')" '{"proto": "tcp"}'
    assert_eq "$(cfg opt.json '[(f["name"], f["levels"]) for f in c["factors"]]')" \
        '[["streams", ["2", "12"]], ["window", ["64", "4096"]]]'
    assert_eq "$(cfg opt.json '[(r["column"], r["optimize"]) for r in c["responses"]]')" \
        '[["throughput_gbps", "maximize"], ["retransmits", "minimize"]]'
    assert_contains "$out" "qd doe init opt --from 'bench {streams} {window} --proto {proto}' --vary streams=2..12 --vary window=64..4096 --fix proto=tcp --goal optimum --maximize throughput_gbps --minimize retransmits"
    assert_eq "$(runs)" "7 2080 --proto tcp"
}

t_each_wrong_answer_is_asked_again() {
    bench
    stand_in_doe
    # an unknown starter, a # past the list, a range backwards, one level,
    # a bad goal, a choice on a surface, a bad name, a bad yes, a column
    # the pilot did not find
    wizard "fiox" "99" "$CMD" "16..1" "4" "2,4" "" "" "3" "2" "1" "Net!" "net" "maybe" "" "" "x" "1" "" --
    out="$(cat wiz.out)"
    assert_contains "$out" "fiox: no starting experiment or saved probe is called that"
    assert_contains "$out" "99: a # from 1 to 7"
    assert_contains "$out" "--vary streams=16..1: LOW..HIGH, the low end first"
    assert_contains "$out" "--vary streams=4: one level"
    assert_contains "$out" "3: 1 (which settings matter) or 2 (the best settings)"
    assert_contains "$out" "--goal optimum fits a surface over numbers, and streams is a choice (2,4)"
    assert_contains "$out" "Net!: lower-case letters, digits"
    assert_contains "$out" "maybe: y or n"
    assert_contains "$out" "x: a # from 1 to 3, or a column the pilot found"
    assert_contains "$out" "wrote net.json"
    assert_contains "$out" "rc=0"
    assert_eq "$(cfg net.json '[(f["name"], f["levels"]) for f in c["factors"]]')" \
        '[["streams", ["2", "4"]], ["window", ["64", "4096"]]]'
}

t_ctrl_c_or_the_input_ending_writes_nothing() {
    bench
    stand_in_doe
    # Ctrl-C at the goal: nothing written, nothing run
    wizard "$CMD" "" "" "" "^C" --
    out="$(cat wiz.out)"
    assert_contains "$out" "stopped: nothing was written"
    assert_contains "$out" "rc=130"
    assert_eq "$(ls)" "wiz.out"
    assert_eq "$(runs)" ""
    # at the response, after the pilot: still nothing written
    wizard "${ANSWERS[@]:0:9}" "^C" --
    assert_contains "$(cat wiz.out)" "rc=130"
    [ ! -e net.json ] || fail "net.json was written"
    # the input ending at the name
    wizard "$CMD" "" "" "" "1" --
    out="$(cat wiz.out)"
    assert_contains "$out" "the input ended: nothing was written"
    assert_contains "$out" "rc=1"
    assert_eq "$(ls)" "wiz.out"
}

t_it_never_writes_over_a_file() {
    bench
    stand_in_doe
    echo keep > net.json
    echo keep > bench-screen.json
    wizard "$CMD" "" "" "" "1" "" "" "" "1" "" -- net
    out="$(cat wiz.out)"
    assert_contains "$out" "net.json is there already, and qd doe new never writes over a file"
    # the name offered steps past a file that is there
    assert_contains "$out" "[bench-screen-2]:"
    assert_contains "$out" "wrote bench-screen-2.json"
    assert_eq "$(cat net.json)" "keep"
    assert_eq "$(cat bench-screen.json)" "keep"
}

t_off_a_terminal_it_prints_the_line_and_writes_nothing() {
    bench
    stand_in_doe
    qd_rc doe new net --from "$CMD" --vary streams=1..16 \
        --vary window=64..4096 --maximize throughput_gbps < /dev/null > line 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(cat err)" "stdin is not one: nothing was asked, run or written"
    assert_eq "$(ls)" "err
line"
    assert_eq "$(runs)" ""
    # the line, run as it is, writes what the wizard writes for the answers
    eval "$(sed 's/^qd /qd_rc /' line)" > /dev/null 2>&1
    assert_status "$QD_RC" 0
    # the wizard, the response given as the line gives it
    mkdir w
    (cd w && wizard "$CMD" "" "" "" "1" "" "" -- net --maximize throughput_gbps)
    assert_not_contains "$(cat w/wiz.out)" "which to improve?"
    assert_eq "$(same_part net.json)" "$(same_part w/net.json)"
    # with nothing given, the line names what is still to give
    qd_rc doe new < /dev/null > line 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(cat err)" "the design's name (NAME); the command"
    assert_eq "$(cat line)" "qd doe init NAME --from 'COMMAND {name}' --vary name=LOW..HIGH --maximize COL"
    # a {name} with no range is given a guess, and said to be one
    qd_rc doe new net --from "$CMD" --vary streams=1..8 < /dev/null > line 2> err
    assert_contains "$(cat err)" "{window}'s range"
    assert_eq "$(cat line)" "qd doe init net --from 'bench {streams} {window}' --vary streams=1..8 --vary window=64..4096 --maximize COL"
}

t_answers_given_as_flags_are_not_asked() {
    bench
    stand_in_doe
    wizard "" "" "" "" -- net --from "$CMD" --vary streams=1..16 \
        --vary window=64..4096 --goal screen --maximize throughput_gbps
    out="$(cat wiz.out)"
    assert_not_contains "$out" "1. What do you want to measure?"
    assert_not_contains "$out" "2. What do you want to vary?"
    assert_not_contains "$out" "3. What do you want to learn?"
    assert_not_contains "$out" "which to improve?"
    assert_contains "$out" "wrote net.json"
    assert_contains "$out" "rc=0"
}

t_a_starting_experiment_is_qd_doe_init_kind() {
    stand_in_doe
    mkdir a b
    (cd a && wizard "tcp" "db08" --)
    out="$(cat a/wiz.out)"
    assert_contains "$out" "peer, a host running iperf3 -s:"
    assert_contains "$out" "wrote tcp-screen.json"
    assert_contains "$out" "qd doe init tcp --set peer=db08"
    (cd b && qd doe init tcp --set peer=db08 > /dev/null 2>&1)
    assert_eq "$(cat a/tcp-screen.json)" "$(cat b/tcp-screen.json)"
    # a starter's file there already: nothing written over
    (cd a && wizard "4" --)
    assert_contains "$(cat a/wiz.out)" "tcp-screen.json is there already"
    assert_eq "$(cat a/tcp-screen.json)" "$(cat b/tcp-screen.json)"
}

t_beginner_paths_point_at_it() {
    out="$(qd doe 2>&1)"
    assert_contains "$out" "qd doe new asks what to measure"
    assert_contains "$out" "* qd doe new"
    assert_contains "$(qd hints)" "qd doe new"
    assert_contains "$(qd --help)" "qd doe new|init"
    assert_contains "$(sed -n '/^## Designed experiments/,/^```bash/p' "$QD_DIR/docs/larger-jobs.md")" "Start with \`qd doe new\`"
}

# mutation: drop one answer from what goes to init --from, and the first
# case must fail
t_mutation_a_dropped_answer_fails() {
    mkdir -p "$TEST_TMPDIR/mut"
    cp -R "$QD_DIR/quarterdeck" "$QD_DIR/qd" "$TEST_TMPDIR/mut/"
    "$PY" - "$TEST_TMPDIR/mut/quarterdeck/doenew.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
cut = '''    for v in varies:
        argv += ["--vary", v]'''
if s.count(cut) != 1:
    sys.exit("the mutation no longer applies to doenew.py")
open(p, "w", encoding="utf-8").write(
    s.replace(cut, '''    for v in varies[:1]:
        argv += ["--vary", v]'''))
EOF
    if (QD_DIR="$TEST_TMPDIR/mut" t_at_a_terminal_it_writes_what_init_from_writes) > mut.out 2>&1; then
        fail "the mutant that drops an answer still passed"
    fi
}

run_test "at a terminal: what init --from writes"        t_at_a_terminal_it_writes_what_init_from_writes
run_test "a held setting, and --goal optimum"            t_a_held_setting_and_the_goal_optimum
run_test "each wrong answer is asked again"              t_each_wrong_answer_is_asked_again
run_test "Ctrl-C, or the input ending, writes nothing"   t_ctrl_c_or_the_input_ending_writes_nothing
run_test "it never writes over a file"                   t_it_never_writes_over_a_file
run_test "off a terminal: the line, nothing written"     t_off_a_terminal_it_prints_the_line_and_writes_nothing
run_test "answers given as flags are not asked"          t_answers_given_as_flags_are_not_asked
run_test "a starting experiment: qd doe init KIND"       t_a_starting_experiment_is_qd_doe_init_kind
run_test "qd doe, hints and the docs point at it"        t_beginner_paths_point_at_it
run_test "mutation: a dropped answer fails"              t_mutation_a_dropped_answer_fails
finish
