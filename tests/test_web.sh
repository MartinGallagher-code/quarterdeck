#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# qd web: the JSON API the page is drawn from, against a real server on
# loopback.  The page itself does no arithmetic, so checking the API checks
# every figure it shows; app.js is syntax-checked when node is here.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"
# seed's runs are filed once and copied into each case that starts from them
use_fixtures

start_web() {
    # The interpreter itself goes in the background, not the qd function:
    # $! of a backgrounded function is a subshell, and killing that leaves
    # the server running after the case.  18100 to 18119 are this suite's
    # (test_xstore.sh says why).  Extra arguments go to qd web.  WEB_MAIN,
    # if set, is run in place of ./qd (a driver that plants a fault).
    "$PY" "${WEB_MAIN:-$QD_DIR/qd}" web -n -q --port 18100 "$@" > web.out 2> web.err &
    echo $! > web.pid
    LINK=""
    for _ in $(seq 1 50); do
        LINK="$(sed -n 's/^qd web: \(https\{0,1\}:[^ ]*\).*/\1/p' web.err | tail -1)"
        [ -n "$LINK" ] && break
        sleep 0.1
    done
    [ -n "$LINK" ] || { cat web.err; fail "the server did not start"; }
    # URL is the server's address; LINK is what was printed, which carries
    # ?token= when the server made its own token
    URL="${LINK%%\?*}"
    TOKEN=""
    case "$LINK" in *"?token="*) TOKEN="${LINK#*\?token=}" ;; esac
    export URL LINK TOKEN
}

stop_web() {
    kill "$(cat web.pid)" 2> /dev/null
    wait "$(cat web.pid)" 2> /dev/null || true
}

# req PATH [HEADER:VALUE...]: the status, the Location and Set-Cookie
# headers when there are any, then the body, from $URL (0.0.0.0 reached as
# 127.0.0.1), never following a redirect.  https is verified against
# $QD_TEST_CA.
req() {
    "$PY" "$QD_DIR/tests/web_req.py" "$URL" "$@"
}

get() {
    "$PY" - "$URL" "$1" <<'EOF'
import json, sys, urllib.request, urllib.error
base, path = sys.argv[1], sys.argv[2]
try:
    with urllib.request.urlopen(base.rstrip("/") + path) as r:
        status, body = r.status, r.read()
except urllib.error.HTTPError as e:
    status, body = e.code, e.read()
# bytes, not text: under LANG=C a 3.6 stdout is ASCII, and the page has
# characters that are not
sys.stdout.buffer.write(b"%d\n" % status + body + b"\n")
EOF
}

seed() {
    install_fake_ssh
    for h in a b c d e; do fake_host "$h"; done
    for h in a b c d; do echo "0.5" > "$FAKE_ROOT/$h/load"; done
    echo "9.0" > "$FAKE_ROOT/e/load"
    printf 'a rack=r1\nb rack=r1\nc rack=r2\nd rack=r2\ne rack=r2\n' > hosts.txt
    qdf run -s hosts.txt -q -- cat load > /dev/null || true
    echo "0.6" > "$FAKE_ROOT/a/load"
    qdf run -s hosts.txt -q -- cat load > /dev/null || true
}

t_entries_rows_and_filters() {
    fixture seed seed
    start_web
    out="$(get /api/entries)"
    assert_contains "$out" "200"
    assert_contains "$out" '"kind": "run"'
    out="$(get '/api/rows?e=latest&where=A>1&sort=-A')"
    assert_contains "$out" '"matched": 1'
    assert_contains "$out" '"e"'
    out="$(get '/api/rows?e=latest&where=nosuch>1')"
    assert_contains "$out" "400"
    assert_contains "$out" "no column"
}

t_entries_carry_the_operator() {
    install_fake_ssh
    fake_host a
    echo 0.5 > "$FAKE_ROOT/a/load"
    QD_OPERATOR=ann qdf run -s a -q -- cat load > /dev/null
    start_web
    out="$(get /api/entries)"
    assert_contains "$out" '"operator": "ann@'
    assert_contains "$(get '/api/entry?e=latest')" "by        ann@"
}

t_column_figures_match_the_cli() {
    fixture seed seed
    start_web
    out="$(get '/api/column?e=latest&c=A')"
    assert_contains "$out" '"median": 0.5'
    assert_contains "$out" '"outliers"'
    assert_contains "$out" '"e", 9.0'
    cli="$(qd stats latest A)"
    assert_contains "$cli" "median 0.5"
    # the page's counts and shares are the engine's, not worked out there
    out="$(get '/api/column?e=latest&c=status')"
    assert_contains "$out" '"agree": 5'
    assert_contains "$out" '"disagree": 0'
    assert_contains "$out" '"e"], 5, 100.0]'
    out="$(get '/api/trend?e=latest&c=A&over=')"
    assert_contains "$out" '"summary": {"n": 1, "first": 9.0, "last": 9.0, "min": 9.0, "max": 9.0}'
    assert_contains "$(get '/api/diff?b=latest')" '"both": 5'
}

# the unit is the scale the figures are on: 512M beside 2G are bytes
t_column_unit_is_the_figures_scale() {
    printf 'host,mem,lat\na,512M,900ms\nb,2G,1.2s\n' > u.csv
    qd import u.csv > /dev/null
    start_web
    out="$(get '/api/column?e=latest&c=mem')"
    assert_contains "$out" '"unit": "B"'
    assert_contains "$out" '"max": 2147483648'
    assert_contains "$(get '/api/column?e=latest&c=lat')" '"unit": "s"'
    assert_contains "$(qd stats latest mem)" "max 2147483648  (B)"
}

t_a_missing_parameter_and_a_fault_are_answered() {
    # QD-095: /api/column and /api/trend with no c= raised AttributeError,
    # and the page got no answer at all
    fixture seed seed
    start_web
    local ep out
    for ep in column trend; do
        out="$(get "/api/$ep?e=latest")"
        assert_contains "$out" "400"
        assert_contains "$out" "the request names no column (c=)"
    done
    stop_web
    # a fault of qd's own: a 500 the page can show, the traceback kept
    # where qd web runs, and the server still serving
    cat > faulty.py <<EOF
import sys
sys.path.insert(0, "$QD_DIR")
from quarterdeck import web
def column(self, q):
    raise RuntimeError("planted")
web.Api.column = column
from quarterdeck.cli import main
sys.exit(main())
EOF
    WEB_MAIN=faulty.py start_web
    out="$(get "/api/column?e=latest&c=A")"
    assert_contains "$out" "500"
    assert_contains "$out" "qd web failed on this request (RuntimeError: planted)"
    assert_contains "$(cat web.err)" "/api/column failed:"
    assert_contains "$(cat web.err)" "Traceback"
    out="$(get /api/entries)"
    assert_contains "$out" "200"
    stop_web
}

t_group_pivot_trend() {
    fixture seed seed
    start_web
    out="$(get '/api/group?e=latest&by=rack')"
    assert_contains "$out" '"A_mean"'
    assert_contains "$out" '"r2", "3"'
    out="$(get '/api/pivot?e=latest&rows=rack&cols=status')"
    assert_contains "$out" '"rack", "ok"'
    out="$(get '/api/trend?e=latest&c=A&over=')"
    assert_contains "$out" '"over": null'
    assert_contains "$out" '"group": "e"'
}

t_diff_defaults_to_the_last_same_run() {
    fixture seed seed
    start_web
    out="$(get '/api/diff?b=latest')"
    assert_contains "$out" '"changed_total": 1'
    assert_contains "$out" '"key": ["a"]'
    out="$(get '/api/diff?b=latest~1')"
    assert_contains "$out" "400"
    assert_contains "$out" "nothing earlier"
    # both sides named with their table, as the page's Diff tab sends them
    # once an entry is picked to compare against (QD-092)
    out="$(get '/api/diff?a=latest~1:data&b=latest:data')"
    assert_contains "$out" '"changed_total": 1'
    assert_not_contains "$out" "no run or dataset"
    out="$(get '/api/diff?b=latest:data')"
    assert_contains "$out" '"changed_total": 1'
}

t_compare_is_the_terminal_s() {
    fixture seed seed
    start_web
    # host a moved 0.5 -> 0.6 between the two runs: past 5%, a change
    out="$(get '/api/compare?e=latest&c=A')"
    assert_contains "$out" '"label": "R2"'
    assert_contains "$out" '"changed": 1'
    assert_contains "$out" '"keys_total": 5'
    assert_contains "$out" "R2 drift +20.0%"
    assert_contains "$(qd compare latest -c A)" "R2 drift +20.0%"
    # every key on request, the runs' own figures beside them
    out="$(get '/api/compare?e=latest&c=A&changed=0')"
    assert_contains "$out" '"key": ["e"]'
    assert_contains "$out" '"median": 0.5'
    # no column: the medians of every numeric column the runs share
    out="$(get '/api/compare?e=latest')"
    assert_contains "$out" '"numeric": ["A"]'
    assert_contains "$out" '"column": "A", "medians"'
    out="$(get '/api/compare?e=latest&c=nosuch')"
    assert_contains "$out" "400"
}

# a qualified baseline and peer groups: the page gets the terminal's figures
t_compare_against_a_qualified_baseline() {
    imp() {
        printf 'host,sku,v\na,x,%s\nb,x,%s\nc,y,200\nd,y,200\n' "$1" "$1" \
            > q.csv
        qd import q.csv --name q > /dev/null
    }
    qd peers define sku --by sku > /dev/null
    for v in 100.0 100.2 99.9 100.1 99.8; do imp "$v"; done
    QD_OPERATOR=tester qd baseline set good q --last 5 --peers sku -c v \
        > /dev/null
    for v in 97.0 97.2 96.9 97.1 96.8; do imp "$v"; done
    start_web
    out="$(get '/api/compare?e=latest&last=5&baseline=good&c=v')"
    assert_contains "$out" '"name": "good"'
    assert_contains "$out" '"operator": "tester"'
    assert_contains "$out" '"verdict": "significant"'
    assert_contains "$out" '"p_text": "0.0079"'
    assert_contains "$out" '"p_holm_text": "0.016"'
    assert_contains "$out" '"effect_text": "-1.00"'
    assert_contains "$out" '"verdict": "not significant"'
    # the same figures the terminal prints
    term="$(qd compare q --last 5 --baseline good -c v --format csv)" || true
    assert_contains "$term" "v,x,5,100,0.1,5,97,-3.0,-1.00,0.0079,0.016,significant"
    # run against run, with each peer group's median per run
    out="$(get '/api/compare?e=latest&last=2&c=v&peers=sku')"
    assert_contains "$out" '"peer_groups": ["sku"]'
    assert_contains "$out" '"baselines": ["good"]'
    assert_contains "$out" '"peer": "x", "medians": [97.1, 96.8]'
    out="$(get '/api/compare?e=latest&last=2&c=v&peers=nosuch')"
    assert_contains "$out" "400"
    assert_contains "$out" "no peer group"
}

t_join_is_the_terminal_s() {
    fixture seed seed
    # telemetry for the latest run's hosts, inside each one's window, kept
    # in the store as qd import --telemetry keeps it
    qd show ds:qd.hosts --format csv > hosts.csv
    "$PY" - <<'PYEOF'
import csv
rows = [r for r in csv.DictReader(open("hosts.csv"))]
last = rows[-1]["run"]
out = ["_time,host,metric,value"]
for r in rows:
    if r["run"] == last:
        t, d = float(r["ts"]), float(r["duration_s"])
        out.append("%.3f,%s,temp_c,%d" % (t + d / 2, r["host"],
                                          40 + ord(r["host"]) - ord("a")))
open("tel.csv", "w").write("\n".join(out) + "\n")
PYEOF
    qd import tel.csv --telemetry > /dev/null
    start_web
    out="$(get '/api/join?e=latest~1&tel=latest&agg=max,count')"
    assert_contains "$out" "200"
    assert_contains "$out" '"with": 5'
    assert_contains "$out" '"figures": ["window_from", "window_to", "telemetry_host", "temp_c_max", "temp_c_count"]'
    assert_contains "$out" '["e", "r2", "ok"'
    # the same figures the terminal prints
    qd join latest~1 latest --agg max,count --format csv > cli.csv
    assert_contains "$(grep '^e,' cli.csv)" ",e,44,1"
    assert_contains "$out" '"e", "44", "1"'
    # where= reads the telemetry's columns: the hot one alone
    out="$(get '/api/join?e=latest~1&tel=latest&where=temp_c_max>43')"
    assert_contains "$out" '"matched": 1'
    out="$(get '/api/join?e=latest~1')"
    assert_contains "$out" "400"
    assert_contains "$out" "tel=REF names the telemetry"
    # a file beside the server is never read as telemetry: a name is a
    # run's (tel.csv is the import's) or nothing
    cp tel.csv other.csv
    out="$(get '/api/join?e=latest~1&tel=other.csv')"
    assert_contains "$out" "400"
    assert_contains "$out" "no run or dataset"
}

t_campaigns_and_designs_are_listed() {
    install_fake_ssh
    for h in a b c d; do fake_host "$h"; done
    printf 'a rack=r1\nb rack=r1\nc rack=r2\nd rack=r2\n' > hosts.txt
    stand_in_doe
    cat > bench.json <<'EOF'
{"metadata": {"name": "Stream test"},
 "factors": [{"name": "streams", "levels": ["1", "4"], "type": "continuous"}],
 "responses": [{"name": "mbps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
    # shellcheck disable=SC2016  # expanded on the far side, not here
    qdf doe run bench.json -s hosts.txt -q -- \
        'echo "mbps: $(( 900 + 100 * {streams} ))"' > /dev/null
    start_web
    out="$(get /api/groups)"
    assert_contains "$out" '"kind": "design"'
    assert_contains "$out" '"name": "stream-test"'
    assert_contains "$out" "2 of 2 points measured"
    # the design's points compared: its factors on each run
    out="$(get '/api/compare?group=stream-test&c=mbps')"
    assert_contains "$out" '"factors": "streams=4"'
    assert_contains "$out" "R2 drift"
    # a factor is what the point was, not what it measured
    out="$(get '/api/compare?group=stream-test')"
    assert_contains "$out" '"numeric": ["mbps"]'
    out="$(get /api/entries)"
    assert_contains "$out" '"group": "stream-test"'
}

# a design's charts: every figure from doe.effects, exactly (QD-068)
design_json() {
    "$PY" -c 'import json, sys
d = json.loads(sys.stdin.read().split("\n", 1)[1])
print(eval(sys.argv[1], {"d": d}))' "$1"
}

design_config() {
    cat > bench.json <<'EOF'
{"metadata": {"name": "Stream test"},
 "factors": [{"name": "streams", "levels": ["1", "4"], "type": "continuous"},
             {"name": "window", "levels": ["64", "1024"], "type": "continuous"}],
 "responses": [{"name": "mbps", "optimize": "maximize"}],
 "settings": {"operation": "full_factorial", "block_count": 1}}
EOF
}

t_a_designs_charts() {
    install_fake_ssh
    for h in a b c; do fake_host "$h"; done
    printf 'a\nb\nc\n' > hosts.txt
    for h in a b; do echo 0 > "$FAKE_ROOT/$h/bonus"; done
    echo 30 > "$FAKE_ROOT/c/bonus"
    stand_in_doe
    design_config
    # 1000 everywhere but 4 streams with the big window, which is 1300:
    # main effects of 150 each, and an interaction of 150.  Host c says 30
    # more (the median over the hosts is a's and b's), and cost is a
    # column the factors do not move.
    # shellcheck disable=SC2016  # expanded on the far side, not here
    qdf doe run bench.json -s hosts.txt -q -- \
        'echo "mbps: $(( 1000 + 300 * ({streams} > 1) * ({window} > 64) + $(cat bonus) ))"; echo "cost: 7"' > /dev/null
    start_web
    out="$(get '/api/design?name=stream-test')"
    assert_contains "$out" "200"
    # the config's response by default, and the columns there are
    assert_eq "$(echo "$out" | design_json 'd["column"], d["columns"]')" "('mbps', ['mbps', 'cost'])"
    assert_eq "$(echo "$out" | design_json 'd["measured"], d["total"]')" "(4, 4)"
    assert_eq "$(echo "$out" | design_json '[(m["factor"], [(c["level"], c["mean"], c["n"]) for c in m["levels"]], m["effect"]) for m in d["main"]]')" \
        "[('streams', [('1', 1000.0, 2), ('4', 1150.0, 2)], 150.0), ('window', [('64', 1000.0, 2), ('1024', 1150.0, 2)], 150.0)]"
    assert_eq "$(echo "$out" | design_json '[[(c["mean"], c["n"]) for c in r] for r in d["interactions"][0]["cells"]]')" \
        "[[(1000.0, 1), (1000.0, 1)], [(1000.0, 1), (1300.0, 1)]]"
    assert_eq "$(echo "$out" | design_json '[(p["term"], p["kind"], p["size"]) for p in d["pareto"]]')" \
        "[('streams', 'main', 150.0), ('window', 'main', 150.0), ('streams x window', 'interaction', 150.0)]"
    # another figure over the hosts: the max is host c's
    out="$(get '/api/design?name=stream-test&c=mbps&agg=max')"
    assert_eq "$(echo "$out" | design_json '[c["mean"] for c in d["main"][0]["levels"]]')" "[1030.0, 1180.0]"
    out="$(get '/api/design?name=stream-test&c=cost')"
    assert_eq "$(echo "$out" | design_json 'd["pareto"][0]["size"]')" "0.0"
    # no report kept yet; once one is, the page links it, from qd's cache
    assert_eq "$(get '/api/design?name=stream-test' | design_json 'd["report"]')" "None"
    qd doe analyze stream-test -c mbps --report > /dev/null
    out="$(get '/api/design?name=stream-test')"
    url="$(echo "$out" | design_json 'd["report"]["url"]')"
    case "$url" in /doe/*/stream-test/mbps/report.html) ;; *) fail "report url: $url" ;; esac
    out="$(get "$url")"
    assert_contains "$out" "200"
    assert_contains "$out" "DOE report: mbps"
    # its own page, in a sandbox; and only the cache's reports and plots
    out="$("$PY" -c 'import sys, urllib.request
print(urllib.request.urlopen(sys.argv[1]).headers.get("Content-Security-Policy"))' "$URL$url")"
    assert_eq "$out" "sandbox allow-scripts"
    assert_contains "$(get "${url%/report.html}/results/run_1.json")" "404"
    assert_contains "$(get "${url%/report.html}/../../../../../../etc/passwd")" "404"
    out="$(get '/api/design?name=nope')"
    assert_contains "$out" "400"
    assert_contains "$out" "no design 'nope'"
}

# a point not measured is left out of every mean, never drawn as zero
t_a_designs_blank_points() {
    install_fake_ssh
    for h in a b; do fake_host "$h"; done
    printf 'a\nb\n' > hosts.txt
    stand_in_doe
    design_config
    # shellcheck disable=SC2016  # expanded on the far side, not here
    qdf doe run bench.json -s hosts.txt -q -- \
        'echo "cost: 1"; [ {streams}{window} = 41024 ] || echo "mbps: $(( 1000 + 100 * ({streams} > 1) ))"' > /dev/null
    start_web
    out="$(get '/api/design?name=stream-test&c=mbps')"
    assert_eq "$(echo "$out" | design_json 'd["measured"], d["total"]')" "(3, 4)"
    assert_eq "$(echo "$out" | design_json '[(c["level"], c["mean"], c["n"]) for c in d["main"][0]["levels"]]')" \
        "[('1', 1000.0, 2), ('4', 1100.0, 1)]"
    assert_eq "$(echo "$out" | design_json '[(c["mean"], c["n"]) for c in d["interactions"][0]["cells"][1]]')" \
        "[(1000.0, 1), (None, 0)]"
    # an interaction with a cell not measured has no effect to rank
    assert_eq "$(echo "$out" | design_json 'd["interactions"][0]["effect"], [p["term"] for p in d["pareto"]]')" \
        "(None, ['streams', 'window'])"
    assert_eq "$(echo "$out" | design_json '[p["value"] for p in d["points"] if p["levels"] == {"streams": "4", "window": "1024"}]')" "[None]"
}

# a response surface design's page: doe's fit, its stationary point and
# optimum, and the contours of doe's model on the engine's grid -- every
# figure /api/surface's (QD-071)
t_a_designs_surface() {
    stand_in_doe
    surface_design "iodepth=24,numjobs=6"
    design_config
    # shellcheck disable=SC2016  # expanded on the far side, not here
    qdf doe run bench.json -s hosts.txt -q -- 'echo "mbps: $(( 100 * {streams} ))"' > /dev/null
    start_web
    out="$(get '/api/design?name=ccd')"
    assert_eq "$(echo "$out" | design_json 'd["surface"]')" \
        "{'operation': 'central_composite', 'fit': True, 'numeric': ['iodepth', 'numjobs']}"
    assert_eq "$(get '/api/design?name=stream-test' | design_json 'd["surface"]["fit"]')" "False"
    # the follow-up's own response by default
    out="$(get '/api/surface?name=ccd')"
    assert_contains "$out" "200"
    assert_eq "$(echo "$out" | design_json 'd["response"], d["column"], d["measured"], d["total"]')" \
        "('read_iops', 'jobs.0.read.iops', 16, 16)"
    assert_eq "$(echo "$out" | design_json 'd["stationary"]["kind"], d["stationary"]["inside"], d["verdict"]["where"]')" \
        "('maximum', True, 'inside')"
    assert_eq "$(echo "$out" | design_json 'abs(float(d["stationary"]["settings"]["iodepth"]) - 24) < 1')" "True"
    # one pair, its grid, levels, lines and bands the engine's
    assert_eq "$(echo "$out" | design_json '[(p["a"], p["b"], len(p["x"]), len(p["z"]), len(p["bands"])) for p in d["pairs"]]')" \
        "[('iodepth', 'numjobs', 25, 25, 25)]"
    assert_eq "$(echo "$out" | design_json 'all(l["segments"] for l in d["pairs"][0]["lines"])')" "True"
    # the column the page picked, or a response by name
    out="$(get '/api/surface?name=ccd&c=jobs.0.read.clat_ns.mean')"
    assert_eq "$(echo "$out" | design_json 'd["response"], d["optimize"], d["stationary"]["kind"]')" \
        "('read_lat_mean', 'minimize', 'minimum')"
    # two levels a factor: no quadratic and no stationary point; the
    # contours are of doe's plane
    out="$(get '/api/surface?name=stream-test&c=mbps')"
    assert_eq "$(echo "$out" | design_json 'd["stationary"], d["verdict"]["where"], d["model"]["kind"], len(d["pairs"])')" \
        "(None, 'none', 'linear', 1)"
    out="$(get '/api/surface?name=nope')"
    assert_contains "$out" "400"
    assert_contains "$out" "no design 'nope'"
}

# QD-085: the stand-in drives study (test_doe_drives.sh's, from the
# helper's drives_fleet), but h2's second drive is a model of its own, an
# ST8000, whose every call fails: a group with nothing measured beside
# three that measured every point
drives_design() {
    stand_in_doe
    drives_fleet
    cat > hosts.txt <<'EOF'
h1 drives=/srv/nvme0/qd-fio.dat,/srv/sata0/qd-fio.dat drive_model=PM9A3,ST4000 rack=r1
h2 drives=/srv/nvme0/qd-fio.dat,/srv/sata1/qd-fio.dat drive_model=PM9A3,ST8000 rack=r1
EOF
    qd doe init fio-drives > /dev/null
    FIO_FAIL_FILE=sata1 qdf_rc doe run fio-drives-screen.json -s hosts.txt -q > run.out 2>&1
}

# a key of the JSON qd web answers at PATH, as JSON (sorted keys)
web_api() {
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

# every group under every per the page offers: the design's figures in
# qd web against `qd doe analyze --per P --group G` in the terminal, a
# point at a time, each written as the terminal writes it.  Prints a line
# a group: per, group, how many points it measured.
per_group_figures() {
    "$PY" - "$URL" "$QD_DIR" <<'EOF'
import json, os, re, subprocess, sys, urllib.request, urllib.error
try:
    from urllib.parse import quote
except ImportError:
    from urllib import quote
url, qd_dir = sys.argv[1:3]
sys.path.insert(0, qd_dir)
from quarterdeck.stats import fmt_num

def get(path):
    try:
        with urllib.request.urlopen(url.rstrip("/") + path) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        sys.exit("%s: %d %s" % (path, e.code, e.read().decode("utf-8")))

def cli(args):
    p = subprocess.Popen([sys.executable, os.path.join(qd_dir, "qd"), "doe",
                          "analyze", "fio-drives-screen", "-c", "read_iops"]
                         + args, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, universal_newlines=True)
    out, err = p.communicate()
    return p.returncode, out, err

base = "/api/design?name=fio-drives-screen&c=jobs.0.read.iops"
for per in get(base)["pers"]:
    d = get(base + "&per=" + per)
    gs = [g for g, _ in d["groups"]] or [None]
    for g in gs:
        args = ["--per", per] + (["--group", g] if g is not None else [])
        w = get(base + "&per=" + per +
                ("&group=" + quote(g) if g is not None else ""))
        if (w["per"], w["group"]) != (per, g):
            sys.exit("asked for %s %s, given %s %s"
                     % (per, g, w["per"], w["group"]))
        web = dict((str(p["point"]), fmt_num(p["value"]))
                   for p in w["points"])
        rc, out, err = cli(args)
        if rc == 0:
            # the table: point, factors, samples, the value
            term = {}
            for ln in out.split("\n\n")[0].splitlines():
                m = re.match(r"^\s+(\d+)\s.*\s\d+\s+(\S+)$", ln)
                if m:
                    term[m.group(1)] = m.group(2)
            if not term or web != term:
                sys.exit("%s %s: web %s, terminal %s" % (per, g, web, term))
        elif "only 0 of the design's 8 points have a jobs.0.read.iops" \
                not in err or any(web.values()) or w["measured"]:
            sys.exit("%s %s: the terminal said %r; web %s" % (per, g, err,
                                                              web))
        print("%s %s %d" % (per, g, w["measured"]))
EOF
}

t_a_designs_charts_per_group() {
    fixture drives drives_design
    start_web
    p='/api/design?name=fio-drives-screen&c=jobs.0.read.iops'
    # by default as the terminal: per drive model, the first of them
    assert_eq "$(web_api "$p" '[d["per"], d["group"], d["default_per"], d["pers"], d["members"]]')" \
        '["model", "PM9A3", "model", ["model", "drive", "host", "fleet"], ["h1:/srv/nvme0/qd-fio.dat", "h2:/srv/nvme0/qd-fio.dat"]]'
    assert_eq "$(web_api "$p" '[g for g, _ in d["groups"]]')" '["PM9A3", "ST4000", "ST8000"]'
    # with no -c the page opens on the first response, found by the
    # column it reads (read_iops: jobs.0.read.iops), not on the first
    # numeric column fio wrote (jobs.0.groupid)
    assert_eq "$(web_api '/api/design?name=fio-drives-screen' 'd["column"]')" '"jobs.0.read.iops"'
    # every group of every per, in the order first run (a drive slot at
    # a time): the same figures as the terminal's
    out="$(per_group_figures)" || fail "$out"
    assert_eq "$out" "model PM9A3 8
model ST4000 8
model ST8000 0
drive h1:/srv/nvme0/qd-fio.dat 8
drive h2:/srv/nvme0/qd-fio.dat 8
drive h1:/srv/sata0/qd-fio.dat 8
drive h2:/srv/sata1/qd-fio.dat 0
host h1 8
host h2 8
fleet None 8"
    # each model its own big factor, as `qd doe analyze` ranks them; the
    # fleet pooled, the median a point is an NVMe drive's, and the
    # ST4000's numjobs is lost -- what the picker is for
    big='[m["factor"] for m in d["main"] if m["size"]]'
    assert_eq "$(web_api "$p&per=model&group=PM9A3" "$big")" '["iodepth"]'
    assert_eq "$(web_api "$p&per=model&group=ST4000" "$big")" '["numjobs"]'
    assert_eq "$(web_api "$p&per=fleet" "$big")" '["iodepth"]'
    # the points table follows the picker: the group's drives that
    # answered of those the point ran on
    ok='sorted(set(r[5] for r in d["status"]["rows"]))'
    assert_eq "$(web_api "$p&per=model&group=PM9A3" "$ok")" '["2/2"]'
    assert_eq "$(web_api "$p&per=model&group=ST8000" "[$ok, d['status']['done']]")" '[["0/1"], 0]'
    assert_eq "$(web_api "$p&per=drive&group=h1:/srv/sata0/qd-fio.dat" "$ok")" '["1/1"]'
    assert_eq "$(web_api "$p&per=fleet" "[$ok, d['status']['done'], d['group']]")" '[["3/4"], 8, null]'
    # the surface of one group, as the design's page asks for it
    assert_eq "$(web_api "/api/surface?name=fio-drives-screen&c=jobs.0.read.iops&per=model&group=ST4000" '[d["measured"], d["group"], d["per"]]')" \
        '[8, "ST4000", "model"]'
    # what is not there is said, as the terminal says it
    assert_eq "$(web_api "$p&per=model&group=nope" '[d["status"], d["error"]]')" \
        "[400, \"fio-drives-screen has no model 'nope': its models are PM9A3, ST4000, ST8000\"]"
    assert_eq "$(web_api "$p&per=rack" 'd["status"]')" '400'
    assert_eq "$(web_api "$p&per=fleet&group=PM9A3" 'd["status"]')" '400'
}

# a group that measured nothing is blank everywhere, never zero
t_a_group_with_nothing_measured_is_blank() {
    fixture drives drives_design
    qd_rc doe analyze fio-drives-screen -c read_iops --group ST8000 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "only 0 of the design's 8 points have a jobs.0.read.iops to analyse for model ST8000"
    start_web
    p='/api/design?name=fio-drives-screen&c=jobs.0.read.iops&per=model&group=ST8000'
    assert_eq "$(web_api "$p" '[d["measured"], d["total"], sorted(set(x["value"] for x in d["points"]))]')" '[0, 8, [null]]'
    assert_eq "$(web_api "$p" '[sorted(set(c["mean"] for m in d["main"] for c in m["levels"])), d["pareto"]]')" '[[null], []]'
    assert_eq "$(web_api "$p" 'sorted(set(c["mean"] for x in d["interactions"] for r in x["cells"] for c in r))')" '[null]'
    # the study's rows of it: there, unmeasured; the chart draws none
    s='/api/study?study=fio-drives-screen&c=read_iops&per=model&group=ST8000'
    assert_eq "$(web_api "$s" '[d["total"], sorted(set(r[d["columns"].index("read_iops")] for r in d["rows"]))]')" '[8, [""]]'
    assert_eq "$(web_api "$s" '[d["chart"]["unmeasured"], sorted(set(m[2] for x in d["chart"]["series"] for m in x["levels"]))]')" '[8, [null]]'
}

# the study's rows (QD-070) per group: what `qd compare --study --per
# --group` prints, in the same order
t_a_studys_rows_per_group() {
    fixture drives drives_design
    start_web
    s='/api/study?study=fio-drives-screen&c=read_iops'
    # every row by default, as the terminal: a run and a drive each, the
    # drive and its model as columns
    assert_eq "$(web_api "$s" '[d["per"], d["group"], d["pers"], d["total"], d["drives"]]')" \
        '["fleet", null, ["model", "drive", "host", "fleet"], 32, true]'
    assert_eq "$(web_api "$s" 'd["columns"][:6]')" '["design", "point", "host", "drive", "drive_model", "read_iops"]'
    for pg in "model PM9A3" "model ST4000" "drive h2:/srv/sata1/qd-fio.dat" "host h1"; do
        read -r per group <<< "$pg"
        qd compare --study fio-drives-screen -c read_iops --per "$per" --group "$group" --format csv | sed 1d > cli.csv
        web_api "$s&per=$per&group=$group" '"\n".join(",".join(r) for r in d["rows"])' | "$PY" -c 'import json,sys; print(json.loads(sys.stdin.read()))' > web.csv
        [ -s cli.csv ] || fail "no rows for $pg"
        assert_eq "$(cat web.csv)" "$(cat cli.csv)"
    done
    assert_eq "$(wc -l < cli.csv | tr -d ' ')" "16"
    # the chart is of the group's rows: PM9A3's medians at each bs, both
    # drives at every point
    assert_eq "$(web_api "$s&per=model&group=PM9A3&factor=iodepth" '[[m[1], m[2], m[3]] for m in d["chart"]["series"][0]["levels"]]')" \
        '[["1", 20050.0, 8], ["32", 50050.0, 8]]'
    # a per with no group: the page shows the first; the terminal asks
    assert_eq "$(web_api "$s&per=model" '[d["group"], d["total"]]')" '["PM9A3", 16]'
    qd_rc compare --study fio-drives-screen --per model 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "--per model: which model? The study fio-drives-screen has 3 models: --group NAME, one of PM9A3, ST4000, ST8000"
    # --group alone is a drive model where the hosts named drives
    assert_contains "$(qd compare --study fio-drives-screen -c read_iops --group ST4000)" "only model ST4000 (h1:/srv/sata0/qd-fio.dat)"
    qd_rc compare --study fio-drives-screen --group nope 2> err
    assert_contains "$(cat err)" "the study fio-drives-screen has no model 'nope': its models are PM9A3, ST4000, ST8000"
    qd_rc compare latest --per model 2> err
    assert_contains "$(cat err)" "--per groups a study's rows: it goes with --study"
}

# mutation: the design's route ignores per, and the per-group case fails
t_mutation_per_ignored_fails() {
    mkdir -p "$TEST_TMPDIR/mut"
    cp -R "$QD_DIR/quarterdeck" "$QD_DIR/qd" "$TEST_TMPDIR/mut/"
    "$PY" - "$TEST_TMPDIR/mut/quarterdeck/web.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
cut = '''        return doemod.view(self.book, name, cfg, one(q, "per") or None,
                           one(q, "group") or None)'''
if s.count(cut) != 1:
    sys.exit("the mutation no longer applies to web.py")
open(p, "w", encoding="utf-8").write(
    s.replace(cut, '''        return doemod.view(self.book, name, cfg, None, None)'''))
EOF
    if (QD_DIR="$TEST_TMPDIR/mut" t_a_designs_charts_per_group) > mut.out 2>&1; then
        fail "the mutant that ignores per still passed"
    fi
}

t_raw_export_and_overlay() {
    fixture seed seed
    start_web
    out="$(get '/api/raw?e=latest&host=e')"
    assert_contains "$out" '"out": "9.0\n"'
    # which capture it is, and the row provost source takes in any provost
    assert_contains "$out" '"label": "raw answer: capture c00'
    assert_contains "$out" "provost source "
    out="$(get '/api/export?e=latest&format=csv&where=rack=r1')"
    assert_contains "$out" "host,rack,status"
    assert_not_contains "$out" "r2"
    out="$(get '/api/overlay?e=latest')"
    assert_contains "$out" '"samples"'
    e="$(qd log latest | head -1 | cut -d' ' -f1)"
    # written to qd's cache, never into the store provost commits
    assert_file_exists "$XDG_CACHE_HOME/quarterdeck/floor/$e/overlay.tsv"
    assert_contains "$(cat "$XDG_CACHE_HOME/quarterdeck/floor/$e/overlay.tsv")" "qd_a	e	9.0"
    assert_eq "$(git -C "$QD_STORE" status --porcelain)" ""
}

t_static_page_and_no_escape() {
    fixture seed seed
    start_web
    out="$(get /)"
    assert_contains "$out" "<title>quarterdeck</title>"
    out="$(get /app.js)"
    assert_contains "$out" "textContent"
    out="$(get '/../../../../etc/passwd')"
    assert_contains "$out" "404"
    out="$(get '/floor/files/../../../etc/passwd')"
    assert_not_contains "$out" "root:"
    out="$(get '/api/raw?e=latest&host=../../../etc/passwd')"
    assert_not_contains "$out" "root:"
    out="$(get '/api/raw?e=latest&capture=../../etc/passwd')"
    assert_not_contains "$out" "root:"
    out="$(get /api/nope)"
    assert_contains "$out" "404"
    assert_contains "$(cat web.err)" "127.0.0.1"
}

# a reference is a run or a provost dataset, never a path: no file on the
# machine is read through e=, and a page that points its own name at the
# server (DNS rebinding) is turned away
t_refs_are_never_paths() {
    fixture seed seed
    # a value no temp path can hold (mktemp's are letters and digits): the
    # refusal names the path, and qd-test.Bz42H2 once held "42"
    mkdir -p outside && printf 'k\tv\nsecret\tnever-shown-77\n' > outside/secret.tsv
    start_web
    out="$(get "/api/rows?e=$PWD/outside/secret")"
    assert_contains "$out" "400"
    assert_not_contains "$out" "never-shown-77"
    out="$(get '/api/rows?e=ds:../../outside/secret')"
    assert_contains "$out" "400"
    assert_not_contains "$out" "never-shown-77"
    out="$(get '/api/export?e=ds:../../outside/secret&format=csv')"
    assert_not_contains "$out" "never-shown-77"
    out="$("$PY" - "$URL" <<'EOF'
import sys, urllib.request, urllib.error
req = urllib.request.Request(sys.argv[1] + "api/entries",
                             headers={"Host": "evil.example:18100"})
try:
    urllib.request.urlopen(req)
    print("200")
except urllib.error.HTTPError as e:
    print(e.code)
EOF
)"
    assert_eq "$out" "403"
    assert_contains "$(get /api/entries)" "200"
}

# the store picker: the named stores, and any of them read by name --
# never by path
t_the_store_picker_reads_named_stores() {
    fixture seed seed
    qd store new lab > /dev/null
    printf 'host,mbps\nx,9400\n' > lab.csv
    qd import lab.csv --name in_lab --store lab > /dev/null 2>&1
    start_web
    out="$(get /api/stores)"
    assert_contains "$out" '"name": "lab"'
    assert_contains "$out" '"runs": 1'
    assert_contains "$out" '"here": null'
    out="$(get '/api/entries?store=lab')"
    assert_contains "$out" '"name": "in_lab"'
    assert_not_contains "$out" "cat load"
    assert_contains "$(get '/api/rows?e=latest&store=lab')" '"x"'
    # the server's own store when none is named
    assert_contains "$(get /api/entries)" "cat load"
    out="$(get "/api/entries?store=$TEST_TMPDIR/store")"
    assert_contains "$out" "400"
    assert_contains "$out" "no store named"
    assert_contains "$(get '/api/entries?store=nope')" "400"
}

t_app_js_parses() {
    if ! command -v node > /dev/null 2>&1; then
        echo "  (node not installed: syntax check skipped)"
        return 0
    fi
    node --check "$QD_DIR/quarterdeck/web/app.js"
}

t_floor_writes_the_overlay_and_names_the_viewer() {
    fixture seed seed
    printf 'dc A\n' > floor.dc
    # without the viewer: the overlay is written and the way to open it said
    # --dry-run either way: where dcviz is installed it would otherwise start
    # serving and never return
    PATH="/usr/bin:/bin" QD_DCVIZ="" qd floor latest --layout floor.dc \
        --dry-run > out 2> err || true
    e="$(qd log latest | head -1 | cut -d' ' -f1)"
    assert_file_exists "$XDG_CACHE_HOME/quarterdeck/floor/$e/overlay.tsv"
    assert_contains "$(cat err)" "10 samples"
    # with one: the command it would run
    printf '#!/bin/sh\necho dcviz "$@"\n' > "$FAKE_BIN/dcviz"
    chmod +x "$FAKE_BIN/dcviz"
    out="$(QD_DCVIZ="$FAKE_BIN/dcviz" qd floor latest --layout floor.dc --dry-run 2>/dev/null)"
    assert_contains "$out" "serve -d"
    assert_contains "$out" "--results files/overlay.tsv"
    assert_contains "$out" "--layout files/floor.dc"
    assert_file_exists "$XDG_CACHE_HOME/quarterdeck/floor/$e/floor.dc"
}

t_empty_store_is_refused() {
    qd_rc web -n 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "no store at"
}

# beyond loopback: a token is made and printed once, every request needs
# it, the link's ?token= becomes a cookie, and nothing writes
t_exposed_needs_its_token() {
    fixture seed seed
    start_web --host 0.0.0.0
    [ -n "$TOKEN" ] || fail "no token in the link: $LINK"
    assert_contains "$(cat web.err)" "WARNING: no TLS"
    assert_contains "$(cat web.err)" "read-only"
    out="$(req /api/entries)"
    assert_contains "$out" "401"
    assert_not_contains "$out" "cat load"
    assert_contains "$(req /)" "401"
    assert_contains "$(req /app.js)" "401"
    assert_contains "$(req /floor/files/x)" "401"
    assert_contains "$(req /api/entries "Authorization:Bearer wrong-token-0123456789")" "401"
    assert_contains "$(req "/api/entries?token=x$TOKEN")" "401"
    out="$(req /api/entries "Authorization:Bearer $TOKEN")"
    assert_contains "$out" "200"
    assert_contains "$out" "cat load"
    assert_contains "$(req /api/entries "Cookie:other=1; qd_web_token=$TOKEN")" "200"
    # the printed link: a cookie, and the token out of the address bar
    out="$(req "/?token=$TOKEN")"
    assert_contains "$out" "303"
    assert_contains "$out" "Location: /"$'\n'
    assert_contains "$out" "qd_web_token=$TOKEN; Path=/; HttpOnly; SameSite=Strict"
    assert_not_contains "$out" "Secure"
    out="$(req "/api/rows?e=latest&token=$TOKEN&limit=1")"
    assert_contains "$out" "200"
    assert_contains "$out" '"matched"'
    # another parameter is kept; a path naming another host is not followed
    assert_contains "$(req "/x/?a=1&token=$TOKEN")" "Location: /x/?a=1"
    assert_contains "$(req "//evil.example/?token=$TOKEN")" "Location: /evil.example/"
    # read-only beyond this machine
    out="$(req '/api/overlay?e=latest' "Authorization:Bearer $TOKEN")"
    assert_contains "$out" "403"
    assert_contains "$out" "--allow-writes"
    assert_no_file "$XDG_CACHE_HOME/quarterdeck/floor"
    # the Host check is loopback's: a network reaches it by any name
    assert_contains "$(req /api/entries "Authorization:Bearer $TOKEN" "Host:wr01.example:18100")" "200"
    stop_web
    # a logged request never carries the token: it is printed once, at start
    "$PY" "$QD_DIR/qd" web -n --host 0.0.0.0 --port 18101 > /dev/null 2> log.err &
    echo $! > web.pid
    for _ in $(seq 1 50); do grep -q "token=" log.err && break; sleep 0.1; done
    t2="$(sed -n 's/^qd web: http[^ ]*?token=\([^ ]*\).*/\1/p' log.err)"
    [ -n "$t2" ] || fail "no token printed: $(cat log.err)"
    URL="$(sed -n 's/^qd web: \(http:[^ ?]*\).*/\1/p' log.err)"
    req "/api/entries?token=$t2" > /dev/null
    req "/?a=1&token=$t2" > /dev/null
    req "/api/entries" "Authorization:Bearer $t2" > /dev/null
    sleep 0.3
    stop_web
    assert_eq "$(grep -c -- "$t2" log.err)" "1"
    assert_contains "$(cat log.err)" "token=-"
}

t_allow_writes_and_a_given_token() {
    fixture seed seed
    printf '%s\n' "given-token-0123456789" > tok
    start_web --host 0.0.0.0 --token-file tok --allow-writes
    # a token given is never printed
    assert_eq "$TOKEN" ""
    assert_not_contains "$(cat web.err)" "given-token"
    assert_contains "$(cat web.err)" "writes allowed"
    assert_contains "$(req /api/entries)" "401"
    out="$(req '/api/overlay?e=latest' "Authorization:Bearer given-token-0123456789")"
    assert_contains "$out" "200"
    assert_contains "$out" '"samples"'
    stop_web
    # QD_WEB_TOKEN on loopback: required there too (a login node's
    # 127.0.0.1 is every user's), and writes stay allowed there
    QD_WEB_TOKEN="env-token-0123456789ab" start_web
    assert_contains "$(req /api/entries)" "401"
    assert_contains "$(req /api/entries "Authorization:Bearer env-token-0123456789ab")" "200"
    assert_contains "$(req '/api/overlay?e=latest' "Authorization:Bearer env-token-0123456789ab")" "200"
    assert_not_contains "$(cat web.err)" "env-token"
    assert_contains "$(cat web.err)" "the token is required"
}

t_bad_tokens_and_tls_files_are_refused() {
    fixture seed seed
    QD_WEB_TOKEN=short qd_rc web -n 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "at least 16"
    QD_WEB_TOKEN="has a space in it 0123" qd_rc web -n 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "no spaces"
    : > empty
    qd_rc web -n --token-file empty 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "is empty"
    qd_rc web -n --token-file nosuch 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "cannot read the token file nosuch"
    qd_rc web -n --tls-cert nosuch.pem 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "no such file: nosuch.pem"
    qd_rc web -n --tls-key k.pem 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "--tls-key needs --tls-cert"
    echo "not a certificate" > bad.pem
    qd_rc web -n --tls-cert bad.pem 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "cannot use bad.pem for TLS"
}

t_tls_serves_https() {
    if ! command -v openssl > /dev/null 2>&1; then
        echo "  (openssl not installed: TLS case skipped)"
        return 0
    fi
    seed
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
        -keyout key.pem -out cert.pem > /dev/null 2>&1 || fail "openssl req"
    export QD_TEST_CA="$PWD/cert.pem"
    start_web --host 0.0.0.0 --tls-cert cert.pem --tls-key key.pem
    assert_contains "$URL" "https://"
    assert_not_contains "$(cat web.err)" "WARNING: no TLS"
    assert_contains "$(req /api/entries)" "401"
    out="$(req /api/entries "Authorization:Bearer $TOKEN")"
    assert_contains "$out" "200"
    assert_contains "$out" "cat load"
    assert_contains "$(req "/?token=$TOKEN")" "SameSite=Strict; Secure"
    # plain http to the https port gets no answer, and the server carries on
    plain="http://127.0.0.1:${URL##*:}"
    "$PY" -c 'import sys, urllib.request
try:
    urllib.request.urlopen(sys.argv[1] + "api/entries", timeout=5)
    print("answered")
except Exception:
    print("refused")' "$plain" > plain.out
    assert_eq "$(cat plain.out)" "refused"
    assert_contains "$(req /api/entries "Authorization:Bearer $TOKEN")" "200"
    stop_web
    # the key inside the cert file; on loopback, no token, as before
    cat key.pem cert.pem > both.pem
    start_web --tls-cert both.pem
    assert_eq "$TOKEN" ""
    assert_contains "$(req /api/entries)" "200"
}

run_test "entries, rows, --where, a bad filter"     t_entries_rows_and_filters
run_test "entries carry the operator"              t_entries_carry_the_operator
run_test "column figures match the CLI's"           t_column_figures_match_the_cli
run_test "a column's unit is its figures' scale"    t_column_unit_is_the_figures_scale
run_test "group, pivot, trend"                      t_group_pivot_trend
run_test "diff defaults to the last same run"       t_diff_defaults_to_the_last_same_run
run_test "compare: the terminal's verdict"           t_compare_is_the_terminal_s
run_test "compare: a qualified baseline, peer groups" t_compare_against_a_qualified_baseline
run_test "campaigns and designs, and their runs"     t_campaigns_and_designs_are_listed
run_test "a design's charts: the engine's figures"   t_a_designs_charts
run_test "a design's charts: blank is left out"      t_a_designs_blank_points
run_test "a design's response surface"              t_a_designs_surface
run_test "a design per drive model, drive, host"    t_a_designs_charts_per_group
run_test "a group that measured nothing is blank"   t_a_group_with_nothing_measured_is_blank
run_test "a study's rows per group"                 t_a_studys_rows_per_group
run_test "mutation: per ignored, and the case fails" t_mutation_per_ignored_fails
run_test "telemetry joined as the terminal joins it" t_join_is_the_terminal_s
run_test "raw answers, export, overlay"             t_raw_export_and_overlay
run_test "static page; nothing escapes its root"    t_static_page_and_no_escape
run_test "references are never paths"              t_refs_are_never_paths
run_test "the store picker reads named stores"      t_the_store_picker_reads_named_stores
run_test "a missing parameter: 400; a fault: 500"    t_a_missing_parameter_and_a_fault_are_answered
run_test "app.js parses"                            t_app_js_parses
run_test "floor: overlay written, viewer named"       t_floor_writes_the_overlay_and_names_the_viewer
run_test "no store yet: refused"                    t_empty_store_is_refused
run_test "beyond loopback: the token, read-only"    t_exposed_needs_its_token
run_test "--allow-writes; a token given"            t_allow_writes_and_a_given_token
run_test "bad tokens and TLS files refused"         t_bad_tokens_and_tls_files_are_refused
run_test "TLS: https, and plain http refused"       t_tls_serves_https
finish
