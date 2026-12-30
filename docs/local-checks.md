# Checking a change on your own computer

```
tools/check.sh              everything that differs from origin/main: committed, uncommitted and new files
tools/check.sh --list       what would run, and why
tools/check.sh FILE...      as if only these files had changed
tools/check.sh --slow       also the suites that take more than three minutes
tools/check.sh --budget 60  start no more suites after 60 seconds, and list the ones left
tools/check.sh --nix        also name the flake checks whose derivation your change moves
tools/check.sh --all        every suite and crate
```

It is for quick feedback. CI still runs everything, and nothing here decides what CI runs.

## What it runs

In this order, the quick things first:

1. A parser over each changed shell, Python, TOML, JSON, JavaScript and Nix file, and `shellcheck` over shell scripts.
2. The test suites that name a changed file, walk a directory that holds one, or opened it when they were traced.
3. `cargo test` for the changed crates and every crate that depends on them, and `clippy` on the changed ones. Crates
   whose source names or compiles in a changed file outside the workspace count too.
4. The suites that drive a program from `rimed/`, when a crate of that program changed.

No list of paths is kept by hand. The rules read the suites, the crates and `.github/workflows`, because every
hand-written selector this repository had has at some point skipped the suite a change was about.

`tools/check/reads.tsv` holds what the text of a suite does not show: files that it opens through a variable, a helper
or a program. It only ever adds a suite. After writing or changing one, refresh its line on a Linux computer with
`strace`:

```
tools/check.sh --trace tests/test-rime-thing.sh
```

## What it does not run

The end of the output names every suite, step and build that your change touches and that did not run, with the reason:

- suites that CI runs as root or in a Fedora container;
- suites that would start the real session services. A suite can also say so itself, with a line
  `# check.sh: only in CI: REASON`;
- steps written directly in a workflow, the flake checks, the image build and the Android build;
- suites that take more than three minutes, unless the change names their own files;
- suites that skipped themselves because a program or device is missing here.

Exit status 0 means that nothing that ran failed. It does not mean that everything passed.

## Isolation

A suite gets its own process list, `/tmp`, `/run/user` and home directory. There is no display, graphics card,
sound or input device, no system bus and no user bus, and `sudo` cannot become root, so a suite cannot open a window,
reach your session or change your system. The repository is an overlay, so what a suite writes in it is thrown away.
The network is the computer's own.
This needs unprivileged user namespaces. Without them the tool runs no suite and says so.

A suite that fails runs once more on the commit you started from. When it fails there in the same way it is marked
`SAME`: this computer cannot run it, and it says nothing about your change. If it drives a program from `rimed/`, that
commit's programs are built first, which takes about a minute. The result is kept for as long as you stay on that commit.
`--no-base` skips the comparison.

A failure that is not there without your change is run once more. If it passes then, it is marked `FLAKY` and listed
at the end with its log. It counts as neither passed nor failed. If it fails again, the starting commit gets a
second run too, because a test that fails now and then can pass there by luck.

On Rime (NixOS) the compiler, `shellcheck` and the few other programs that are missing come from the nixpkgs that
`flake.lock` pins. Nothing is installed.

## Flake checks

`--nix` evaluates every flake check with and without your change and names the ones whose derivation differs, so you
can build only those. It builds nothing itself. It is slow: about 20 minutes, twice that the first time on a
commit, and up to 20 GB of memory. For a small Nix edit it is usually quicker to build the one check you have in mind.

## Rust builds

The tool compiles the tests of a whole workspace and then runs only those of the crates it chose. `cargo test -p rime`
looks smaller but is slower: cargo then picks other features for the shared dependencies and compiles them again.

The nixpkgs compiler links with GNU ld, which is most of the wait after a small edit. The tool links with mold through
a variable that only that compiler reads. For your own `cargo` commands on NixOS, with mold on `PATH`:

```
export NIX_CFLAGS_LINK_x86_64_unknown_linux_gnu=-fuse-ld=mold
```

cargo does not recompile anything because of it, and `nix build` and the release builds never see it.
