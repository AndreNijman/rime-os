# told.sh PID KIND: tells the shell which app is closed for want of memory, and what it was doing: "<app id> <kind>", the
# newest last. labwc lists the apps (../labwc/last-used.patch), the shell shows the notice and keeps the app's card.
cd "$XDG_RUNTIME_DIR/rime-mobile" || exit 0
app=$(sed -n "s/^$1 //p" last-used | head -n 1)
if [ -n "$app" ]; then printf '%s %s\n' "$app" "$2" >> closed-for-memory; fi
