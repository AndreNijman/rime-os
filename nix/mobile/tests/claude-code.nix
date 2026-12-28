# mobile-claude-code: `claude` starts in a terminal of the phone's size and takes Shift+Tab. No network and no account:
# the key is made up and its server does not exist.
{ pkgs, self, machine ? self.nixosConfigurations.rime-mobile }:

let
  inherit (pkgs) lib;
  # It calls the last three: git for projects, wl-copy to copy the sign-in link, xdg-open to open it in the browser.
  tools = map
    (name: lib.findFirst (p: lib.getName p == name) (throw "the phone has no ${name}") machine.config.environment.systemPackages)
    [ "claude-code" "git" "wl-clipboard" "xdg-utils" ];
in
pkgs.runCommand "rime-mobile-claude-code" { nativeBuildInputs = [ pkgs.tmux ] ++ tools; } ''
  export HOME=$PWD/home LANG=C.UTF-8
  mkdir -p home/work
  for tool in git wl-copy xdg-open; do command -v $tool; done
  claude --version | grep -F ${lib.escapeShellArg machine.pkgs.claude-code.version}

  # A key counts as approved by its last 20 characters.
  cat > home/.claude.json <<EOF
  {"hasCompletedOnboarding": true, "theme": "dark",
   "projects": {"$HOME/work": {"hasTrustDialogAccepted": true}},
   "customApiKeyResponses": {"approved": ["-ant-check-not-a-key"], "rejected": []}}
  EOF

  # Console above the on-screen keyboard: 46 columns, 28 rows.
  export TMUX_TMPDIR=$PWD ANTHROPIC_API_KEY=sk-ant-check-not-a-key ANTHROPIC_BASE_URL=http://127.0.0.1:9
  export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
  tmux -f /dev/null new-session -d -x 46 -y 28 -c "$HOME/work" "claude; sleep 60"
  screen() { tmux capture-pane -p; }
  until_shown() { # what for, a command
    for _ in $(seq 60); do if eval "$2"; then return; fi; sleep 1; done
    echo "not within a minute: $1"; screen; exit 1
  }
  until_shown "the prompt" 'screen | grep -q "Claude Code v" && screen | grep -q "mode on"'
  before=$(screen | grep "mode on\|edits on")
  screen
  tmux send-keys BTab
  until_shown "another mode after Shift+Tab" '[ "$(screen | grep "mode on\|edits on")" != "$before" ]'
  screen
  tmux kill-server
  touch $out
''
