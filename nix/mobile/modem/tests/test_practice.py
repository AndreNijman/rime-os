"""rime-esim-practice against a made-up eSIM chip: a stand-in omamobile-esim that keeps its lines in a file."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

PRACTICE = os.path.abspath(sys.argv.pop(1))
OLD = '8900000000000000001'
NEW = '8900000000000000002'

CHIP = f'''#!{sys.executable}
import json, os, sys
chip = os.environ['CHIP']
s = json.load(open(chip))
a = sys.argv[1:]
s['asked'].append(a)
code, data = 0, None
def note(op, iccid):
    s['notes'].append(dict(seqNumber=len(s['asked']), profileManagementOperation=op, iccid=iccid))
fail = s['fail'] == ' '.join(a[:2])
if fail:
    code, data = -1, 'no luck with {NEW}'
elif a[:2] == ['profile', 'list']:
    data = [dict(iccid=i, profileState=st) for i, st in s['lines'].items()]
elif a[:2] == ['profile', 'download']:
    s['lines']['{NEW}'] = 'disabled'; note('install', '{NEW}')
    if s['cut']:
        json.dump(s, open(chip, 'w')); os.kill(os.getppid(), 9); sys.exit(1)
elif a[:2] == ['profile', 'enable']:
    for i in s['lines']: s['lines'][i] = 'disabled'
    s['lines'][a[2]] = 'enabled'; note('enable', a[2])
elif a[:2] == ['profile', 'disable']:
    s['lines'][a[2]] = 'disabled'; note('disable', a[2])
elif a[:2] == ['profile', 'delete']:
    t = os.open('/dev/tty', os.O_RDWR)
    os.write(t, b'Type yes: ')
    if os.read(t, 100) != b'yes\\n': sys.exit(1)
    del s['lines'][a[2]]; note('delete', a[2])
elif a[:2] == ['notification', 'list']:
    data = s['notes']
elif a[:3] == ['notification', 'process', '-r']:
    s['notes'] = [n for n in s['notes'] if n['seqNumber'] != int(a[3])]
json.dump(s, open(chip, 'w'))
print(json.dumps(dict(type='progress', payload=dict(code=0, message='x', data=None))))
print(json.dumps(dict(type='lpa', payload=dict(code=code, message='x', data=data))))
sys.exit(1 if fail else 0)
'''
LOOK = '#!/bin/sh\necho "radio: ${RADIO:-off}"\necho "SIM: ${SIM:-ready}"\n'


class Practice(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in (('omamobile-esim', CHIP), ('rime-modem-look', LOOK), ('systemctl', '#!/bin/sh\nexit ${SITD:-3}\n')):
            (self.dir / name).write_text(text.replace('#!/bin/sh', '#!' + os.environ['SHELL_PATH']))
            (self.dir / name).chmod(0o755)
        self.chip = self.dir / 'chip.json'
        self.notes = [dict(seqNumber=900, profileManagementOperation='install', iccid=OLD)]

    def fill(self, lines=None, fail='', cut=False):
        self.lines = {OLD: 'disabled'} if lines is None else lines
        self.chip.write_text(json.dumps(dict(lines=self.lines, notes=self.notes, asked=[], fail=fail, cut=cut)))

    def practice(self, *args, **env):
        env = dict(os.environ, CHIP=str(self.chip), RIME_ESIM_PRACTICE_STATE=str(self.dir / 'state'), **env)
        env['PATH'] = f'{self.dir}:{env["PATH"]}'
        done = subprocess.run([sys.executable, PRACTICE, *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=30, start_new_session=True)
        self.assertNotRegex(done.stdout, r'\d{10}')
        return done.returncode, done.stdout, json.loads(self.chip.read_text())

    def untouched(self, chip):
        self.assertEqual((chip['lines'], chip['notes']), (self.lines, self.notes))
        self.assertFalse([a for a in chip['asked'] if OLD in a])

    def asked(self, chip, what):
        return [a for a in chip['asked'] if ' '.join(a[:2]) == what]

    def test_a_whole_round(self):
        self.fill()
        code, out, chip = self.practice()
        self.assertEqual((code, out.splitlines()[-1]), (0, 'PASS'), out)
        self.assertEqual(len(self.asked(chip, 'profile enable')), 1)
        self.untouched(chip)

    def test_a_line_that_is_on_stays_on(self):
        self.fill({OLD: 'enabled'})
        code, out, chip = self.practice()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.asked(chip, 'profile enable'), [])
        self.untouched(chip)

    def test_no_internet(self):
        self.fill(fail='profile download')
        code, out, chip = self.practice()
        self.assertEqual(code, 1)
        self.assertIn('FAILED', out)
        self.assertEqual(self.asked(chip, 'profile delete'), [])
        self.untouched(chip)

    def test_the_modem_sees_no_sim_or_the_radio_is_on(self):
        for env in (dict(SIM='absent'), dict(RADIO='on')):
            self.fill()
            code, out, chip = self.practice(**env)
            self.assertEqual(code, 1)
            self.assertNotIn('PASS', out)
            self.untouched(chip)

    def test_cut_off_and_cleaned_up(self):
        self.fill(cut=True)
        self.assertNotEqual(self.practice()[0], 0)
        code, out, chip = self.practice()
        self.assertEqual((code, 'rime-esim-practice clean' in out), (1, True))
        self.assertIn(NEW, chip['lines'])
        code, out, chip = self.practice('clean')
        self.assertEqual(code, 0, out)
        self.untouched(chip)
        self.assertIn('Nothing', self.practice('clean')[1])

    def test_server_not_told(self):
        self.fill(fail='notification process')
        code, out, chip = self.practice()
        self.assertEqual(code, 0, out)
        self.assertIn('does no harm', out)
        self.assertEqual(chip['lines'], self.lines)

    def test_not_while_sitd_runs(self):
        self.fill()
        code, _, chip = self.practice(SITD='0')
        self.assertEqual((code, chip['asked']), (1, []))


if __name__ == '__main__':
    unittest.main()
