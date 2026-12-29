"""The choice between the tray and the eSIM, with the real sitd and the simulated modem."""
import json
import os
import sys
import time
import unittest

root = os.path.abspath(sys.argv.pop(1))
os.chdir(os.path.join(root, 'test'))
sys.path.insert(0, os.getcwd())
import test_sim


class Slot(test_sim.SimulatorTests):
    def run_sitd(self, mode, *sim_args, until, seconds=25):
        if mode:
            conf = self.dir / 'modem-sit.conf'
            conf.write_text(conf.read_text().replace('[network]', f'[network]\nsim_slot = {mode}\n', 1).replace('sim_timeout = 20', 'sim_timeout = 3'))
        self.start(*sim_args)
        log = self.dir / 'daemon.log'
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and until not in log.read_text():
            time.sleep(.1)
        self.assertIn(until, log.read_text())
        lines = [json.loads(line) for line in self.transcript.read_text().splitlines()]
        self.assertEqual([e for e in lines if e.get('violation')], [])
        asked = [e['id'] for e in lines if e.get('type') == 'req']
        on = [e for e in lines if e.get('cmd') == 'AT+CFUN=1']
        return asked, on

    def test_the_tray_asks_nothing(self):
        asked, _ = self.run_sitd(None, '--esim', 'on', until='Startup: radio state')
        self.assertFalse({0x024d, 0x0250} & set(asked))

    def test_the_esim_comes_first(self):
        asked, _ = self.run_sitd('esim', '--esim', 'on', until='Startup: radio state')
        self.assertEqual(asked.count(0x0250), 1)
        self.assertLess(asked.index(0x0250), asked.index(0x0200))

    def test_no_chip_never_falls_back_to_the_tray(self):
        asked, on = self.run_sitd('esim', until='the modem reports no eSIM chip')
        self.assertNotIn(0x0250, asked)
        self.assertEqual(on, [])

    def test_a_modem_that_does_not_switch(self):
        asked, on = self.run_sitd('esim', '--esim', 'on', '--esim-stuck', until='did not switch to the eSIM')
        self.assertEqual(asked.count(0x0250), 1)
        self.assertEqual(on, [])

    def test_no_line_switched_on(self):
        _, on = self.run_sitd('esim', '--esim', 'off', until='No ready USIM within')
        self.assertEqual(on, [])


# Only the tests above, not the ones they inherit from.
for name in dir(test_sim.SimulatorTests):
    if name.startswith('test_') and name not in Slot.__dict__:
        setattr(Slot, name, None)
del test_sim.SimulatorTests

if __name__ == '__main__':
    unittest.main()
