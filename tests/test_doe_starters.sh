#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# QD-082's starting experiments.  qd doe init --list names them, and doe's
# systems templates beside them; each starter (tcp, nic, cpu, memory,
# fio-latency) is written with every factor and level explained, planned,
# refused while a value only the user knows is still to give, and run on
# the fake hosts; qd doe init --from-doe starts from one of doe's
# templates; and every starter's response columns are found in real
# captures: provost's own corpus, and iperf3 3.16, sysbench 1.0.20 and fio
# 3.36 run once on loopback (tests/corpus/).
#
# The hosts are the fake ssh's directories, each with the settings a real
# one has: sysctl keeps each key as a file, sysctl/KEY (bbr is refused
# where tcp_available_congestion_control lacks it); ethtool keeps a NIC as
# ethtool/IFACE/{rx,rx_max,rx_usecs,adaptive}, refuses a change that
# changes nothing (exit 80, as the real one does) and a fixed rx-usecs
# while adaptive coalescing is on, and takes the link down for a moment
# when the ring is resized; sys/ is a copy of the /sys files the cpu and
# memory starters set, and their configs are pointed at it (sandbox).
# iperf3 and sysbench answer as the real ones do, their numbers a known
# function of those settings, so a point measured at the wrong setting
# shows in the analysis.  All of them log every call.  doe is the helper's
# stand_in_doe, and the real one too where installed; fio stand_in_fio;
# provost the real one.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

CORPUS="$QD_DIR/tests/corpus"

# the stand-ins, and host a (b and c as asked) with its own settings
setup_starters() {
    install_fake_ssh
    stand_in_doe
    stand_in_fio
    cat > "$FAKE_BIN/sudo" <<'EOF'
#!/bin/sh
echo "$(basename "$PWD") $1 $2 $3" >> "$TEST_TMPDIR/sudo.log"
[ "$1" = -n ] && shift
exec "$@"
EOF
    cat > "$FAKE_BIN/sysctl" <<'EOF'
#!/bin/sh
d="$PWD/sysctl" h="$(basename "$PWD")"
case "$1" in
  -n) echo "$h -n $2" >> "$TEST_TMPDIR/sysctl.log"
      [ -f "$d/$2" ] || { echo "sysctl: cannot stat /proc/sys/$2: No such file or directory" >&2; exit 255; }
      cat "$d/$2";;
  -w) k="${2%%=*}" v="${2#*=}"
      echo "$h -w $2" >> "$TEST_TMPDIR/sysctl.log"
      [ -f "$d/$k" ] || { echo "sysctl: cannot stat /proc/sys/$k: No such file or directory" >&2; exit 255; }
      if [ "$k" = net.ipv4.tcp_congestion_control ]; then
          case " $(cat "$d/net.ipv4.tcp_available_congestion_control") " in
            *" $v "*) ;;
            *) echo "sysctl: setting key \"$k\": No such file or directory" >&2; exit 255;;
          esac
      fi
      printf '%s\n' "$v" > "$d/$k"
      echo "$k = $v";;
esac
EOF
    cat > "$FAKE_BIN/ethtool" <<'EOF'
#!/usr/bin/env python3
import os, subprocess, sys
a = sys.argv[1:]
with open(os.path.join(os.environ["TEST_TMPDIR"], "ethtool.log"), "a") as f:
    f.write("%s %s\n" % (os.path.basename(os.getcwd()), " ".join(a)))
op, dev = (a + ["", ""])[:2]
d = os.path.join("ethtool", dev)
if not dev or not os.path.isdir(d):
    sys.stderr.write("netlink error: no device matches name (offset 24)\n"
                     "netlink error: No such device\n")
    sys.exit(1)
def get(k):
    return open(os.path.join(d, k)).read().strip()
def put(k, v):
    open(os.path.join(d, k), "w").write(v + "\n")
kv = dict(zip(a[2::2], a[3::2]))
if op == "-g":
    print("Ring parameters for %s:\nPre-set maximums:\nRX:\t\t%s\nRX Mini:\tn/a\n"
          "RX Jumbo:\tn/a\nTX:\t\t%s\nCurrent hardware settings:\nRX:\t\t%s\n"
          "RX Mini:\tn/a\nRX Jumbo:\tn/a\nTX:\t\t1024\nRX Buf Len:\t\tn/a\n"
          "CQE Size:\t\tn/a\nTX Push:\t\toff\nTCP data split:\t\tn/a"
          % (dev, get("rx_max"), get("rx_max"), get("rx")))
elif op == "-c":
    print("Coalesce parameters for %s:\nAdaptive RX: %s  TX: on\n"
          "stats-block-usecs:\tn/a\nsample-interval:\tn/a\npkt-rate-low:\t\tn/a\n"
          "pkt-rate-high:\t\tn/a\n\nrx-usecs:\t%s\nrx-frames:\t128\n"
          "rx-usecs-irq:\tn/a\nrx-frames-irq:\tn/a\n\ntx-usecs:\t8\n"
          "tx-frames:\t128\ntx-usecs-irq:\tn/a\ntx-frames-irq:\tn/a"
          % (dev, get("adaptive"), get("rx_usecs")))
elif op == "-G":
    if kv.get("rx") == get("rx"):
        sys.stderr.write("rx unmodified, ignoring\n"
                         "no ring parameters changed, aborting\n")
        sys.exit(80)
    if int(kv["rx"]) > int(get("rx_max")):
        sys.stderr.write("netlink error: Invalid argument\n")
        sys.exit(1)
    put("rx", kv["rx"])
    # the link resets: down now, up again a moment later
    state = os.path.join("sys/class/net", dev, "operstate")
    open(state, "w").write("down\n")
    subprocess.Popen(["sh", "-c", "sleep 0.5; echo up > %s" % state])
elif op == "-C":
    want = {"adaptive": kv.get("adaptive-rx", get("adaptive")),
            "rx_usecs": kv.get("rx-usecs", get("rx_usecs"))}
    if all(want[k] == get(k) for k in want):
        for k in kv:
            sys.stderr.write("%s unmodified, ignoring\n" % k)
        sys.stderr.write("no coalesce parameters changed, aborting\n")
        sys.exit(80)
    if "rx-usecs" in kv and want["adaptive"] == "on":
        sys.stderr.write("netlink error: Invalid argument\n")
        sys.exit(1)
    for k in want:
        put(k, want[k])
else:
    sys.stderr.write("ethtool: this stand-in knows -g -G -c -C\n")
    sys.exit(1)
EOF
    cat > "$FAKE_BIN/iperf3" <<'EOF'
#!/usr/bin/env python3
# iperf3 3.16 -c: its -J answer, the shape the real one prints, its numbers
# a known function of the host's settings
import json, os, sys
a = sys.argv[1:]
def opt(f, d=None):
    return a[a.index(f) + 1] if f in a and a.index(f) + 1 < len(a) else d
def read(p, d=""):
    try:
        return open(p).read().strip()
    except (IOError, OSError):
        return d
host = os.path.basename(os.getcwd())
peer, streams = opt("-c"), int(opt("-P", "1"))
secs, omit, rev = int(opt("-t", "10")), int(opt("-O", "0")), "-R" in a
cc = read("sysctl/net.ipv4.tcp_congestion_control", "cubic")
wmem = int(read("sysctl/net.ipv4.tcp_wmem", "4096 16384 4194304").split()[-1])
nics = sorted(os.listdir("ethtool")) if os.path.isdir("ethtool") else []
nic = nics[0] if nics else ""
ring = int(read("ethtool/%s/rx" % nic, "512"))
adaptive = read("ethtool/%s/adaptive" % nic, "on")
usecs = int(read("ethtool/%s/rx_usecs" % nic, "8"))
link = read("sys/class/net/%s/operstate" % nic, "up")
with open(os.path.join(os.environ["TEST_TMPDIR"], "iperf3.log"), "a") as f:
    f.write("%s %s cc=%s wmem=%d ring=%d usecs=%d adaptive=%s link=%s\n"
            % (host, " ".join(a), cc, wmem, ring, usecs, adaptive, link))
def error(why):
    print(json.dumps({"start": {}, "intervals": [], "end": {}, "error": why},
                     indent="\t"))
    sys.exit(1)
if "-J" not in a:
    sys.stderr.write("iperf3: this stand-in answers -J only\n")
    sys.exit(1)
if not peer or peer.startswith("<"):
    error("unable to connect to server - server may have stopped running "
          "or use a different port, firewall issue, etc.: Name or service "
          "not known")
if rev and link == "down":
    error("unable to connect to server: Network is unreachable")
if rev:
    # the host receives: its ring and coalescing matter
    gbps = 6.0 + 2.0 * (ring >= 4096) + 1.0 * (streams >= 8)
    retr = 40 - 30 * (ring >= 4096)
    cpu = 70.0 - 30.0 * (usecs >= 64)
else:
    # the host sends: congestion control and its send buffer
    gbps = 2.0 + 3.0 * (cc == "bbr") + 2.0 * (wmem >= 16777216) + 0.5 * (streams >= 8)
    retr = 50 - 40 * (cc == "bbr")
    cpu = 20.0 + 10.0 * (streams >= 8)
bps = gbps * 1e9
def part(start, end, bits, r=None, **extra):
    d = {"socket": 5, "start": start, "end": end, "seconds": end - start,
         "bytes": int(bits * (end - start) / 8), "bits_per_second": bits}
    if r is not None:
        d["retransmits"] = r
    d.update(extra)
    d["sender"] = not rev
    return d
ivs = []
for t in range(secs):
    ivs.append({"streams": [dict(part(t, t + 1.0, bps / streams,
                                      None if rev else 0, omitted=t < omit),
                                 socket=5 + i) for i in range(streams)],
                "sum": part(t, t + 1.0, bps, None if rev else 0,
                            omitted=t < omit)})
end = {"streams": [{"sender": dict(part(0, secs, bps / streams, retr // streams,
                                        max_snd_cwnd=1200000, max_rtt=300,
                                        min_rtt=80, mean_rtt=120),
                                   socket=5 + i, sender=True),
                    "receiver": dict(part(0, secs + 0.04, bps / streams * 0.999),
                                     socket=5 + i, sender=False)}
                   for i in range(streams)],
       "sum_sent": dict(part(0, secs, bps, retr), sender=True),
       "sum_received": dict(part(0, secs + 0.04, bps * 0.999), sender=True),
       "cpu_utilization_percent": {
           "host_total": cpu, "host_user": cpu * 0.2, "host_system": cpu * 0.8,
           "remote_total": 30.5, "remote_user": 5.1, "remote_system": 25.4},
       "sender_tcp_congestion": "cubic" if rev else cc,
       "receiver_tcp_congestion": cc if rev else "cubic"}
print(json.dumps({
    "start": {"connected": [{"socket": 5 + i, "local_host": "10.0.0.5",
                             "local_port": 40000 + i, "remote_host": "10.0.0.9",
                             "remote_port": 5201} for i in range(streams)],
              "version": "iperf 3.16",
              "system_info": "Linux %s 6.8.0-49-generic #49-Ubuntu SMP x86_64" % host,
              "connecting_to": {"host": peer, "port": 5201},
              "tcp_mss_default": 1448, "sock_bufsize": 0,
              "sndbuf_actual": 16384, "rcvbuf_actual": 131072,
              "test_start": {"protocol": "TCP", "num_streams": streams,
                             "blksize": 131072, "omit": omit, "duration": secs,
                             "bytes": 0, "blocks": 0, "reverse": int(rev),
                             "tos": 0, "target_bitrate": 0, "bidir": 0,
                             "fqrate": 0, "interval": 1}},
    "intervals": ivs, "end": end}, indent="\t"))
EOF
    cat > "$FAKE_BIN/sysbench" <<'EOF'
#!/usr/bin/env python3
# sysbench 1.0.20 cpu and memory, as the real one prints them, its numbers a
# known function of the host's /sys settings (its copy under sys/)
import os, sys
a = sys.argv[1:]
o = dict(x[2:].split("=", 1) for x in a if x.startswith("--") and "=" in x)
def read(p, d):
    try:
        return open(p).read().strip()
    except (IOError, OSError):
        return d
def chosen(p, d):
    # a sysfs choice reads "always [madvise] never"; the stand-in's own
    # write leaves the bare word
    t = read(p, d)
    return t[t.index("[") + 1:t.index("]")] if "[" in t else t
def size(t):
    return float(t[:-1]) * {"K": 1.0 / 1024, "M": 1, "G": 1024}[t[-1]]
threads = int(o.get("threads", "1"))
head = ("sysbench 1.0.20 (using system LuaJIT 2.1.0-beta3)\n\n"
        "Running the test with following options:\nNumber of threads: %d\n"
        "Initializing random number generator from current time\n\n" % threads)
tail = ("General statistics:\n    total time:                          %.4fs\n"
        "    total number of events:              %d\n\nLatency (ms):\n"
        "         min:                                    %.2f\n"
        "         avg:                                    %.2f\n"
        "         max:                                    %.2f\n"
        "         95th percentile:                        %.2f\n"
        "         sum:                                %.2f\n\n"
        "Threads fairness:\n    events (avg/stddev):           %.4f/0.00\n"
        "    execution time (avg/stddev):   %.4f/0.00\n")
log = open(os.path.join(os.environ["TEST_TMPDIR"], "sysbench.log"), "a")
host = os.path.basename(os.getcwd())
if a[:1] == ["cpu"]:
    cpu = "sys/devices/system/cpu"
    gov = read(cpu + "/cpu0/cpufreq/scaling_governor", "schedutil")
    if os.path.exists(cpu + "/cpufreq/boost"):
        boost = read(cpu + "/cpufreq/boost", "1")
    else:
        boost = str(1 - int(read(cpu + "/intel_pstate/no_turbo", "0")))
    log.write("%s cpu governor=%s boost=%s threads=%d\n" % (host, gov, boost, threads))
    eps = 1100.0 * threads * (1.0 if gov == "performance" else 0.6) * \
        (1.3 if boost == "1" else 1.0)
    secs = float(o.get("time", "10"))
    n, lat = int(eps * secs), 1000.0 * threads / eps
    print(head + "\nPrime numbers limit: %s\n\nInitializing worker threads...\n\n"
          "Threads started!\n\nCPU speed:\n    events per second: %8.2f\n\n"
          % (o.get("cpu-max-prime", "10000"), eps) +
          tail % (secs, n, lat * 0.9, lat, lat * 4, lat * 1.2, lat * n,
                  float(n) / threads, secs))
elif a[:1] == ["memory"]:
    thp = "sys/kernel/mm/transparent_hugepage/"
    enabled = chosen(thp + "enabled", "always [madvise] never")
    defrag = chosen(thp + "defrag", "always defer defer+madvise [madvise] never")
    access, block = o["memory-access-mode"], o["memory-block-size"]
    log.write("%s memory enabled=%s defrag=%s access=%s block=%s\n"
              % (host, enabled, defrag, access, block))
    secs = 2.0 + 4.0 * (access == "rnd") - 1.0 * (enabled == "always")
    total, bl = size(o["memory-total-size"]), size(block)
    n = int(total / bl)
    if o.get("time") == "0":
        print("WARNING: Both event and time limits are disabled, running an "
              "endless test")
    print(head + "Running memory speed test with the following options:\n"
          "  block size: %dKiB\n  total size: %dMiB\n  operation: %s\n"
          "  scope: global\n\nInitializing worker threads...\n\n"
          "Threads started!\n\nTotal operations: %d (%8.2f per second)\n\n"
          "%.2f MiB transferred (%.2f MiB/sec)\n\n\n"
          % (bl * 1024, total, o.get("memory-oper", "write"), n, n / secs,
             total, total / secs) +
          tail % (secs, n, 0.2, 0.23, 0.7, 0.28, secs * 1000, n, secs))
else:
    sys.stderr.write("sysbench: this stand-in knows cpu and memory\n")
    sys.exit(1)
EOF
    chmod +x "$FAKE_BIN/sudo" "$FAKE_BIN/sysctl" "$FAKE_BIN/ethtool" \
        "$FAKE_BIN/iperf3" "$FAKE_BIN/sysbench"
    export PATH="$FAKE_BIN:$PATH"
    for f in sudo sysctl ethtool iperf3 sysbench; do : > "$TEST_TMPDIR/$f.log"; done
    own_host a
}

# a host with its own settings, as a fresh boot leaves them
own_host() {
    local d="$FAKE_ROOT/$1" c
    fake_host "$1"
    mkdir -p "$d/sysctl" "$d/ethtool/eth1" "$d/sys/class/net/eth1" \
        "$d/sys/kernel/mm/transparent_hugepage"
    echo cubic > "$d/sysctl/net.ipv4.tcp_congestion_control"
    echo "reno cubic bbr" > "$d/sysctl/net.ipv4.tcp_available_congestion_control"
    printf '4096\t16384\t4194304\n' > "$d/sysctl/net.ipv4.tcp_wmem"
    echo 512 > "$d/ethtool/eth1/rx"
    echo 4096 > "$d/ethtool/eth1/rx_max"
    echo 8 > "$d/ethtool/eth1/rx_usecs"
    echo on > "$d/ethtool/eth1/adaptive"
    echo up > "$d/sys/class/net/eth1/operstate"
    for c in 0 1; do
        mkdir -p "$d/sys/devices/system/cpu/cpu$c/cpufreq"
        echo schedutil > "$d/sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor"
    done
    mkdir -p "$d/sys/devices/system/cpu/cpufreq"
    echo 1 > "$d/sys/devices/system/cpu/cpufreq/boost"
    echo 'always [madvise] never' > "$d/sys/kernel/mm/transparent_hugepage/enabled"
    echo 'always defer defer+madvise [madvise] never' \
        > "$d/sys/kernel/mm/transparent_hugepage/defrag"
}

# a config's /sys/ paths pointed at the host's copy, sys/ in its directory
sandbox() {
    sed 's#/sys/#sys/#g' "$1" > "$1.tmp" && mv "$1.tmp" "$1"
}

# the line of an analysis's ranking that starts with a response, and the
# one after
ranking() { sed -n "/^  $1 /{N;p;}" an.out; }

# a file of a host's, its runs of whitespace made one space
on_host() { tr -s ' \t' '  ' < "$FAKE_ROOT/$1/$2"; }

# a config's response columns, one a line: the responses named, or every one
columns() {
    "$PY" - "$@" <<'EOF'
import json, sys
cfg = json.load(open(sys.argv[1]))
want = sys.argv[2:]
for r in cfg["responses"]:
    if not want or r["name"] in want:
        print(r["column"])
EOF
}

t_list_names_every_starter_and_template() {
    stand_in_doe
    qd doe init --list > out
    for k in fio fio-drives fio-latency tcp nic cpu memory; do
        grep -q "^  $k  " out || fail "--list names no $k: $(cat out)"
    done
    # what each tunes, and needs
    assert_contains "$(cat out)" "TCP sending: congestion control, send buffer, streams (sysctls)"
    assert_contains "$(cat out)" "needs iperf3; a peer running iperf3 -s (--set peer=HOST); root"
    assert_contains "$(cat out)" "transparent huge pages and defrag (sysbench memory)"
    # doe's systems templates apart, factors only; one that is not a
    # systems one is counted, not listed
    assert_contains "$(cat out)" "doe's systems templates -- factors only, give the command"
    assert_contains "$(tr -s ' ' < out)" "tcp_congestion_control full factorial 4 TCP Congestion Control"
    assert_contains "$(tr -s ' ' < out)" "network_buffer_sizing full factorial 2 Network Buffer Sizing"
    assert_not_contains "$(cat out)" "coffee_brewing"
    assert_contains "$(cat out)" "and 1 more of doe's, about other things (doe init --list)"
    assert_contains "$(cat out)" "qd doe init --from-doe tcp_congestion_control"
    # without doe: the starters still, and how to get doe
    QD_DOE="$TEST_TMPDIR/no-doe" qd doe init --list > out
    assert_contains "$(cat out)" "nic          the NIC receiving"
    assert_contains "$(cat out)" "doe is not installed here: pip install doehelper"
    # --list is init's, and takes nothing else
    qd_rc doe plan --list 2> err
    assert_status "$QD_RC" 2
    for extra in "tcp" "--set peer=b" "--from-doe tcp_congestion_control"; do
        # shellcheck disable=SC2086
        qd_rc doe init --list $extra 2> err
        assert_status "$QD_RC" 2
    done
    [ -z "$(ls -- *.json 2> /dev/null)" ] || fail "--list wrote $(ls -- *.json)"
}

t_every_starter_is_explained_and_planned() {
    stand_in_doe
    local k f
    for k in fio-latency tcp nic cpu memory fio fio-drives; do
        qd doe init "$k" > "init.$k"
        f="$(sed -n 's/^qd doe -- wrote \([^:]*\):.*/\1/p' "init.$k")"
        assert_file_exists "$f"
        # every factor, its levels and what it is; every fixed value; the
        # tools it needs and what it changes on the host
        "$PY" - "$f" "init.$k" <<'EOF' || fail "init $k does not explain its config"
import json, sys
cfg = json.load(open(sys.argv[1]))
out = " ".join(open(sys.argv[2]).read().split())
meta = cfg["metadata"]
bad = []
for f in cfg["factors"]:
    if not f.get("description") or not f.get("label"):
        bad.append("factor %s has no description or label" % f["name"])
    if "%s %s %s" % (f["name"], " / ".join(f["levels"]), f["label"]) not in out:
        bad.append("init does not show factor %s, its levels and label" % f["name"])
for r in cfg["responses"]:
    if meta["qd_starter"] in ("fio", "fio-drives"):
        break                   # QD-067's, which predate QD-082
    if not r.get("description") or not r.get("column"):
        bad.append("response %s has no description or column" % r["name"])
for k in cfg.get("fixed_factors", {}):
    if " %s " % k not in out:
        bad.append("init does not show fixed %s" % k)
if meta["qd_starter"] not in ("fio", "fio-drives"):
    for w in ["needs " + ", ".join(meta["qd_needs"]), "changes ", "note "]:
        if w not in out:
            bad.append("init says no %r" % w)
if bad:
    sys.exit("\n".join(bad))
EOF
        qd_rc doe plan "$f" > "plan.$k"
        assert_status "$QD_RC" 0
        assert_contains "$(cat "plan.$k")" "points of"
    done
    # the starter's own words, and the placeholders still to give
    assert_contains "$(cat init.tcp)" "peer         <a host running iperf3 -s>  to give: --set peer=VALUE"
    assert_contains "$(cat init.nic)" "adaptive_rx  off                                       a host setting, held"
    assert_contains "$(tr -s ' ' < init.nic)" "changes the NIC's receive ring and coalescing (ethtool -G and -C)"
    assert_contains "$(cat plan.nic)" "Still to give before it runs: iface, the NIC under test, as ip link names it; peer, a host running iperf3 -s"
    assert_contains "$(cat plan.fio-latency)" "Still to give before it runs: filename"
    assert_not_contains "$(cat plan.cpu)" "Still to give"
    # plan's points are doe's: full factorial 2^3 twice, Plackett-Burman
    assert_contains "$(cat plan.tcp)" "16 points of 3 factors, full_factorial"
    assert_contains "$(cat plan.memory)" "of 4 factors, plackett_burman"
    assert_contains "$(cat plan.fio-latency)" "of 5 factors, plackett_burman"
}

t_a_value_only_you_know_is_refused_until_given() {
    setup_starters
    qd doe init tcp > /dev/null
    for action in run check; do
        qdf_rc doe "$action" tcp-screen.json -S a > out 2> err
        assert_status "$QD_RC" 2
        assert_contains "$(cat err)" "qd doe $action tcp-screen.json: peer is not given yet (peer is <a host running iperf3 -s>): qd doe init tcp --set peer=VALUE --force"
    done
    # nothing ran, and nothing was set
    assert_eq "$(cat "$TEST_TMPDIR/iperf3.log" "$TEST_TMPDIR/sysctl.log")" ""
    # init does not write over a config without --force, nor take a
    # placeholder for the value
    qd_rc doe init tcp --set peer=b 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "tcp-screen.json is there already: move it, edit it, or --force to write over it"
    qd_rc doe init tcp --set 'peer=<b>' --force 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "peer"
    qd doe init tcp --set peer=b --force > out
    assert_contains "$(cat out)" "peer         b"
    # the config after an option is still the config: argparse before
    # Python 3.13 fills an optional positional too soon (CI's 3.6 and 3.9)
    assert_contains "$(qd doe plan --name tcp2 tcp-screen.json)" "tcp2: 16 points"
    qdf_rc doe run --dry-run tcp-screen.json extra -S a 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "unrecognized arguments:"
    assert_contains "$(qd doe plan tcp-screen.json)" "16 points"
    assert_not_contains "$(qd doe plan tcp-screen.json)" "Still to give"
    # a value given already is kept in what to run next
    qd doe init nic --set peer=b > out
    assert_contains "$(cat out)" "qd doe init nic --set iface=VALUE --set peer=b --force"
    qdf_rc doe run nic-screen.json -S a 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "iface is not given yet (iface is <the NIC under test, as ip link names it>): qd doe init nic --set iface=VALUE --set peer=b --force"
    # a config moved elsewhere is edited where it is
    mkdir -p mine && cp nic-screen.json mine/nic.json
    qdf_rc doe run mine/nic.json -S a 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "iface is not given yet (iface is <the NIC under test, as ip link names it>): edit fixed_factors in mine/nic.json"
    assert_eq "$(cat "$TEST_TMPDIR/ethtool.log" "$TEST_TMPDIR/iperf3.log")" ""
    # fio's starters: the file fio writes (QD-106: fio's own wrote a
    # made-up path, and ran it)
    for k in fio fio-latency; do
        qd doe init "$k" > out
        assert_contains "$(cat out)" "filename is still to give"
        for action in run check; do
            qdf_rc doe "$action" "$k-screen.json" -S a 2> err
            assert_status "$QD_RC" 2
            assert_contains "$(cat err)" "filename is not given yet (filename is <a file on the drive under test>): qd doe init $k --set filename=VALUE --force"
        done
    done
    assert_eq "$(cat "$FAKE_BIN/fio-log" 2> /dev/null)" ""
}

t_check_names_a_tool_the_design_needs() {
    setup_starters
    qd doe init nic --set peer=b --set iface=eth1 > /dev/null
    qdf_rc doe check nic-screen.json -S a > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(tr -s ' ' < out)" "ok program $FAKE_BIN/iperf3"
    assert_contains "$(tr -s ' ' < out)" "ok program $FAKE_BIN/ethtool"
    # a host without ethtool: named, with what to do, and nothing run
    PATH="$(path_without ethtool)" qdf_rc doe check nic-screen.json -S a > out 2> err
    assert_status "$QD_RC" 1
    assert_contains "$(tr -s ' ' < out)" "FAIL program ethtool is not installed: not on the PATH, and the design needs it"
    assert_contains "$(tr -s ' \n' '  ' < out)" "install it on the host"
    assert_eq "$(cat "$TEST_TMPDIR/ethtool.log" "$TEST_TMPDIR/iperf3.log")" ""
}

t_tcp_sets_its_sysctls_and_measures_at_them() {
    setup_starters
    own_host c
    # c has no bbr: its bbr points are not measured, and the run says so
    echo "reno cubic" > "$FAKE_ROOT/c/sysctl/net.ipv4.tcp_available_congestion_control"
    # two seconds a point, not ten: the same shape, less to file
    qd doe init tcp --set peer=b --set seconds=2 > /dev/null
    qdf_rc doe run tcp-screen.json -S a,c --sudo > out 2> err
    assert_contains "$(cat out)" "16 of 16 points measured"
    assert_contains "$(cat err)" "is not measured on c: congestion=bbr: sysctl: setting key \"net.ipv4.tcp_congestion_control\": No such file or directory"
    # every call through sudo -n
    [ -s "$TEST_TMPDIR/sudo.log" ] || fail "--sudo ran nothing under sudo"
    assert_eq "$(grep -vc ' -n sh -c$' "$TEST_TMPDIR/sudo.log")" "0"
    # every measurement at its point's settings: a's ran at both
    # congestion controls and both send buffers, c's never at bbr
    assert_eq "$(awk '$1 == "a"' "$TEST_TMPDIR/iperf3.log" | grep -o 'cc=[a-z]* wmem=[0-9]*' | sort -u | tr '\n' ' ')" \
        "cc=bbr wmem=4194304 cc=bbr wmem=67108864 cc=cubic wmem=4194304 cc=cubic wmem=67108864 "
    assert_eq "$(awk '$1 == "c"' "$TEST_TMPDIR/iperf3.log" | grep -c 'cc=bbr')" "0"
    assert_eq "$(awk '$1 == "a"' "$TEST_TMPDIR/iperf3.log" | wc -l | tr -d ' ')" "16"
    # put back: the host's own, and the send buffer's min and default kept
    for h in a c; do
        assert_eq "$(on_host "$h" sysctl/net.ipv4.tcp_congestion_control)" "cubic"
        assert_eq "$(on_host "$h" sysctl/net.ipv4.tcp_wmem)" "4096 16384 4194304"
    done
    # the columns filed, and the analysis finds what the stand-in plants
    csv="$(qd show latest --cols host,congestion,send_buffer,streams,end.sum_received.bits_per_second,end.sum_sent.retransmits --format csv)"
    assert_contains "$csv" "host,congestion,send_buffer,streams,end.sum_received.bits_per_second,end.sum_sent.retransmits"
    assert_eq "$(printf '%s\n' "$csv" | awk -F, 'NR > 1 && $1 == "a" && $5 != "" && $6 != ""' | wc -l | tr -d ' ')" "1"
    qd doe analyze tcp-screen > an.out
    assert_contains "$(cat an.out)" "throughput=end.sum_received.bits_per_second"
    assert_contains "$(ranking throughput)" "big: congestion"
    assert_contains "$(ranking throughput)" "send_buffer"
    assert_contains "$(ranking retransmits)" "big: congestion 100% (min bbr)"
}

t_nic_sets_ring_and_coalescing_and_puts_them_back() {
    setup_starters
    qd doe init nic --set peer=b --set iface=eth1 --set seconds=2 > /dev/null
    sandbox nic-screen.json
    qdf_rc doe run nic-screen.json -S a --sudo > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    # adaptive-rx off before the first point, ring and delay as each asks;
    # and the link back up before each measured (a resize takes it down)
    assert_eq "$(grep -c 'link=down' "$TEST_TMPDIR/iperf3.log")" "0"
    assert_eq "$(grep -o 'ring=[0-9]* usecs=[0-9]*' "$TEST_TMPDIR/iperf3.log" | sort -u | tr '\n' ' ')" \
        "ring=4096 usecs=4 ring=4096 usecs=64 ring=512 usecs=4 ring=512 usecs=64 "
    assert_eq "$(grep -o 'adaptive=[a-z]*' "$TEST_TMPDIR/iperf3.log" | sort -u)" "adaptive=off"
    # put back, adaptive on again
    assert_eq "$(cat "$FAKE_ROOT"/a/ethtool/eth1/rx "$FAKE_ROOT"/a/ethtool/eth1/rx_usecs "$FAKE_ROOT"/a/ethtool/eth1/adaptive | tr '\n' ' ')" "512 8 on "
    for c in end.sum_received.bits_per_second end.sum_sent.retransmits \
             end.cpu_utilization_percent.host_total; do
        [ -n "$(qd show latest --cols "$c" --format csv | sed -n 2p)" ] ||
            fail "no $c in the point's row"
    done
    qd doe analyze nic-screen > an.out
    assert_contains "$(cat an.out)" "3 responses per point"
    assert_contains "$(ranking throughput)" "big: rx_ring"
    assert_contains "$(ranking retransmits)" "big: rx_ring 100% (min 4096)"
    assert_contains "$(ranking cpu)" "big: rx_usecs 100% (min 64)"
}

t_cpu_sets_its_frequency_policy() {
    setup_starters
    own_host b
    # b turns turbo off as intel_pstate does, no cpufreq/boost
    rm "$FAKE_ROOT/b/sys/devices/system/cpu/cpufreq/boost"
    mkdir -p "$FAKE_ROOT/b/sys/devices/system/cpu/intel_pstate"
    echo 0 > "$FAKE_ROOT/b/sys/devices/system/cpu/intel_pstate/no_turbo"
    qd doe init cpu > /dev/null
    sandbox cpu-screen.json
    qdf_rc doe run cpu-screen.json -S a,b --sudo > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    for h in a b; do
        assert_eq "$(awk -v h="$h" '$1 == h' "$TEST_TMPDIR/sysbench.log" | cut -d' ' -f3,4 | sort -u | tr '\n' ' ')" \
            "governor=performance boost=0 governor=performance boost=1 governor=powersave boost=0 governor=powersave boost=1 "
    done
    # put back on every CPU
    for h in a b; do
        for c in 0 1; do
            assert_eq "$(cat "$FAKE_ROOT/$h/sys/devices/system/cpu/cpu$c/cpufreq/scaling_governor")" "schedutil"
        done
    done
    assert_eq "$(cat "$FAKE_ROOT/a/sys/devices/system/cpu/cpufreq/boost")" "1"
    assert_eq "$(cat "$FAKE_ROOT/b/sys/devices/system/cpu/intel_pstate/no_turbo")" "0"
    qd doe analyze cpu-screen > an.out
    assert_contains "$(cat an.out)" "events_per_second=events per second"
    assert_contains "$(ranking events_per_second)" "big: threads"
    assert_contains "$(ranking events_per_second)" "governor"
    assert_contains "$(ranking events_per_second)" "boost"
}

t_memory_sets_huge_pages() {
    setup_starters
    qd doe init memory > /dev/null
    sandbox memory-screen.json
    qdf_rc doe run memory-screen.json -S a --sudo > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "of 16 points measured"
    assert_eq "$(cut -d' ' -f3 "$TEST_TMPDIR/sysbench.log" | sort -u | tr '\n' ' ')" "enabled=always enabled=never "
    assert_eq "$(cut -d' ' -f4 "$TEST_TMPDIR/sysbench.log" | sort -u | tr '\n' ' ')" "defrag=always defrag=madvise "
    # put back: the word chosen, whichever way the file shows it
    assert_eq "$(cat "$FAKE_ROOT/a/sys/kernel/mm/transparent_hugepage/enabled")" "madvise"
    assert_eq "$(cat "$FAKE_ROOT/a/sys/kernel/mm/transparent_hugepage/defrag")" "madvise"
    qd doe analyze memory-screen > an.out
    assert_contains "$(ranking total_time)" "big: access 80% (min seq)"
    assert_contains "$(ranking total_time)" "then: thp 20%"
}

t_fio_latency_files_its_percentiles() {
    setup_starters
    qd doe init fio-latency --set filename=/srv/scratch/qd-lat.dat > /dev/null
    qdf_rc doe run fio-latency-screen.json -S a > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "16 of 16 points measured"
    grep -q 'fio --name=qd-latency --filename=/srv/scratch/qd-lat.dat --size=8G --time_based --runtime=60 --ramp_time=10 --group_reporting --output-format=json --rw=randrw' "$FAKE_SSH_LOG" ||
        fail "the command run was not the config's: $(tail -1 "$FAKE_SSH_LOG")"
    qd doe analyze fio-latency-screen > an.out
    assert_contains "$(cat an.out)" "6 responses per point"
    assert_contains "$(cat an.out)" "read_lat_p999=jobs.0.read.clat_ns.percentile.99.900000"
    # stand_in_fio's p99 read follows the engine, its write p99 the mix
    assert_contains "$(ranking read_lat_p99)" "big: ioengine 100% (min io_uring)"
}

# doe's tcp_congestion_control (the stand-in's is the real one's) given
# iperf3: two factors varied, two held out, the throughput pointed at
# iperf3's column, the retransmit rate left without one, and the runner and
# the simulation's fixed values dropped
from_tcp_template() {
    qdf_rc doe init tcc --from-doe tcp_congestion_control \
        --from 'iperf3 -c b -J -t 10 -C {congestion_algo} -w {rmem_max_kb}K' \
        --fix init_cwnd=10 --fix ecn=off \
        --maximize throughput_gbps=end.sum_received.bits_per_second \
        --no-pilot -S a > out 2> err
    assert_status "$QD_RC" 0
    assert_file_exists tcc.json
    assert_contains "$(tr -s ' \n' '  ' < out)" "left out ecn=off (held, and the command does not use it)"
    assert_contains "$(tr -s ' \n' '  ' < out)" "mtu=1500 (tcp_congestion_control held it for its simulation"
    assert_contains "$(tr -s ' \n' '  ' < out)" "retransmit_pct, minimized, no column yet"
    assert_contains "$(cat out)" "--maximize retransmit_pct=COLUMN --force"
    "$PY" - tcc.json <<'EOF' || fail "tcc.json: $(cat tcc.json)"
import json, sys
c = json.load(open(sys.argv[1]))
assert [f["name"] for f in c["factors"]] == ["congestion_algo", "rmem_max_kb"], c["factors"]
assert "test_script" not in c["settings"], c["settings"]
# held, and the command does not take them: left out, as the
# simulation's own fixed values are
assert not c.get("fixed_factors"), c.get("fixed_factors")
r = dict((x["name"], x) for x in c["responses"])
assert r["throughput_gbps"]["column"] == "end.sum_received.bits_per_second", r
assert "column" not in r["retransmit_pct"], r
EOF
    assert_contains "$(qd doe plan tcc.json)" "points of 2 factors"
}

t_from_doe_takes_a_template_and_drops_its_runner() {
    setup_starters
    # without --from: the template's factors, and the command to give
    qd doe init --from-doe network_buffer_sizing > out
    assert_contains "$(cat out)" "doe's template network_buffer_sizing, \"Network Buffer Sizing\": full-factorial, 2 factors; factors only, until you give the command"
    assert_contains "$(tr -s ' ' < out)" "rmem_kb 128 / 16384 Receive buffer"
    assert_contains "$(cat out)" "--from 'COMMAND {rmem_kb} {wmem_kb}'"
    [ -z "$(ls -- *.json 2> /dev/null)" ] || fail "show mode wrote $(ls -- *.json)"
    # a template doe does not have: the near one
    qd_rc doe init --from-doe network_bufer_sizing 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "doe has no template 'network_bufer_sizing' (network_buffer_sizing?)"
    # the command must take every factor it keeps
    qd_rc doe init nbs --from-doe network_buffer_sizing --from 'bench {rmem_kb}' -S a 2> err
    assert_status "$QD_RC" 2
    assert_contains "$(cat err)" "wmem_kb"
    # with a command: the template's factors and levels, its response
    # pointed at a column, its runner dropped
    cat > "$FAKE_BIN/bench" <<'EOF'
#!/bin/sh
echo "$(basename "$PWD") $*" >> "$TEST_TMPDIR/bench.log"
echo "gbps: $(( ($1 + $2) / 1000 + 1 ))"
EOF
    chmod +x "$FAKE_BIN/bench"
    qdf_rc doe init nbs --from-doe network_buffer_sizing --from 'bench {rmem_kb} {wmem_kb}' \
        --maximize throughput_gbps=gbps -S a > out 2> err
    assert_status "$QD_RC" 0
    assert_file_exists nbs.json
    "$PY" - nbs.json <<'EOF' || fail "nbs.json is not the template's: $(cat nbs.json)"
import json, sys
c = json.load(open(sys.argv[1]))
s, m = c["settings"], c["metadata"]
assert [f["name"] for f in c["factors"]] == ["rmem_kb", "wmem_kb"], c["factors"]
assert c["factors"][0]["levels"] == ["128", "16384"], c["factors"][0]
assert c["factors"][0].get("description"), c["factors"][0]
assert [(r["name"], r["column"]) for r in c["responses"]] == [("throughput_gbps", "gbps")], c["responses"]
assert "unit" not in c["responses"][0], c["responses"][0]
for k in ("test_script", "out_directory", "processed_directory"):
    assert k not in s, k
assert "runner" not in c and "runner" not in s, c
assert m["qd_command"] == "bench {rmem_kb} {wmem_kb}", m
assert m["qd_template"] == "network_buffer_sizing", m
EOF
    assert_contains "$(cat out)" "the pilot"
    qdf_rc doe run nbs.json -S a > out 2> err
    assert_status "$QD_RC" 0
    assert_contains "$(cat out)" "of 4 points measured"
    qd doe analyze nbs > an.out
    assert_contains "$(ranking throughput_gbps)" "big: rmem_kb 50% (max 16384), wmem_kb 50% (max 16384)"
    # a response left without a column is said
    from_tcp_template
}

t_from_doe_with_the_real_doe() {
    if ! command -v doe > /dev/null 2>&1; then
        echo "  (doe is not installed here: pip install doehelper)"
        return 0
    fi
    unset QD_DOE
    setup_starters
    qd doe init --list > out
    assert_contains "$(cat out)" "tcp_congestion_control"
    assert_contains "$(cat out)" "more of doe's, about other things"
    qd doe init --from-doe tcp_congestion_control > out
    assert_contains "$(cat out)" "factors only, until you give the command"
    from_tcp_template
}

# every starter's responses, by name, against each capture: provost's own
# corpus (a sample with the columns it has) and the real tools' output
# (every response).  Any column a capture lacks fails.
check_captures() {
    install_fake_ssh
    fake_host a
    local kind capture names file c v
    while read -r kind capture names; do
        qd doe init "$kind" --force > "init.out" 2>&1 ||
            { cat init.out; return 1; }
        file="$(sed -n 's/^qd doe -- wrote \([^:]*\):.*/\1/p' init.out)"
        # shellcheck disable=SC2086
        columns "$file" $names > cols
        qdf run -S a -- cat "$CORPUS/$capture" > /dev/null 2>&1 ||
            { echo "filing $capture failed"; return 1; }
        while IFS= read -r c; do
            v="$(qd show latest --cols "$c" --format csv | sed -n 2p)"
            printf '%s\n' "$v" | grep -Eq '^[0-9][0-9.e+]*[a-z]*$' || {
                echo "$kind: $capture has no number at $c (got '$v')"
                return 1
            }
        done < cols
    done <<'EOF'
tcp iperf3/send.json
tcp provost/iperf3-json.txt throughput retransmits
nic iperf3/receive.json
nic provost/iperf3-json.txt throughput retransmits
cpu sysbench/cpu.txt
cpu provost/sysbench-cpu.txt
memory sysbench/memory.txt
memory provost/sysbench-memory.txt
fio-latency fio/randrw.json
fio-latency provost/fio-json-output.txt read_iops
EOF
}

t_every_column_is_in_the_real_captures() {
    check_captures
}

t_mutation_a_misnamed_column_fails() {
    mkdir -p "$TEST_TMPDIR/mut"
    cp -R "$QD_DIR/quarterdeck" "$QD_DIR/qd" "$TEST_TMPDIR/mut/"
    "$PY" - "$TEST_TMPDIR/mut/quarterdeck/doe.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
cut = '{"name": "throughput", "column": "end.sum_received.bits_per_second",'
if s.count(cut) != 1:
    sys.exit("the mutation no longer applies to doe.py")
open(p, "w", encoding="utf-8").write(
    s.replace(cut, cut.replace("sum_received", "sum_recieved")))
EOF
    if (QD_DIR="$TEST_TMPDIR/mut" check_captures) > mut.out 2>&1; then
        fail "the mutant's misnamed column still passed: the case cannot see it"
    fi
    assert_contains "$(cat mut.out)" "has no number at end.sum_recieved.bits_per_second"
}

run_test "--list: the starters, and doe's systems templates"     t_list_names_every_starter_and_template
run_test "every starter explained, and plan takes it"           t_every_starter_is_explained_and_planned
run_test "a value only you know is refused until given"         t_a_value_only_you_know_is_refused_until_given
run_test "check names a tool the design needs"                 t_check_names_a_tool_the_design_needs
run_test "tcp sets its sysctls and measures at them"            t_tcp_sets_its_sysctls_and_measures_at_them
run_test "nic sets ring and coalescing, and puts them back"     t_nic_sets_ring_and_coalescing_and_puts_them_back
run_test "cpu sets the governor and boost, either kind"         t_cpu_sets_its_frequency_policy
run_test "memory sets huge pages and puts them back"            t_memory_sets_huge_pages
run_test "fio-latency files its percentiles"                    t_fio_latency_files_its_percentiles
run_test "--from-doe takes a template, drops its runner"        t_from_doe_takes_a_template_and_drops_its_runner
run_test "--from-doe with the real doe, where installed"        t_from_doe_with_the_real_doe
run_test "every response's column is in the real captures"      t_every_column_is_in_the_real_captures
run_test "mutation: a misnamed column, and the check fails"     t_mutation_a_misnamed_column_fails

finish
