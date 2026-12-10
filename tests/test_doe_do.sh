#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd doe run on a design whose points run a `qd do` tool (QD-084): mx,
# iperf-orchestrator and netmesh measure across the whole fleet from this
# machine, so each point runs the tool once, here, with its {factor}s in
# the tool's arguments, and files what it left as `qd do` does.  The tools
# are stand-ins that write what the real ones write, where they write it;
# doe is the helper's stand_in_doe.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# mx, whose packets a second come out of its arguments: 1000 + 10 a byte
# of --size, 500 more with more than one --streams, for every host in
# --servers.  Each call is logged to $FAKE_BIN/mx-calls; MX_FAIL_SIZE makes
# a run at that size fail, as mx does when it cannot start.
fake_mx() {
    cat > "$FAKE_BIN/mx" <<'EOF'
#!/bin/bash
if [ "$1" = "--version" ]; then echo "mx 1.11.1"; exit 0; fi
verb="$1"; shift
reports=reports; out=-; servers=""; size=0; streams=1
echo "$verb $*" >> "$(dirname "$0")/mx-calls"
while [ $# -gt 0 ]; do
  case "$1" in
    --reports) reports="$2"; shift 2;;
    -o|--output) out="$2"; shift 2;;
    --servers) servers="$2"; shift 2;;
    --size) size="$2"; shift 2;;
    --streams) streams="$2"; shift 2;;
    *) shift;;
  esac
done
case "$verb" in
  run)
    if [ "$size" = "${MX_FAIL_SIZE:-}" ]; then
      echo "mx: cannot start: no agent on beta" >&2; exit 1
    fi
    mkdir -p "$reports"
    cp "$servers" "$(dirname "$0")/mx-servers"
    for h in $(awk '{print $1}' "$servers"); do
      pps=$(( 1000 + 10 * size + (streams > 1 ? 500 : 0) ))
      printf 'ts,host,dir,peer,pps\n1,%s,tx,x,%d\n' "$h" "$pps" \
        > "$reports/$h.csv"
    done
    echo "mx run -- size $size streams $streams";;
  export)
    body='{"!test": "mx_pps", "unit": "pps"}'
    for f in "$reports"/*.csv; do
      h=$(basename "$f" .csv); v=$(tail -1 "$f" | cut -d, -f5)
      body="$body
{\"test\": \"mx_pps\", \"target\": \"$h\", \"value\": $v}"
    done
    if [ "$out" = "-" ]; then echo "$body"; else echo "$body" > "$out"; fi;;
esac
EOF
    chmod +x "$FAKE_BIN/mx"
}

mx_config() {
    cat > mx.json <<'EOF'
{"metadata": {"name": "mx-pps",
              "qd_do": "mx run --servers {hosts} --size {size} --streams {streams}"},
 "factors": [{"name": "size", "levels": ["64", "1024"], "type": "continuous"},
             {"name": "streams", "levels": ["1", "4"], "type": "continuous"}],
 "responses": [{"name": "pps", "column": "mx_pps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
    printf 'alpha rack=r1\nbeta rack=r2\n' > servers.txt
}

mx_qd() { PATH="$FAKE_BIN:$PATH" qd_rc "$@"; }

t_each_point_runs_the_tool_once() {
    stand_in_doe
    fake_mx
    mx_config
    mx_qd doe run mx.json -s servers.txt > out 2> err
    assert_status "$QD_RC" 0
    # once a point, from here, with the point's levels in its arguments
    assert_eq "$(grep -c '^run ' "$FAKE_BIN/mx-calls")" "4"
    assert_contains "$(cat "$FAKE_BIN/mx-calls")" "--size 1024 --streams 4"
    assert_contains "$(cat "$FAKE_BIN/mx-calls")" "--size 64 --streams 1"
    # {hosts} is -s's hosts, as a file the tool reads: names only for mx
    assert_eq "$(cat "$FAKE_BIN/mx-servers")" "$(printf 'alpha\nbeta')"
    assert_contains "$(cat out)" "point 4/4"
    assert_contains "$(cat out)" "exit 0"
    assert_contains "$(cat out)" "2 tables"
    assert_contains "$(cat out)" "4 of 4 points measured"
    # stdout is qd's; what the tool printed went to stderr
    assert_not_contains "$(cat out)" "mx run -- size"
    assert_contains "$(cat err)" "mx run -- size"
    # what it left is filed as qd do files it: a run a point, every table
    # a capture, the design, the point and its factors on every row
    assert_eq "$(qd log | grep -c mx_pps)" "4"
    assert_contains "$(qd log latest)" "do"
    if has_batch; then
        # provost's dataset carries them as columns (batch --context-columns)
        ds="$(qd show mx-pps.reports --format csv)"
        assert_contains "$ds" "design,point,size,streams"
        assert_contains "$ds" "mx-pps,1,1024,4"
        assert_contains "$(qd show mx-pps.mx_export --format csv)" \
            "design,point,size,streams"
    else
        echo "  (this provost files one capture at a time: dataset columns not checked)"
    fi
    # and the run's own table shows the factors beside what the tool wrote
    assert_contains "$(qd show latest:reports --format csv | head -1)" \
        "ts,host,dir,peer,pps,size,streams"
    # a results-format table keeps the shape the viewer reads
    assert_eq "$(qd show latest:mx_export --format csv | head -1)" \
        "test,target,value"
    out="$(qd doe status mx-pps)"
    assert_contains "$out" "4 of 4 points measured"
    assert_contains "$out" "qd do    mx run --servers {hosts}"
    # measured points are not measured again
    mx_qd doe run mx.json -s servers.txt > out 2> /dev/null
    assert_contains "$(cat out)" "nothing left to run"
    assert_eq "$(grep -c '^run ' "$FAKE_BIN/mx-calls")" "4"
}

t_analyze_ranks_the_planted_factor() {
    stand_in_doe
    fake_mx
    mx_config
    mx_qd doe run mx.json -s servers.txt -q > /dev/null 2>&1
    out="$(qd doe analyze mx-pps)"
    assert_contains "$out" "mx_pps per point"
    # size moves it 9600, streams 500: size first, and inside the line
    assert_contains "$out" "big: size"
    assert_contains "$out" "size                  9600.0000"
    assert_contains "$out" "streams                500.0000"
    # a column of a table that is not results-format, by its own name
    assert_contains "$(qd doe analyze mx-pps -c pps)" "size                  9600.0000"
    # --per host: a group each host its tables name
    out="$(qd doe analyze mx-pps --per host)"
    assert_contains "$out" "host alpha"
    assert_contains "$out" "host beta"
    # the study table, a row a host and point
    out="$(qd compare --study mx-pps -c pps)"
    assert_contains "$out" "1  alpha  11740  1024        4  ok"
    assert_contains "$out" "1  beta   11740  1024        4  ok"
}

t_next_surface_and_optimize_run_its_tool() {
    stand_in_doe
    fake_mx
    mx_config
    mx_qd doe run mx.json -s servers.txt -q > /dev/null 2>&1
    mx_qd doe next mx-pps -c pps > out
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "measure them with mx-pps's tool"
    f="$(ls mx-pps-pps-*.json)"
    # the follow-up runs the screen's tool, never a command on each host
    meta="$("$PY" -c 'import json,sys; m=json.load(open(sys.argv[1]))["metadata"]; print(m.get("qd_do"), "qd_command" in m)' "$f")"
    assert_eq "$meta" "mx run --servers {hosts} --size {size} --streams {streams} False"
    : > "$FAKE_BIN/mx-calls"
    mx_qd doe run "$f" --like mx-pps -q > out 2> /dev/null
    assert_status "$QD_RC" 0
    n="$(grep -c '^run ' "$FAKE_BIN/mx-calls")"
    assert_contains "$(cat out)" "$n of $n points measured"
    # --like gave the tool the screen's hosts
    assert_eq "$(cat "$FAKE_BIN/mx-servers")" "$(printf 'alpha\nbeta')"
    name="${f%.json}"
    assert_contains "$(qd doe surface "$name" -c pps)" "qd doe surface -- $name: pps (mx_pps, maximise)"
    : > "$FAKE_BIN/mx-calls"
    mx_qd doe optimize mx-pps -c pps --budget 10 > out 2> err
    assert_contains "$(cat out)" "a run of mx a point from here, on 2 hosts in {hosts}"
    assert_contains "$(cat out)" "command    mx run --servers {hosts} --size"
    # every run the budget counts is one run of the tool
    assert_contains "$(cat out)" "10 of 10 runs made"
    assert_eq "$(grep -c '^run ' "$FAKE_BIN/mx-calls")" "10"
    assert_eq "$(cat "$FAKE_BIN/mx-servers")" "$(printf 'alpha\nbeta')"
    assert_contains "$(qd compare --study mx-pps -c pps)" "3 designs"
}

t_do_after_dashes_names_the_tool() {
    stand_in_doe
    fake_mx
    mx_config
    "$PY" - <<'EOF'
import json
c = json.load(open("mx.json"))
del c["metadata"]["qd_do"]
json.dump(c, open("plain.json", "w"))
EOF
    mx_qd doe run plain.json -s servers.txt --do -- \
        mx run --servers '{hosts}' --size '{size}' --streams '{streams}' \
        > out 2> /dev/null
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "4 of 4 points measured"
    assert_contains "$(qd doe status mx-pps)" \
        "qd do    mx run --servers {hosts} --size {size} --streams {streams}"
    # plan says how to run it, with no command after --
    assert_contains "$(qd doe plan mx.json)" "qd doe run mx.json -s hosts.txt"
    # a design run one way is not continued the other
    mx_qd doe run plain.json -s servers.txt -- 'echo {size} {streams}' \
        2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "runs a qd do tool once a point, from here"
    # nor on other hosts: a fleet-wide measurement is of its hosts
    echo alpha > one.txt
    mx_qd doe run mx.json -s one.txt --redo 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "ran its tool on other hosts (alpha, beta)"
}

t_a_missing_tool_is_refused_before_any_point() {
    stand_in_doe
    mx_config
    PATH="$(path_without mx matrix-orchestrator)" qd_rc doe run mx.json -s servers.txt > out 2> err
    assert_status "$QD_RC" 127
    assert_contains "$(cat err)" "cannot run mx, the design's tool: it is not installed here"
    assert_contains "$(cat err)" "pip install matrix-orchestrator"
    assert_not_contains "$(cat out)" "point"
    # nothing was filed, not even the design
    qd_rc doe status mx-pps 2> err
    assert_contains "$(cat err)" "no design 'mx-pps'"
    # a command that is no tool qd do knows, and not here either
    qd_rc doe run mx.json -s servers.txt --do -- \
        nosuch-tool --servers '{hosts}' -s '{size}' -n '{streams}' 2> err
    assert_status "$QD_RC" 127
    assert_contains "$(cat err)" "cannot run nosuch-tool, the design's tool: no such command here"
    assert_contains "$(cat err)" "the tools qd do knows: mx, iperf-orchestrator"
}

t_read_only_refuses_it() {
    stand_in_doe
    fake_mx
    mx_config
    mx_qd doe run mx.json -s servers.txt --read-only 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "read-only (--read-only, QD_READ_ONLY): qd do is refused"
    QD_READ_ONLY=1 mx_qd doe run mx.json -s servers.txt 2> err
    assert_status "$QD_RC" 2
    assert_no_file "$FAKE_BIN/mx-calls"
    qd_rc doe status mx-pps 2> err
    assert_contains "$(cat err)" "no design 'mx-pps'"
    # check runs nothing, so it is not refused
    QD_READ_ONLY=1 mx_qd doe check mx.json -s servers.txt > out
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "4 of 4 points to run, each one run of mx"
    assert_contains "$(cat out)" "on 2 hosts, in {hosts}"
    assert_no_file "$FAKE_BIN/mx-calls"
}

t_a_failed_point_is_run_again() {
    stand_in_doe
    fake_mx
    mx_config
    MX_FAIL_SIZE=1024 mx_qd doe run mx.json -s servers.txt > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(cat out)" "2 of 4 points measured"
    assert_contains "$(cat err)" "cannot start: no agent on beta"
    out="$(qd doe status mx-pps)"
    assert_contains "$out" "exit 1"
    # the same command again runs only the points not measured
    : > "$FAKE_BIN/mx-calls"
    mx_qd doe run mx.json -s servers.txt > out 2> /dev/null
    assert_status "$QD_RC" 0
    assert_eq "$(grep -c '^run ' "$FAKE_BIN/mx-calls")" "2"
    assert_eq "$(grep -c -- '--size 1024' "$FAKE_BIN/mx-calls")" "2"
    assert_contains "$(cat out)" "4 of 4 points measured"
}

t_a_dry_run_runs_and_files_nothing() {
    stand_in_doe
    fake_mx
    mx_config
    mx_qd doe run mx.json -s servers.txt --dry-run > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "would run mx run --servers"
    assert_contains "$(cat out)" "dry run: 4 of 4 points would be measured, a run of mx each on 2 hosts"
    assert_no_file "$FAKE_BIN/mx-calls"
    qd_rc doe status mx-pps 2> err
    assert_contains "$(cat err)" "no design 'mx-pps'"
}

t_what_it_takes_and_what_it_does_not() {
    stand_in_doe
    fake_mx
    mx_config
    # a tool that reads no host file is given no hosts
    mx_qd doe run mx.json -s servers.txt --do -- \
        mx run --size '{size}' --streams '{streams}' 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "gives its tool no hosts"
    mx_qd doe run mx.json -s servers.txt --blocks-by rack 2> err
    assert_contains "$(cat err)" "it takes no --blocks-by"
    qd_rc doe analyze mx-pps --do 2> err
    assert_contains "$(cat err)" "--do is how qd doe run and check measure"
    # a config naming both ways is asked which
    "$PY" - <<'EOF'
import json
c = json.load(open("mx.json"))
c["metadata"]["qd_command"] = "echo {size} {streams}"
json.dump(c, open("both.json", "w"))
EOF
    qd_rc doe run both.json -s servers.txt 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "names both metadata.qd_command"
    assert_no_file "$FAKE_BIN/mx-calls"
}

# iperf-orchestrator's mesh: a row a pair, its own status OK or FAILED; a
# failed pair's 0 is not a measurement
t_iperf_s_failed_pairs_are_left_out() {
    stand_in_doe
    cat > "$FAKE_BIN/iperf-orchestrator" <<'EOF'
#!/bin/bash
if [ "$1" = "--version" ]; then echo "iperf-orchestrator 2.5.0"; exit 0; fi
p=1; while [ $# -gt 0 ]; do [ "$1" = "-P" ] && p="$2"; shift; done
d=results/run-$p
mkdir -p "$d"
printf 'timestamp,source,target,status,mbps\n1,a,b,OK,%d\n1,b,a,FAILED,0\n' \
    $(( 9000 + 100 * p )) > "$d/iperf_results.csv"
ln -sfn "run-$p" results/latest
echo done
EOF
    chmod +x "$FAKE_BIN/iperf-orchestrator"
    cat > mesh.json <<'EOF'
{"metadata": {"name": "mesh", "qd_do": "iperf-orchestrator --servers {servers} run -P {streams}"},
 "factors": [{"name": "streams", "levels": ["1", "8"], "type": "continuous"}],
 "fixed_factors": {"servers": "s.txt"},
 "responses": [{"name": "mbps", "column": "mbps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
    PATH="$FAKE_BIN:$PATH" qd_rc doe run mesh.json > out 2> /dev/null
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "2 of 2 points measured"
    out="$(qd doe analyze mesh)"
    # the OK pair alone: 9100 and 9800, never a median with the 0
    assert_contains "$out" "9100"
    assert_contains "$out" "9800"
    assert_contains "$(qd show latest:iperf_results --format csv)" \
        "timestamp,source,target,status,mbps,streams"
}

run_test "each point runs the tool once, from here"   t_each_point_runs_the_tool_once
run_test "analyze ranks the planted factor"           t_analyze_ranks_the_planted_factor
run_test "next, surface and optimize run its tool"    t_next_surface_and_optimize_run_its_tool
run_test "--do -- TOOL names the tool"                t_do_after_dashes_names_the_tool
run_test "a missing tool is refused before any point" t_a_missing_tool_is_refused_before_any_point
run_test "--read-only refuses it"                     t_read_only_refuses_it
run_test "a failed point is run again"                t_a_failed_point_is_run_again
run_test "a dry run runs and files nothing"           t_a_dry_run_runs_and_files_nothing
run_test "what it takes and what it does not"         t_what_it_takes_and_what_it_does_not
run_test "iperf's failed pairs are left out"          t_iperf_s_failed_pairs_are_left_out
finish
