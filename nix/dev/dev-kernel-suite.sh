# dev-kernel-suite.sh dev-kernel-quick.py: when is a complete build needed, and is the quick one right?
# A fake kernel: two built-in files, one of them including a third, and a module of two files. The commands are real.
set -u
quick=$(realpath "$1")
work=$(realpath "$(mktemp -d)")
trap 'rm -rf "$work"' EXIT
S=$work/source B=$work/build
mkdir -p "$S"/{a,m} "$B"/{a,m,scripts/basic}
fail() { echo "FAIL: $*"; exit 1; }

# fixdep's part that matters here: the new .cmd names the source and everything it read
cat > "$B/scripts/basic/fixdep" <<'F'
#!/bin/sh
echo "savedcmd_$2 := $3"
echo
src=$(tr -d '\\\n' < "$1" | cut -d: -f2 | awk '{print $1}')
echo "source_$2 := $src"
echo
echo "deps_$2 := \\"
tr -d '\\\n' < "$1" | cut -d: -f2 | tr ' ' '\n' | sed '/^$/d; s/$/ \\/'
F
chmod +x "$B/scripts/basic/fixdep"
echo 'int one(void) { return 1; }' > "$S/a/one.c"
printf '#include "part.c"\nint two(void) { return part(); }\n' > "$S/a/two.c"
echo 'static int part(void) { return 2; }' > "$S/a/part.c"
echo '#define X 3' > "$S/a/head.h"
echo 'int mod1(void) { return 1; }' > "$S/m/mod1.c"
echo 'int mod2(void) { return 2; }' > "$S/m/mod2.c"
cd "$B" || exit 1
complete() {
  local o d f c
  for o in a/one a/two m/mod1 m/mod2; do
    d=${o%/*} f=${o#*/}
    c="cc -Wp,-MMD,$d/.$f.o.d -c -o $o.o $S/$o.c"
    sh -c "$c" || fail "the fake build"
    scripts/basic/fixdep "$d/.$f.o.d" "$o.o" "$c" > "$d/.$f.o.cmd"
  done
  printf 'm/mod1.o\nm/mod2.o\n' > m/mod.mod
  echo 'savedcmd_m/mod.o := ld -r -o m/mod.o @m/mod.mod' > m/.mod.o.cmd
  ld -r -o m/mod.o @m/mod.mod
  rm -f built-in.a vmlinux.a
  ar cDPrST built-in.a a/one.o a/two.o
  cp built-in.a vmlinux.a
  echo m/mod.o > modules.order
  [ -e .config ] || echo CONFIG_A=y > .config
  python3 "$quick" "done" "$S" "$B" state.json 2 || fail "done"
}
# expect WHAT RC STDOUT
expect() {
  local out rc=0
  out=$(python3 "$quick" check "$S" "$B" state.json 2 2> err) || rc=$?
  [ "$rc:$out" = "$2:$3" ] || { cat err; fail "$1: exit $rc '$out', not $2 '$3'"; }
  echo "ok: $1"
}
value() { nm -S "$1" | awk -v s="$2" '$4 == s { print $2 }'; }

expect "no build yet" 3 ""
complete
expect "nothing changed" 0 nothing
echo 'swap' > "$S/a/.one.c.swp"
expect "an editor's swap file" 0 nothing

before=$(value a/one.o one)
echo 'int one(void) { volatile int x = 5; return x * x + x; }' > "$S/a/one.c"
touch -d '2020-01-01' built-in.a modules.order
expect "a built-in .c file" 0 link
[ "$(value a/one.o one)" != "$before" ] || fail "one.o was not compiled again"
[ built-in.a -nt "$S/a/head.h" ] || fail "built-in.a not marked"
[ modules.order -ot "$S/a/head.h" ] || fail "modules.order marked for a built-in file"
[ ! -e a/.one.o.d ] || fail "the dependency file was left"

complete
echo 'int mod2(void) { return 2; } int mod3(void) { return 3; }' > "$S/m/mod2.c"
touch -d '2020-01-01' built-in.a
expect "a file of a module of two" 0 link
nm m/mod.o | grep -q ' T mod3$' || fail "m/mod.o was not linked again"
[ built-in.a -ot "$S/a/head.h" ] || fail "built-in.a marked for a module"

complete
printf '#include "head.h"\nint one(void) { return X; }\n' > "$S/a/one.c"
expect "a new #include" 0 link
grep -q head.h a/.one.o.cmd || fail "the new dependency was not recorded"

complete
echo 'static int part(void) { return 4; }' > "$S/a/part.c"
expect "a .c file that another object includes" 3 ""
complete
echo '#define X 4' > "$S/a/head.h"
expect "a header" 3 ""
complete
echo 'int new(void) { return 0; }' > "$S/a/new.c"
expect "a new file" 3 ""
rm "$S/a/new.c"
complete
rm "$S/a/head.h"
expect "a deleted file" 3 ""
echo 'int one(void) { return 1; }' > "$S/a/one.c"
complete
echo CONFIG_A=n > .config
expect "another config" 3 ""
complete
touch -d '2019-01-01' "$S/a/one.c"
expect "an older file put back" 0 link
complete
echo 'broken(' > "$S/a/one.c"
expect "a file that does not compile" 1 ""
expect "still broken: not taken for built" 1 ""
echo "suite passed"
