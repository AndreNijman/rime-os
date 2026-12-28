"""How numbers typed in Australia reach the modem, and that emergency numbers never do."""
import importlib
import os
import sys
import unittest

root = os.path.abspath(sys.argv.pop(1))
sys.path.insert(0, os.path.join(root, 'lib'))
os.environ['RIME_MODEM_COUNTRY'] = '61'
import carrier_apn
import rime_numbers
from sms_codec import number


class Australia(unittest.TestCase):
    def test_numbers_get_their_country_code(self):
        # 0491 570 006 and (08) 5550 xxxx are kept free for fiction by the ACMA.
        for typed, sent in {'0491 570 006': '+61491570006', '(08) 5550 1234': '+61855501234',
                            '+61 491 570 006': '+61491570006', '0011 64 21 555 123': '+6421555123',
                            '1300 975 707': '+611300975707', '13 12 00': '+61131200'}.items():
            self.assertEqual(number(typed, voice=True), sent)
        self.assertEqual(number('0491570006'), '+61491570006')

    def test_a_text_to_a_short_number_stays_as_it_is(self):
        self.assertEqual(number('131200'), '131200')

    def test_american_rules_do_not_apply(self):
        self.assertEqual(number('2025550123'), '2025550123')

    def test_emergency_numbers_are_refused_by_name(self):
        for typed in ('000', '0 0 0', '106', '112', '911'):
            with self.assertRaisesRegex(ValueError, 'emergency'):
                number(typed, voice=True)
        import service
        self.assertLessEqual({'000', '106', '112', '911'}, set(service.EMERGENCY))

    def test_carriers(self):
        for home, apn in {'50501': 'telstra.wap', '50503': 'live.vodafone.com'}.items():
            self.assertEqual(carrier_apn.lookup(home + '0000000017')['apn'], apn)


class Elsewhere(unittest.TestCase):
    def test_without_a_country_the_source_rules_hold(self):
        del os.environ['RIME_MODEM_COUNTRY']
        try:
            importlib.reload(rime_numbers)
            self.assertIsNone(rime_numbers.international('0491570006', True))
            self.assertEqual(rime_numbers.EMERGENCY, ())
        finally:
            os.environ['RIME_MODEM_COUNTRY'] = '61'
            importlib.reload(rime_numbers)


unittest.main(verbosity=1)
