def greeter_ready(machine):
    """Wait until the greeter on screen now has loaded: from then on it takes what is typed.

    Its process is not enough. Everything a VM test's guest logs also goes to the serial console, some 290 lines a
    second, and a program that logs waits while that is behind. COSMIC's first-login assistant and its portal write
    thousands of lines when their compositor goes away, so the greeter after a COSMIC logout loaded in 0.3 to 14.8 s
    (ten rounds of Nix run 52561619502). The ninth took 14.2 s, the password was typed 8 s in, and nobody logged in.
    """
    log = (
        "for p in $(pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'); do"
        " journalctl -b -q --no-pager -o cat _PID=$p; done"
    )
    machine.wait_until_succeeds(f"({log}) | grep -F 'rime-greet: sessions '", timeout=180)
    # The surface on screen, with the keyboard.
    machine.sleep(8)
