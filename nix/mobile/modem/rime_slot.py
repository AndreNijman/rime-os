"""Which of the phone's two SIMs sitd uses: the tray, or a line on the eSIM chip. radio.nix puts this next to OmaMobile's
sitd, which only knows the tray.

The modem has two physical slots, 0 the eSIM chip and 1 the tray, and sitd speaks for the first logical slot. The modem
starts with the tray on it. `sim_slot = esim` in [network] asks the modem to put the eSIM chip there, before anything
waits for a SIM. With `tray`, the default, nothing is asked and nothing is sent.

The two messages' layouts are from Google's own library (read by OmaMobile), and were seen working on a Pixel 7 Pro with
the same modem. Of the answer only card states, lengths and slot numbers are read: never the EID or an ICCID."""
import os

GET_SLOT_STATUS = 0x024d
SET_SLOT_MAPPING = 0x0250
MODES = ('tray', 'esim')
ESIM_SLOT = int(os.environ.get('OMAMOBILE_ESIM_PHYSICAL_SLOT', '0'))
# A record: card state, ATR length and 33 bytes, EID length and 16 bytes, number of ports, then ports of 13 bytes
# (ICCID length and 10 bytes, logical slot or 0xff, active).
RECORD, EID_LENGTH, PORT = 105, 0x23, 0x35
UNMAPPED = 0xff
PAIRS = 4


def slots(payload):
    """[(card state, is an eSIM chip, has an enabled line, logical slot or None)], by physical slot. The records may be
    longer than ours on another phone, never shorter."""
    if not payload or not payload[0] or (len(payload) - 1) % payload[0]:
        raise RuntimeError('unexpected slot status layout')
    size = (len(payload) - 1) // payload[0]
    if size < RECORD:
        raise RuntimeError('unexpected slot status layout')
    found = []
    for at in range(1, len(payload), size):
        logical = payload[at + PORT + 11]
        found.append((payload[at], payload[at + EID_LENGTH] > 0, payload[at + PORT] > 0,
                      None if logical == UNMAPPED else logical))
    return found


def mapping(physical):
    """The first logical slot on `physical`, port 0. The other pairs stay zero."""
    return bytes([1, physical, 0]) + bytes(2 * (PAIRS - 1))


def choose(client, mode):
    """Before the SIM wait. Raises when the eSIM chip was asked for and can't be used: falling back to the tray would
    register another line than the one the owner chose."""
    if mode not in MODES:
        raise RuntimeError(f'sim_slot must be one of: {", ".join(MODES)}')
    if mode == 'tray':
        return
    now = slots(client.request(GET_SLOT_STATUS))
    if ESIM_SLOT >= len(now) or not now[ESIM_SLOT][1]:
        raise RuntimeError('sim_slot = esim, and the modem reports no eSIM chip')
    _, _, line, logical = now[ESIM_SLOT]
    if not line:
        # Only a hint: the wait for the SIM that follows is what decides.
        print('SIM slot: no line on the eSIM seems to be switched on (omamobile-esim profile list)', flush=True)
    if logical == 0:
        print('SIM slot: the eSIM, already chosen', flush=True)
        return
    try:
        client.request(SET_SLOT_MAPPING, mapping(ESIM_SLOT), timeout=30)
    except TimeoutError:
        # It may have been done all the same, so it isn't sent twice. The question below decides.
        print('SIM slot: no answer to the change', flush=True)
    if slots(client.request(GET_SLOT_STATUS))[ESIM_SLOT][3] != 0:
        raise RuntimeError('the modem did not switch to the eSIM; restart the phone before another try')
    print('SIM slot: switched to the eSIM', flush=True)


if __name__ == '__main__':
    # `rime-modem-look --esim`: the change alone, with the radio off. A restart of the phone undoes it.
    from sit import Sit
    choose(Sit(), 'esim')
