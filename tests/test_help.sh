#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# The help qd gives, checked against qd itself: `qd --help` has a usage
# line for every verb the parser registers (QD-043), under the goal
# headings, in at most 50 lines of 80 columns with six examples at most
# (QD-040), every command `qd hints` suggests still parses (QD-045), its
# headings are the card's (QD-040) after the start card's Getting
# started, which opens it with the beginner commands (QD-065), every
# manual pointer in qd's code names a section of the page it names
# (QD-046, QD-041: tests/check_readme_pointers.py), every link between
# README.md and docs/*.md lands (QD-041: tests/check_links.py;
# tests/check.sh runs both), and `qd
# help VERB` prints what `qd VERB --help` does (QD-044).  Bare `qd`, `qd
# start` and `qd help basics` print the start card, at most 25 lines of
# 80 columns, every command on it a registered verb that parses, while
# `qd --help` and `qd -h` keep the full card (QD-058).  Each check is
# also run on a broken copy, to show it can fail.
# tests/help_unit.py does the reading for the first two.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"

# unit CASE ARGS...: tests/help_unit.py, with OUT and RC kept
unit() {
    set +e
    OUT="$("$PY" "$QD_DIR/tests/help_unit.py" "$QD_DIR" "$@")"
    RC=$?
    set -e
}

# unit_count: how many verbs build_parser() registers
unit_count() {
    "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1])
from quarterdeck import cli; print(len(cli.build_parser()[1].choices))' "$QD_DIR"
}

t_card_lists_every_verb() {
    qd --help > card.txt
    unit card card.txt
    assert_status "$RC" 0
    assert_eq "$OUT" "ok"
    # the store's commands, which every "no store" message names
    assert_contains "$(cat card.txt)" "qd store new|ls|use|rename|rm|clear|export|import"
    # what the card keeps besides the commands (QD-040)
    for want in "RUN: latest" "QD_STORE" "Exit status" "qd demo" \
        "docs/getting-started.md" "Full manual: " "qd hints | doctor"; do
        assert_contains "$(cat card.txt)" "$want"
    done
    # the RUN paragraph ends with where every form is set out (QD-049)
    assert_contains "$(sed -n '/^RUN: /,/^$/p' card.txt | grep . | tail -n 1 |
        grep 'docs/concepts.md: "Naming a run"$')" "Naming a run"
}

t_card_fits_a_screen() {
    qd --help > card.txt
    lines="$(wc -l < card.txt | tr -d ' ')"
    [ "$lines" -le 50 ] || fail "qd --help is $lines lines, over 50"
    assert_eq "$(awk 'length > 80' card.txt)" ""
    # the core loop's examples: six at most
    n="$(sed -n '/^The core loop:/,/^$/p' card.txt | grep -c '^  qd ')"
    [ "$n" -ge 1 ] && [ "$n" -le 6 ] || fail "$n example lines"
    assert_eq "$(grep -c '^Examples' card.txt)" "0"
}

t_card_check_names_a_verb_with_no_line() {
    qd --help > card.txt
    grep -v '^ *qd store ' card.txt > no-store.txt
    unit card no-store.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "store"
    # one of the run-together verbs
    sed 's/|outliers RUN/ RUN/' card.txt > no-outliers.txt
    unit card no-outliers.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "outliers"
    # one of the verbs after a spaced |
    sed 's/| doctor \[HOST\] //' card.txt > no-doctor.txt
    unit card no-doctor.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "doctor"
    # run's own line gone: campaign's and doe's `run` sub-commands, and
    # the core loop's example, do not stand in for it
    grep -v '^  qd run \[HOSTS\]' card.txt > no-run.txt
    unit card no-run.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "run"
    # a verb on two lines
    sed 's/^  qd diff /  qd diff|web /' card.txt > twice.txt
    unit card twice.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "twice: web"
    # the headings out of order, or one renamed
    awk '$0 == "Over time" { $0 = "Later" } { print }' card.txt > renamed.txt
    unit card renamed.txt
    assert_status "$RC" 1
    assert_contains "$OUT" "headings: Run, Read it back, Judge and report,"
    # an example that no longer parses
    sed 's/^  qd freq latest A /  qd freq latest A --srevers/' card.txt > bad-example.txt
    unit card bad-example.txt
    assert_status "$RC" 1
    assert_contains "$OUT" "example: qd freq latest A --srevers"
}

t_hints_prints_every_hint() {
    qd hints > hints.txt
    unit hints-count
    assert_status "$RC" 0
    # one line a hint, under the card's headings, in the card's order
    assert_eq "$(grep -c '^  ' hints.txt)" "$OUT"
    assert_contains "$(head -n 1 hints.txt)" "hints -- what you want to know"
    assert_contains "$(cat hints.txt)" "qd outliers latest COLUMN"
    unit groups
    assert_eq "$(sed -n '2,$p' hints.txt | grep -v '^  ' | grep -v '^$')" "$OUT"
    # the first the start card's (QD-065), the rest the full card's own
    qd > start.txt
    assert_eq "$(grep -Fx "$(head -n 1 <<< "$OUT")" start.txt)" "Getting started"
    qd --help > card.txt
    assert_eq "$(grep -Fx -f <(printf '%s\n' "$OUT" | tail -n +2) card.txt)" \
        "$(tail -n +2 <<< "$OUT")"
}

# QD-065: the beginner commands first, under the start card's heading,
# each with its question, in the start card's order
t_hints_open_with_getting_started() {
    qd hints > hints.txt
    assert_eq "$(sed -n 3p hints.txt)" "Getting started"
    got="$(sed -n '4,/^$/p' hints.txt | grep '^  ' |
        awk -F'  +' '{ split($3, w, " "); print w[1], w[2] }')"
    assert_eq "$got" "$(printf 'qd setup\nqd ask\nqd survey\nqd again\nqd odd')"
    # a question beside each
    assert_eq "$(sed -n '4,8p' hints.txt | awk '$1 == "qd"' | wc -l | tr -d ' ')" "0"
    # and each only there: no second hint of the same command elsewhere
    for v in setup ask survey again odd; do
        assert_eq "$(grep -c "  qd $v " hints.txt)" "1"
    done
}

t_hints_every_command_parses() {
    unit hints
    assert_status "$RC" 0
    assert_eq "$OUT" "ok"
}

t_hints_check_fails_on_a_bad_flag_or_verb() {
    unit hints flag
    assert_status "$RC" 1
    assert_contains "$OUT" "Is my host list even real?: qd run --srevers hosts.txt"
    assert_contains "$OUT" "unrecognized arguments: --srevers"
    unit hints verb
    assert_status "$RC" 1
    assert_contains "$OUT" "Who is far from the rest?: qd outlyers latest COLUMN"
    assert_contains "$OUT" "invalid choice: 'outlyers'"
    unit hints group
    assert_status "$RC" 1
    assert_contains "$OUT" "'Getting startd' is not one of the card's headings"
}

# pointers [ROOT]: tests/check_readme_pointers.py, with OUT and RC kept
pointers() {
    set +e
    OUT="$("$PY" "$QD_DIR/tests/check_readme_pointers.py" "$@")"
    RC=$?
    set -e
}

# a copy of the code, the README and docs/ to break, in tree/
copy_tree() {
    rm -rf tree
    mkdir -p tree/quarterdeck
    cp "$QD_DIR"/quarterdeck/*.py tree/quarterdeck/
    cp "$QD_DIR/README.md" "$QD_DIR/SECURITY.md" "$QD_DIR/CLA.md" \
        "$QD_DIR/CONTRIBUTING.md" tree/
    cp -R "$QD_DIR/docs" tree/
}

# edit FILE SED-SCRIPT: sed FILE in place, as BSD and GNU sed both can
edit() { sed "$2" "$1" > "$1.new" && mv "$1.new" "$1"; }

t_readme_pointers_all_land() {
    pointers
    assert_status "$RC" 0
    assert_contains "$OUT" "every one names a section of the page it names"
    # the one that had gone stale, as it is now: in a chapter (QD-041)
    assert_contains "$(cat "$QD_DIR/quarterdeck/exporters.py")" \
        '(docs/telemetry-and-export.md: "Into Splunk, Prometheus or a notebook")'
}

t_readme_pointer_check_fails_where_one_does_not_land() {
    copy_tree
    pointers tree
    assert_status "$RC" 0
    # the section's name before it was renamed
    edit tree/quarterdeck/exporters.py \
        's/"Into Splunk, Prometheus or a notebook"/"Sending a run to Splunk or Prometheus"/'
    pointers tree
    assert_status "$RC" 1
    assert_eq "$OUT" 'quarterdeck/exporters.py:9: docs/telemetry-and-export.md has no section "Sending a run to Splunk or Prometheus"'
    # the old pointer, at the README, which no longer holds the section
    copy_tree
    edit tree/quarterdeck/exporters.py \
        's|docs/telemetry-and-export.md: "Into|README: "Into|'
    pointers tree
    assert_status "$RC" 1
    assert_eq "$OUT" 'quarterdeck/exporters.py:9: README has no section "Into Splunk, Prometheus or a notebook"'
    # a section in another chapter than the one named
    copy_tree
    edit tree/quarterdeck/policy.py 's|docs/running.md: "Allow|docs/judging.md: "Allow|'
    pointers tree
    assert_status "$RC" 1
    assert_contains "$OUT" 'docs/judging.md has no section "Allow-lists and read-only"'
    # a chapter that is not there
    copy_tree
    edit tree/quarterdeck/policy.py 's|docs/running.md: "Allow|docs/runing.md: "Allow|'
    pointers tree
    assert_status "$RC" 1
    assert_contains "$OUT" 'quarterdeck/policy.py:19: no docs/runing.md in the manual'
    # a heading renamed under a pointer
    copy_tree
    edit tree/docs/running.md 's/^### Allow-lists and read-only$/### Allow-lists/'
    pointers tree
    assert_status "$RC" 1
    assert_contains "$OUT" 'quarterdeck/policy.py:'
    assert_contains "$OUT" 'docs/running.md has no section "Allow-lists and read-only"'
    # a `# comment` in an example is not a section
    copy_tree
    edit tree/quarterdeck/policy.py 's|docs/running.md: "Allow-lists and read-only"|docs/telemetry-and-export.md: "cloudvision.map"|'
    grep -q '^# cloudvision.map$' tree/docs/telemetry-and-export.md || fail "the chapter's example lost its comment"
    pointers tree
    assert_status "$RC" 1
    assert_contains "$OUT" 'docs/telemetry-and-export.md has no section "cloudvision.map"'
}

t_readme_pointer_check_refuses_a_pointer_it_cannot_read() {
    copy_tree
    # the old style, and a pointer cut over two lines
    edit tree/quarterdeck/exporters.py \
        's/(docs\/telemetry-and-export.md: "Into Splunk, Prometheus or a notebook")/(README, "Into Splunk, Prometheus or a notebook")/'
    printf '# see the README: "Telemetry\n# exports"\n' >> tree/quarterdeck/policy.py
    pointers tree
    assert_status "$RC" 1
    assert_contains "$OUT" "quarterdeck/exporters.py:9: a README mention this check cannot read"
    assert_contains "$OUT" "quarterdeck/policy.py:"
    assert_eq "$(printf '%s\n' "$OUT" | wc -l | tr -d ' ')" "2"
    # README.md, the file's name, is not a pointer
    copy_tree
    printf '# README.md ships in the sdist\n' >> tree/quarterdeck/policy.py
    pointers tree
    assert_status "$RC" 0
    # no manual at all
    mkdir empty
    pointers empty
    assert_status "$RC" 2
}

# links: OUT and RC from tests/check_links.py [ROOT]
links() {
    set +e
    OUT="$("$PY" "$QD_DIR/tests/check_links.py" "$@")"
    RC=$?
    set -e
}

t_manual_links_all_land() {
    links
    assert_status "$RC" 0
    assert_contains "$OUT" "every one lands"
    # the front page points at every chapter, absolutely (it is PyPI's page)
    local f
    for f in "$QD_DIR"/docs/*.md; do
        [ "$(basename "$f")" = README.md ] && continue
        assert_contains "$(cat "$QD_DIR/README.md")" \
            "https://github.com/MartinGallagher-code/quarterdeck/blob/main/docs/$(basename "$f")"
    done
}

t_link_check_fails_where_one_does_not_land() {
    copy_tree
    links tree
    assert_status "$RC" 0
    # an anchor no heading has
    edit tree/docs/concepts.md 's/(judging.md#waivers)/(judging.md#waiver)/'
    links tree
    assert_status "$RC" 1
    assert_contains "$OUT" "docs/concepts.md:"
    assert_contains "$OUT" "judging.md#waiver: no heading #waiver in docs/judging.md"
    # a chapter that is not there, from the front page's absolute link
    copy_tree
    edit tree/README.md 's|blob/main/docs/stores.md|blob/main/docs/store.md|'
    links tree
    assert_status "$RC" 1
    assert_contains "$OUT" "docs/store.md: no such file"
    # a screenshot that is not there
    copy_tree
    rm tree/docs/qd-web-trend.png
    links tree
    assert_status "$RC" 1
    assert_contains "$OUT" "docs/reading.md:"
    assert_contains "$OUT" "qd-web-trend.png: no such file"
    # a heading renamed under a link
    copy_tree
    edit tree/docs/judging.md 's/^### Waivers$/### Waived/'
    links tree
    assert_status "$RC" 1
    assert_contains "$OUT" "no heading #waivers in docs/judging.md"
    # no README at all
    mkdir -p nolinks
    links nolinks
    assert_status "$RC" 2
}

t_help_verb_is_the_verbs_help() {
    # every verb, through main(), both ways
    unit verb-help
    assert_status "$RC" 0
    assert_eq "$OUT" "ok $(unit_count)"
    unit verb-help cut
    assert_status "$RC" 1
    assert_contains "$OUT" "run: qd help run and qd run --help differ"
    # and through qd itself: run, and the two whose lists main() cuts at --
    for v in run campaign doe; do
        qd "$v" --help > want.txt
        qd help "$v" > got.txt
        assert_eq "$(cat got.txt)" "$(cat want.txt)"
        assert_contains "$(head -n 1 got.txt)" "usage: qd $v "
    done
    # a global option before VERB does not break the parse
    qd help --store elsewhere run > got.txt
    qd run --help > want.txt
    assert_eq "$(cat got.txt)" "$(cat want.txt)"
    # bare qd help is still everything, and the card names qd help VERB
    out="$(qd help)"
    assert_contains "$out" "usage: qd run "
    assert_contains "$out" "usage: qd web "
    assert_contains "$(qd --help)" "| demo | help [VERB]"
}

t_help_unknown_verb_names_the_closest() {
    qd_rc help stat 2> err.txt > out.txt
    assert_status "$QD_RC" 2
    assert_eq "$(cat err.txt)" \
        "qd: no verb 'stat'; the closest: stats, start; qd --help lists them all"
    assert_eq "$(cat out.txt)" ""
    # nothing close: the three nearest all the same
    qd_rc help nosuch 2> err.txt
    assert_status "$QD_RC" 2
    assert_contains "$(cat err.txt)" "qd: no verb 'nosuch'; the closest: "
    assert_contains "$(cat err.txt)" "; qd --help lists them all"
    assert_eq "$(tr -cd ',' < err.txt)" ",,"
}

t_bare_qd_prints_the_start_card() {
    qd > start.txt
    head -n 1 start.txt > title.txt
    assert_contains "$(cat title.txt)" "qd -- run a command on many machines"
    lines="$(wc -l < start.txt | tr -d ' ')"
    [ "$lines" -le 25 ] || fail "bare qd is $lines lines, over 25"
    assert_eq "$(awk 'length > 80' start.txt)" ""
    for want in "Getting started" "qd demo " "qd odd " "qd log " \
        "qd show latest " "qd web " "qd --help" "qd help VERB" "qd hints" \
        "docs/getting-started.md"; do
        assert_contains "$(cat start.txt)" "$want"
    done
    # pip installs no docs/: the manual's address is on the card, as on
    # qd --help's (QD-103), and it is the one common.DOCS names
    docs="$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1])
from quarterdeck.common import DOCS; print(DOCS)' "$QD_DIR")"
    assert_contains "$(cat start.txt)" "The manual: $docs"
    # not the full card
    assert_eq "$(grep -c '^Exit status' start.txt)" "0"
    # the same card three ways, each exit 0
    for how in "start" "help basics"; do
        # shellcheck disable=SC2086
        qd_rc $how > other.txt
        assert_status "$QD_RC" 0
        assert_eq "$(cat other.txt)" "$(cat start.txt)"
    done
}

t_help_flag_keeps_the_full_card() {
    qd --help > card.txt
    qd -h > h.txt
    assert_eq "$(cat h.txt)" "$(cat card.txt)"
    for want in "Exit status" "Full manual: " "The core loop:"; do
        assert_contains "$(cat card.txt)" "$want"
    done
    qd > start.txt
    [ "$(cat card.txt)" != "$(cat start.txt)" ] || fail "qd --help is the start card"
    # and qd start has its line on it, under Help
    assert_contains "$(cat card.txt)" "qd hints | doctor [HOST] | start | demo"
}

t_start_card_names_only_verbs_that_parse() {
    qd > start.txt
    unit start start.txt
    assert_status "$RC" 0
    assert_eq "$OUT" "ok 12"
    # a command named that is not a verb
    awk '{ print } /^Getting started$/ { print "  qd poll -- uname -r          ask every host" }' \
        start.txt > ask.txt
    unit start ask.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "not a verb: poll: qd poll -- uname -r"
    # a command that no longer parses, in the footer
    sed 's/Ideas: qd hints/Ideas: qd hints --srevers/' start.txt > flag.txt
    unit start flag.txt
    assert_status "$RC" 1
    assert_contains "$OUT" "qd hints --srevers: "
    assert_contains "$OUT" "unrecognized arguments: --srevers"
    # no command at all
    head -n 1 start.txt > none.txt
    unit start none.txt
    assert_status "$RC" 1
    assert_eq "$OUT" "no qd command on the card"
}

# QD-105: a QD_ number that is not one was a traceback from every verb,
# --help included, since the parser is built from them.  Every verb the
# parser registers, and every variable common.py lists.
t_a_bad_number_is_one_line_and_help_still_works() {
    # as a shell sees it
    set +e
    QD_JOBS=z "$QD_DIR/qd" log > out 2> err
    rc=$?
    set -e
    assert_status "$rc" 2
    assert_eq "$(cat err)" "qd: QD_JOBS='z' is not a whole number"
    QD_JOBS=z "$QD_DIR/qd" log --help > out 2> err || fail "qd log --help failed"
    assert_eq "$(cat err)" ""
    "$PY" - "$QD_DIR" <<'EOF'
import io, os, re, sys
sys.path.insert(0, sys.argv[1])
from quarterdeck import cli, common

def run(argv, env):
    """(status, stdout, stderr) of qd ARGV with QD_ variables env"""
    for k in [k for k in os.environ if k.startswith("QD_")]:
        del os.environ[k]
    os.environ.update(env)
    keep, sys.stdout, sys.stderr = (sys.stdout, sys.stderr), io.StringIO(), \
        io.StringIO()
    try:
        rc = cli.main(argv)
        return rc, sys.stdout.getvalue(), sys.stderr.getvalue()
    finally:
        sys.stdout, sys.stderr = keep

bad = [("QD_" + n, "z", "a whole number") for n in common.WHOLE_VARS] + [
    ("QD_JOBS", "1.5", "a whole number"), ("QD_TIMEOUT", "nan", "a number"),
    ("QD_TIMEOUT", "inf", "a number")] + [
    ("QD_" + n, "z", "a number") for n in common.DECIMAL_VARS]
for name, value, what in bad:
    got = run(["log"], {name: value})
    assert got == (2, "", "qd: %s=%r is not %s\n" % (name, value, what)), got

# every verb: its --help whatever they hold, and one line without it
every = dict((n, "z") for n, _, _ in bad)
sub = cli.build_parser()[1]
seen = []
for verb in sorted(sub.choices):
    if verb == "help":
        continue
    rc, out, err = run([verb, "--help"], every)
    assert (rc, err) == (0, "") and "usage: qd" in out, (verb, rc, err)
    args = [verb]
    for a in sub.choices[verb]._actions:    # what it cannot do without
        if not a.option_strings and a.nargs not in ("?", "*", "...", "A..."):
            args.append(sorted(a.choices)[0] if a.choices else "1")
        elif a.option_strings and a.required:
            args += [a.option_strings[0], "1"]
    rc, out, err = run(args, every)
    if verb in ("start", "hints", "completion"):    # they only print (QD-107)
        assert (rc, err) == (0, "") and out == run(args, {})[1], (args, rc, err)
        continue
    assert (rc, out, err) == (
        2, "", "qd: QD_JOBS='z' is not a whole number\n"), (args, rc, err)
    seen.append(verb)
assert len(seen) > 30, seen
for argv in ([], ["--help"], ["--version"], ["help"], ["help", "log"],
             ["help", "basics"], ["start"], ["completion", "zsh"]):
    rc, out, err = run(argv, every)
    assert rc == 0 and out and not err, (argv, rc, err)
# unset and empty are the default, and a good one is taken
for name in every:
    os.environ.pop(name, None)
assert common.env_int("JOBS", 32) == 32
os.environ["QD_JOBS"] = ""
common.check_numbers()
os.environ["QD_JOBS"] = "7"
common.check_numbers()
assert common.env_int("JOBS", 32) == 7
# every one the code reads is in the lists: anything else is a KeyError
src = os.path.join(sys.argv[1], "quarterdeck")
read = set()
for f in os.listdir(src):
    if f.endswith(".py"):
        with io.open(os.path.join(src, f), encoding="utf-8") as fh:
            read |= set(re.findall(r'env_(?:int|float)\("(\w+)"', fh.read()))
assert read == set(common.WHOLE_VARS + common.DECIMAL_VARS), read
EOF
}

run_test "a bad QD_ number is one line; --help still works" \
    t_a_bad_number_is_one_line_and_help_still_works
run_test "bare qd prints the start card"               t_bare_qd_prints_the_start_card
run_test "qd --help and -h keep the full card"         t_help_flag_keeps_the_full_card
run_test "the start card names only verbs that parse"  t_start_card_names_only_verbs_that_parse
run_test "qd --help lists every verb"                  t_card_lists_every_verb
run_test "qd --help fits a screen"                     t_card_fits_a_screen
run_test "the card check names a verb with no line"    t_card_check_names_a_verb_with_no_line
run_test "qd help VERB prints qd VERB --help"         t_help_verb_is_the_verbs_help
run_test "qd help NOSUCH names the closest verbs"     t_help_unknown_verb_names_the_closest
run_test "qd hints prints every hint"                  t_hints_prints_every_hint
run_test "every command qd hints suggests parses"      t_hints_every_command_parses
run_test "qd hints opens with Getting started"        t_hints_open_with_getting_started
run_test "the hints check fails on a bad flag or verb" t_hints_check_fails_on_a_bad_flag_or_verb
run_test "every README pointer in the code lands"      t_readme_pointers_all_land
run_test "the pointer check fails where one does not land" \
    t_readme_pointer_check_fails_where_one_does_not_land
run_test "the pointer check refuses what it cannot read" \
    t_readme_pointer_check_refuses_a_pointer_it_cannot_read
run_test "every link in the README and docs/ lands"    t_manual_links_all_land
run_test "the link check fails where one does not land" \
    t_link_check_fails_where_one_does_not_land
finish
