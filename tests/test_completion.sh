#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Martin J. Gallagher

# Tab completion (QD-097): `qd __complete CWORD WORD...`, read from qd's
# own parser, and `qd completion bash|zsh`, through bash itself (and zsh
# where one is installed), with and without the bash-completion package.

set -u
source "$(dirname "${BASH_SOURCE[0]}")/test_helper.bash"
use_fixtures

# comp CWORD WORD...: the candidates, one a line, and nothing on stderr
comp() {
    local err
    OUT="$(qd __complete "$@" 2> comp.err)"
    err="$(cat comp.err)"
    [ -z "$err" ] || fail "a completion wrote to stderr: $err"
}

# Two named runs in the store: kern (a column A), load (a column A).
seed() {
    install_fake_ssh
    for h in a b c; do fake_host "$h"; done
    for h in a b c; do echo "0.5" > "$FAKE_ROOT/$h/load"; done
    printf 'a rack=r1\nb rack=r1\nc rack=r2\n' > hosts.txt
    qdf run -s hosts.txt -q --name kern -- uname -r > /dev/null || true
    qdf run -s hosts.txt -q --name load -- cat load > /dev/null || true
}

# a `qd` on PATH that runs this tree, as the scripts call it
qd_on_path() {
    mkdir -p bin
    printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$PY" "$QD_DIR/qd" > bin/qd
    chmod +x bin/qd
    PATH="$PWD/bin:$PATH"
    export PATH
}

t_verbs_subcommands_and_options() {
    comp 0 ""
    assert_contains "$OUT" "run
setup
show"
    assert_contains "$OUT" "completion"
    assert_not_contains "$OUT" "__complete"
    comp 0 st
    assert_eq "$OUT" "start
stats
store"
    comp 0 --v
    assert_eq "$OUT" "--version"
    # a verb's subcommands, and a subcommand's place taken
    comp 1 store ""
    assert_contains "$OUT" "export
import
ls
new
rename
rm
use"
    comp 1 doe pl
    assert_eq "$OUT" "plan"
    comp 1 completion ""
    assert_eq "$OUT" "bash
zsh"
    comp 1 help sh
    assert_eq "$OUT" "show"
    # a verb's options, and an option's choices
    comp 1 show --f
    assert_contains "$OUT" "--format"
    assert_contains "$OUT" "--full"
    comp 2 outliers --method ""
    assert_eq "$OUT" "iqr
mad"
    comp 1 outliers --method=m
    assert_eq "$OUT" "--method=mad"
}

t_nothing_after_the_command_or_from_nonsense() {
    # what qd runs is the shell's to complete: nothing from qd
    comp 2 run -- un
    assert_eq "$OUT" ""
    comp 4 campaign new x -- ""
    assert_eq "$OUT" ""
    # nonsense: nothing, exit 0, nothing on stderr
    comp 2 nosuch x ""
    assert_eq "$OUT" ""
    comp x
    assert_eq "$OUT" ""
    comp
    assert_eq "$OUT" ""
    comp 9 show
    assert_eq "$OUT" ""
    # no store yet: verbs still, and a run's place is the shell's files
    comp 1 show ""
    assert_eq "$OUT" "latest
latest~1"
    comp 2 freq latest ""
    assert_eq "$OUT" ""
}

t_runs_columns_and_stores() {
    fixture seed seed
    # runs: latest, the names, the ids; never qd's own records
    comp 1 show ""
    assert_contains "$OUT" "latest
latest~1
kern
load"
    assert_not_contains "$OUT" "qd.runs"
    comp 1 show ke
    assert_eq "$OUT" "kern"
    local id
    id="$(qd log | awk 'NR == 2 { print $1 }')"
    comp 1 show "${id:0:8}"
    assert_contains "$OUT" "$id"
    # a run's columns, at COL and at -c, the last of a comma list
    comp 2 freq kern ""
    assert_contains "$OUT" "host"
    assert_contains "$OUT" "rack"
    assert_contains "$OUT" "A"
    comp 3 compare load -c ra
    assert_eq "$OUT" "rack"
    comp 3 compare load -c host,r
    assert_contains "$OUT" "host,rack"
    assert_contains "$OUT" "host,rc"
    # store names: --store, store use|rm|rename, REF@
    qd store new lab > /dev/null 2>&1
    qd store new prod > /dev/null 2>&1
    comp 2 store use ""
    assert_eq "$OUT" "lab
prod"
    comp 2 show --store ""
    assert_eq "$OUT" "lab
prod"
    comp 1 show kern@p
    assert_eq "$OUT" "kern@prod"
}

t_the_scripts_complete_in_bash_and_zsh() {
    fixture seed seed
    qd_on_path
    local probe
    # bash fills COMPREPLY from qd's words, and the shell's files after --
    # shellcheck disable=SC2016  # expanded by the shell it is handed to
    probe='t() { COMP_WORDS=("$@"); COMP_CWORD=$((${#COMP_WORDS[@]} - 1)); COMPREPLY=(); _qd; echo "${COMPREPLY[*]}"; }
t qd sh; t qd show ke; t qd freq kern ra; t qd run -- un; complete -p qd'
    out="$(bash --norc --noprofile -c 'eval "$(qd completion bash)"; '"$probe" 2>&1)"
    assert_eq "$out" "show
kern
rack

complete -o default -F _qd qd"
    # and so with the bash-completion package's word splitting, where
    # REF@STORE and REF:TABLE stay one word
    local bc
    for bc in /usr/share/bash-completion/bash_completion \
              /usr/local/etc/profile.d/bash_completion.sh \
              /opt/homebrew/etc/profile.d/bash_completion.sh; do
        [ -f "$bc" ] || continue
        out="$(bash --norc --noprofile -c 'source "'"$bc"'"; eval "$(qd completion bash)"; '"$probe" 2>&1)"
        assert_contains "$out" "show
kern
rack"
        break
    done
    # zsh runs the same function through bashcompinit
    if command -v zsh > /dev/null 2>&1; then
        out="$(zsh -f -c 'eval "$(qd completion zsh)"; '"$probe" 2>&1)"
        assert_contains "$out" "show
kern
rack"
    fi
}

t_a_tab_at_a_real_bash_prompt() {
    # an interactive bash on a terminal, a real Tab: what a person sees
    qd_on_path
    "$PY" - "$PWD/bin" <<'EOF' > tab.out 2>&1 || fail "$(cat tab.out)"
import os, pty, select, sys, time
bindir = sys.argv[1]
pid, fd = pty.fork()
if pid == 0:
    os.environ["PATH"] = bindir + os.pathsep + os.environ["PATH"]
    os.environ["PS1"] = "$ "
    os.environ["TERM"] = "dumb"
    os.execvp("bash", ["bash", "--norc", "--noprofile", "-i"])
def read(secs):
    out, end = b"", time.time() + secs
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                out += os.read(fd, 4096)
            except OSError:
                break
    return out.decode("utf-8", "replace")
read(1)
os.write(fd, b'eval "$(qd completion bash)"\n')
read(2)
os.write(fd, b"qd comple\t")
seen = read(3)
os.write(fd, b"\x15exit\n")
read(1)
if "completion " not in seen:
    sys.exit("Tab did not complete qd comple: %r" % seen)
EOF
}

t_completion_is_on_help_and_in_the_docs() {
    assert_contains "$(qd --help)" "| completion bash|zsh"
    assert_contains "$(qd completion --help)" "eval"
    # shellcheck disable=SC2016  # the text, as the README shows it
    assert_contains "$(cat "$QD_DIR/README.md")" 'eval "$(qd completion bash)"'
    assert_contains "$(cat "$QD_DIR/docs/getting-started.md")" 'qd completion bash'
    qd_rc completion fish > /dev/null 2>&1
    assert_status "$QD_RC" 2
}

run_test "verbs, subcommands, options, choices"     t_verbs_subcommands_and_options
run_test "nothing after --, nothing from nonsense"  t_nothing_after_the_command_or_from_nonsense
run_test "runs, a run's columns, store names"       t_runs_columns_and_stores
run_test "the scripts, in bash and zsh"            t_the_scripts_complete_in_bash_and_zsh
run_test "a Tab at a real bash prompt"             t_a_tab_at_a_real_bash_prompt
run_test "on --help and in the docs"               t_completion_is_on_help_and_in_the_docs
finish
