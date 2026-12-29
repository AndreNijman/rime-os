"""rime-esim-practice: one whole round with a free test line on the eSIM chip, with the modem's radio off.

  rime-esim-practice          load the test line, switch it on, let the modem read it, switch it off, delete it
  rime-esim-practice clean    delete a test line that an unfinished round left behind

It shows that loading a line works on this phone before a real code is used, because a real one often works only once.
The phone needs Wi-Fi, the modem on, and omamobile-sitd stopped. Lines that were there before are never changed, and
while one of them is switched on the test line isn't switched on, because that would switch the other off.
No number of the phone or of a line is printed."""
import json
import os
import pathlib
import pty
import re
import subprocess
import sys

# Made for trying phones out: anyone may load it, as often as they like. It has no service behind it.
CODE = 'LPA:1$rsp.truphone.com$QRF-SPEEDTEST'
STATE = pathlib.Path(os.environ.get('RIME_ESIM_PRACTICE_STATE', '/var/lib/rime/esim-practice'))
HERE = os.path.dirname(os.path.realpath(__file__))


class Stop(Exception):
    pass


def private(text):
    """An error message without anything that could be a line's or the chip's number."""
    return re.sub(r'[0-9A-Fa-f]{10,}', '(number)', str(text))


def esim(*args, confirm=False, timeout=300):
    """omamobile-esim's result. `confirm` types the yes it wants on a terminal before it deletes a line."""
    command = ['omamobile-esim', *args]
    if confirm:
        read, write = os.pipe()
        pid, terminal = pty.fork()
        if pid == 0:
            os.dup2(write, 1)
            os.execvp(command[0], command)
        os.close(write)
        os.write(terminal, b'yes\n')
        with open(read) as f:
            out = f.read()
        os.waitpid(pid, 0)
        os.close(terminal)
    else:
        try:
            out = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, timeout=timeout).stdout
        except subprocess.TimeoutExpired:
            raise Stop(f'no answer to "{" ".join(args[:2])}"') from None
    result = None
    for line in out.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get('type') == 'lpa':
            result = message['payload']
    if result is None:
        raise Stop(f'"{" ".join(args[:2])}" gave no result')
    if result['code'] != 0:
        raise Stop(private(f'"{" ".join(args[:2])}" failed: {result.get("message")}: {result.get("data")}'))
    return result.get('data')


def lines():
    return {p['iccid']: p['profileState'] for p in esim('profile', 'list') or []}


def step(text):
    print(text, flush=True)


def look():
    done = subprocess.run(['rime-modem-look', '--esim'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
    if done.returncode:
        raise Stop('the modem could not look at the line: ' + private((done.stderr.strip().splitlines() or ['no reason'])[-1]))
    seen = dict(line.split(': ', 1) for line in done.stdout.splitlines() if ': ' in line)
    step(f'  radio: {seen.get("radio")}, SIM: {seen.get("SIM")}')
    if seen.get('radio') != 'off':
        raise Stop('the radio is not off')
    if seen.get('SIM') != 'ready':
        raise Stop('the modem does not see a ready SIM')


def clean(before):
    """Delete the one line that wasn't there before, and tell its server. Any other difference is left alone."""
    now = lines()
    new = [iccid for iccid in now if iccid not in before]
    if len(new) > 1:
        raise Stop('more than one new line on the chip; nothing deleted')
    if new:
        if now[new[0]] == 'enabled':
            esim('profile', 'disable', new[0], '1')
            step('  switched off')
        esim('profile', 'delete', new[0], confirm=True)
        step('  deleted')
        for notice in esim('notification', 'list') or []:
            if notice.get('iccid') != new[0]:
                continue
            try:
                esim('notification', 'process', '-r', str(notice['seqNumber']))
            except Stop as problem:
                step(f'  its server was not told ({problem}); that does no harm')
    if lines() != before:
        raise Stop('the lines on the chip are not as they were before')
    saved = STATE / 'before.json'
    saved.unlink(missing_ok=True)
    step('  the other lines are as they were')


def main(args):
    if args not in ([], ['clean']):
        print(__doc__)
        return 2
    if os.geteuid() != 0 and 'RIME_ESIM_PRACTICE_STATE' not in os.environ:
        raise Stop('run it as root')
    if subprocess.run(['systemctl', 'is-active', '--quiet', 'omamobile-sitd'], check=False).returncode == 0:
        raise Stop('omamobile-sitd is running; stop it first')
    saved = STATE / 'before.json'
    if args == ['clean']:
        if not saved.exists():
            step('Nothing to clean up.')
            return 0
        step('Clean up')
        clean(json.loads(saved.read_text()))
        return 0
    if saved.exists():
        raise Stop('an earlier round is unfinished; run "rime-esim-practice clean" first')

    before = lines()
    step(f'Lines on the chip: {len(before)}, switched on: {sum(s == "enabled" for s in before.values())}')
    # Kept until the end, so a round that is cut off can still be cleaned up.
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump(before, f)
        f.flush()
        os.fsync(f.fileno())
    failed = None
    try:
        step('1. Load the test line')
        esim('profile', 'download', '-a', CODE)
        now = lines()
        new = [iccid for iccid in now if iccid not in before]
        if len(new) != 1 or {i: s for i, s in now.items() if i in before} != before:
            raise Stop('the chip does not show exactly one new line')
        step('  loaded')
        if 'enabled' in before.values():
            step('2. Skipped: a line from before is switched on, and it stays on')
        else:
            step('2. Switch it on, and let the modem read it')
            esim('profile', 'enable', new[0], '1')
            if lines().get(new[0]) != 'enabled':
                raise Stop('the line did not switch on')
            look()
    except (Stop, subprocess.TimeoutExpired, OSError) as problem:
        failed = problem
        step(f'  FAILED: {private(problem)}')
    step('3. Take it off again')
    clean(before)
    if failed:
        raise Stop('the round failed; the chip is as it was before')
    step('PASS')
    return 0


if __name__ == '__main__':
    os.environ['PATH'] = HERE + os.pathsep + os.environ.get('PATH', '')
    try:
        sys.exit(main(sys.argv[1:]))
    except (Stop, subprocess.TimeoutExpired, OSError) as stop:
        print(f'STOP: {private(stop)}', file=sys.stderr)
        sys.exit(1)
