#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Local harness code (qemu:U97); not QEMU source.  See README.md.
#
# Usage: run.sh OUT   (run from the QEMU worktree root; OUT must not exist)
# Environment: B (configured -Dpxdgen=enabled build whose source dir is
# this worktree), T (LLVM toolchain), V (pxdgen venv).
set -u
OUT=${1:?usage: run.sh OUT}
: "${B:?}" "${T:?}" "${V:?}"
SRC=$(pwd)
H=.agents/tests/pxdgen/u97
SPEC=scripts/pxdgen-glib-2.0.txt
CLASS='common=qom/object.c,@libqom.a.p/,!CONFIG_SOFTMMU'
CLASS="$CLASS,!COMPILING_SYSTEM_VS_USER,!CPU_DEFS_H,!COMPILING_PER_TARGET"
PYINC=$($V/bin/python -c \
    'import sysconfig; print(sysconfig.get_paths()["include"])')
fails=0

[ -e "$OUT" ] && { echo "run.sh: $OUT exists"; exit 2; }
mkdir -p "$OUT"
check() {
    if [ "$1" = 0 ]; then
        echo "PASS $2"
    else
        echo "FAIL $2"
        fails=$((fails + 1))
    fi
}

# gen DIR SPEC: generate a tree with the library mode
gen() {
    PYTHONDONTWRITEBYTECODE=1 python3 scripts/pxdgen-gen.py \
        --pxdgen $V/bin/pxdgen --libclang $T/lib \
        --compdb $B/compile_commands.json \
        --source-root "$SRC" --build-root $B --class "$CLASS" \
        --library glib-2.0 --spec "$2" \
        --output-dir "$1/pyqemu/glib-2.0" --stamp "$1/pxd-glib-2.0.sha256" \
        > "$1.log" 2>&1
}

# 1. Generation, twice: the consumer subset, repeat-identical stamp
gen "$OUT/a" $SPEC; check $? "gen a"
gen "$OUT/b" $SPEC; check $? "gen b"
cmp -s "$OUT/a/pxd-glib-2.0.sha256" "$OUT/b/pxd-glib-2.0.sha256"
check $? "stamp repeat-identical"
(cd "$OUT/a/pyqemu/glib-2.0" && find . -type f | sed 's|^\./||' | sort) \
    > "$OUT/files.txt"
diff -u $H/expected-files.txt "$OUT/files.txt"; check $? "file list"
echo "stamp: $(sha256sum < "$OUT/a/pxd-glib-2.0.sha256")"

# 2. Declaration-set check of the subset against the umbrella parses
set -- $(grep -E '^(umbrella|define|exclude|header)=' $SPEC | sed 's/^/--/')
PYTHONPATH=$T/python PYTHONDONTWRITEBYTECODE=1 $V/bin/python \
    .agents/tests/pxdgen/u63/declcheck.py --scriptroot . --src "$SRC" \
    --build $B --libclang $T/lib "$@" --tree "$OUT/a/pyqemu/glib-2.0"
check $? "declcheck"

# 3. Filter cases
{ cat $SPEC; echo header=glib/glib-autocleanups.h; } > "$OUT/f1.txt"
gen "$OUT/f1" "$OUT/f1.txt"
grep -q 'glib/glib-autocleanups.h is both a header and excluded' "$OUT/f1.log"
check $? "excluded header rejected"
{ grep -v '^header=' $SPEC; echo header=glib-unix.h; } > "$OUT/f2.txt"
gen "$OUT/f2" "$OUT/f2.txt"
grep -q 'glib-unix.h is not reached by the umbrellas' "$OUT/f2.log"
check $? "unreached header rejected"
{ grep -v '^header=' $SPEC; echo header=glib/gmacros.h; } > "$OUT/f3.txt"
gen "$OUT/f3" "$OUT/f3.txt" && [ ! -s "$OUT/f3/pxd-glib-2.0.sha256" ] &&
    [ -z "$(find "$OUT/f3/pyqemu/glib-2.0" -type f)" ]
check $? "macro-only header allowed, empty tree"

# 4. Consumer stub: cimport + C under qemu/osdep.h (anchor flags, -Werror)
for m in stub poison; do
    $V/bin/cython -3 -I "$OUT/a/pyqemu/glib-2.0" -I $B/pxd/arm-softmmu \
        -o "$OUT/$m.c" $H/$m.pyx > "$OUT/$m.cython.log" 2>&1
    check $? "cython $m"
    LC_ALL=C PYTHONDONTWRITEBYTECODE=1 python3 $H/ccstub.py --build $B \
        --pyinc "$PYINC" --output "$OUT/$m.o" "$OUT/$m.c" \
        > "$OUT/$m.cc.log" 2>&1
    echo "$? " > "$OUT/$m.rc"
done
FLOOR="Not available before 2.74"
[ "$(cat "$OUT/stub.rc")" = "0 " ]; check $? "cc stub (osdep)"
[ "$(cat "$OUT/poison.rc")" != "0 " ] &&
    grep -q "attempt to use poisoned 'g_slist_sort'" "$OUT/poison.cc.log" &&
    grep -q "'g_ptr_array_new_null_terminated' is deprecated: $FLOOR" \
        "$OUT/poison.cc.log"
check $? "cc poison rejected (poisoned + post-2.66)"

echo "run.sh: $fails failed"
[ $fails = 0 ]
