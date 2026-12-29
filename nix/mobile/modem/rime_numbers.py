"""Phone numbers as people in the phone's country type them. radio.nix puts this next to OmaMobile's sitd, whose own
rules are North America's. RIME_MODEM_COUNTRY is the calling code; without it nothing here applies."""
import os
import re

COUNTRY = os.environ.get('RIME_MODEM_COUNTRY', '')
# Numbers that are emergency calls whether or not a SIM is in. sitd refuses to place them as ordinary calls.
# Australia: 000, and 106 for text telephones (Telecommunications Numbering Plan 2025).
EMERGENCY = {'61': ('000', '106')}.get(COUNTRY, ())


class EmergencyNumber(RuntimeError, ValueError):
    """A ValueError as for any number that can't be called, and a RuntimeError because sitd shows only their text."""


def international(value, voice):
    """value (digits, maybe with a plus) with its country code, or None if the country's rules don't say."""
    if COUNTRY != '61':
        return None
    if re.fullmatch(r'0011[1-9]\d{6,14}', value):
        return '+' + value[4:]
    if re.fullmatch(r'0[2-478]\d{8}', value):
        return '+61' + value[1:]
    # 13, 1300 and 1800 numbers take calls. As a text's destination they are the sender's own business.
    if voice and re.fullmatch(r'1[38]00\d{6}|13[1-9]\d{3}|180\d{4}', value):
        return '+61' + value
    return value
