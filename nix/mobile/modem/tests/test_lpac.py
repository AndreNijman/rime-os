"""The real lpac over the stdio driver: it asks for the chip's lines and prints them. The chip's answer is made up."""
import json
import os
import subprocess
import sys
import unittest

LPAC = sys.argv.pop(1)
# ProfileInfoListResponse with one line: state enabled, provider "Test".
LINE = bytes.fromhex('E319' '5A0A98100000000000000010' '9F700101' '910454657374' '950102')
LINES = bytes([0xBF, 0x2D, len(LINE) + 2, 0xA0, len(LINE)]) + LINE


class Lpac(unittest.TestCase):
    def test_lines(self):
        proc = subprocess.Popen([LPAC, 'profile', 'list'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
                                env=dict(os.environ, LPAC_APDU='stdio', LPAC_HTTP='curl'))
        asked, result = [], None
        for line in proc.stdout:
            message = json.loads(line)
            if message['type'] != 'apdu':
                result = message
                continue
            func = message['payload']['func']
            asked.append(func)
            answer = {'ecode': 1 if func == 'logic_channel_open' else 0}
            if func == 'transmit':
                answer['data'] = (LINES + b'\x90\x00').hex()
            proc.stdin.write(json.dumps({'type': 'apdu', 'payload': answer}) + '\n')
        proc.stdin.close()
        proc.wait(10)
        self.assertEqual(asked[:2], ['connect', 'logic_channel_open'])
        self.assertIn('transmit', asked)
        self.assertEqual(result['payload']['code'], 0, result)
        self.assertEqual([(p['serviceProviderName'], p['profileState']) for p in result['payload']['data']], [('Test', 'enabled')])

    def test_it_can_check_who_it_talks_to(self):
        with open(os.path.join(os.path.dirname(LPAC), '../lib/lpac/driver/driver_http_curl.so'), 'rb') as f:
            self.assertIn(b'LPAC_HTTP_TRUST_STORE', f.read())


if __name__ == '__main__':
    unittest.main()
