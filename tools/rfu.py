
import gzip
import numpy as np
from collections import namedtuple

FS          = 20e6                        # default sample rate
CENTER      = 2441.36e6                   # default tuner centre (both channels in band)
CHANNELS    = (2426.200e6, 2456.521e6)    # channel 0, channel 1
CHIP_RATE   = 9.596e6                     # 2 chips per bit

SYNC        = bytes.fromhex("90aec7")
HOST_LEN    = 42                          # frame bytes, host
CLIENT_LEN  = 40                          # frame bytes, client
CRC_POLY    = 0x864CFB
CRC_INIT    = 0x864CFB

MARGIN      = 150                         # samples around a burst for demodulation


# Precalculate CRC table and scrambler bitstream, they never change

def _crc_table():
    table = []
    for byte in range(256):
        crc = byte << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1000000 | CRC_POLY
        table.append(crc)
    return table

CRC_TABLE = _crc_table()


def crc24(data, crc=CRC_INIT):
    """Frame CRC: MSB first, no final xor."""
    for byte in data:
        crc = ((crc << 8) & 0xFFFFFF) ^ CRC_TABLE[(crc >> 16) ^ byte]
    return crc


def _keystream(nbytes):
    """x^11 + x^9 + 1, seeded at byte +3; byte +3 is in clear, so drop its key byte."""
    bits = [0] * 10 + [1]
    while len(bits) < (nbytes + 1) * 8:
        bits.append(bits[-9] ^ bits[-11])
    return np.packbits(np.array(bits[:(nbytes + 1) * 8], np.uint8))[1:]

KEYSTREAM = _keystream(256)


def descramble(payload):
    """Frame bytes +4..L-4: on air <-> clear text (same operation both ways)."""
    return bytes(np.frombuffer(payload, np.uint8) ^ KEYSTREAM[:len(payload)])

scramble = descramble


def open_iq(path, mode="rb"):
    return gzip.open(path, mode) if path.endswith(".gz") else open(path, mode)

def to_complex(raw):
    # Converts an array of int8 I/Q bytes into complex64, normalized to (-1..1)"""
    r = np.frombuffer(raw, np.int8).astype(np.float32) / 128
    return (r[0::2] + 1j * r[1::2]).astype(np.complex64)

def read_iq(path, chunk=1 << 22, overlap=40000):
    """
    Yield (start, x, core) windows: x starts at absolute sample `start`, and
    only bursts starting in x[core[0]:core[1]] belong to it. The 2 ms
    overlap is longer than any burst, so none is cut at a border.
    """
    with open_iq(path) as f:
        x = to_complex(f.read(2 * (chunk + overlap)))
        start = 0
        core0 = 0
        while core0 < len(x):
            core1 = min(core0 + chunk, len(x))
            yield start, x, (core0, core1)
            cut = max(0, core1 - overlap)
            x = np.concatenate([x[cut:], to_complex(f.read(2 * chunk))])
            start += cut
            core0 = core1 - cut


# Power estimation and burst finding, so we don't have to try to decode the whole thing

def channel_power(x, off, fs=FS):
    """Power in +-2.5 MHz around `off` (49-tap band-pass), averaged over 2 us."""
    k = np.arange(-24, 25)
    h = np.sinc(k * 2 * 2.5e6 / fs) * np.hamming(49)
    h = h / h.sum() * np.exp(2j * np.pi * off / fs * k)
    p = np.abs(np.convolve(x, h.astype(np.complex64), "same")) ** 2
    n = int(2e-6 * fs)
    c = np.concatenate([[0.0], np.cumsum(p, dtype=np.float64)])
    avg = (c[n:] - c[:-n]) / n
    return np.concatenate([np.zeros(n // 2), avg, np.zeros(n - n // 2 - 1)])


def find_bursts(x, off, fs=FS, threshold_db=12, min_us=50):
    """
    [(start, end)] sample ranges with a burst on channel `off`.
    Noise floor = 25th percentile of the power, ignoring zeroed samples
    (rfuclean.py output). Dips < 10 us are bridged, bursts < min_us dropped.
    """
    p = channel_power(x, off, fs)
    live = p[::16]
    live = live[live > 0]
    if len(live) == 0:
        return []
    on = p > np.percentile(live, 25) * 10 ** (threshold_db / 10)

    edges = np.diff(on.astype(np.int8))
    starts = list(np.flatnonzero(edges == 1) + 1)
    ends = list(np.flatnonzero(edges == -1) + 1)
    if on[0]:
        starts.insert(0, 0)
    if on[-1]:
        ends.append(len(on))

    bursts = []
    for s, e in zip(starts, ends):
        if bursts and s - bursts[-1][1] < 10e-6 * fs:
            bursts[-1][1] = e
        else:
            bursts.append([s, e])
    return [(s, e) for s, e in bursts
            if e - s >= min_us * 1e-6 * fs and s >= MARGIN and e + MARGIN <= len(x)]


# demodulation stuff. mostly claude's work

# fc carrier (Hz from centre), t0 first chip edge (samples into z),
# T chip length (samples), bits, snr (dB)
Demod = namedtuple("Demod", "fc t0 T bits snr")

# This uses FFT to detect the power peak, which tells us where the carrier is
# (since we have a good estimate but it's always off due to oscillator drift)
# After that, we shift frequency and use a low pass filter (windowed sinc)
# Then we decode ASK using some threshold comparison (using some energy percentiles)
# and we sample the resulting wave to get a bit seq (to then manchester-decode)
# The sampling is quite tricky, it went for a bit of a bruteforce trying to
# guess the right sampling offset as well as frequency, using least squares as heuristic

def demodulate(z, off, fs=FS):
    """One burst (with MARGIN samples each side) -> Demod, or None."""
    z = z.astype(np.complex128)
    z -= z.mean()                                   # HackRF DC spike
    n = np.arange(len(z))

    # carrier: FFT peak within 1.5 MHz of `off`
    N = 1 << 14
    seg = z[:N] * np.exp(-2j * np.pi * off / fs * n[:N])
    F = np.fft.fftfreq(N, 1 / fs)
    S = np.abs(np.fft.fft(seg, N))
    S[np.abs(F) > 1.5e6] = 0
    fc = off + F[np.argmax(S)]

    # envelope: to 0 Hz, 7 MHz low-pass, magnitude
    z = z * np.exp(-2j * np.pi * fc / fs * n)
    h = np.sinc(np.arange(-10, 11) * 2 * 7e6 / fs) * np.hamming(21)
    a = np.abs(np.convolve(z, h / h.sum(), "same"))

    # slicer halfway between the ASK levels
    high = np.percentile(a, 99)
    burst = a[a > 0.15 * high]
    if len(burst) < 50:
        return None
    th = 0.5 * (high + np.percentile(burst, 10))
    snr = 20 * np.log10(high / max(np.median(np.abs(z[:MARGIN])), 1e-6))

    # sub-sample crossings, chip clock by least squares (window doubles)
    d = a - th
    i = np.flatnonzero(np.sign(d[:-1]) != np.sign(d[1:]))
    i = i[d[i] != d[i + 1]]
    if len(i) < 20:
        return None
    tc = i + d[i] / (d[i] - d[i + 1])
    t0 = tc[np.argmax(d[i + 1] > 0)]                # first rising edge
    T = fs / CHIP_RATE
    used = 400
    while True:
        sel = tc < t0 + used * T
        k = np.round((tc[sel] - t0) / T)
        if np.ptp(k) == 0:
            return None
        (t0, T), *_ = np.linalg.lstsq(np.vstack([np.ones_like(k), k]).T, tc[sel], rcond=None)
        if sel.all():
            break
        used *= 2

    # sample mid-chip, Manchester until the first invalid pair
    nchips = int((tc[-1] - t0) / T) + 3
    v = np.interp(t0 + (np.arange(nchips) + 0.5) * T, n, a)
    pairs = (v > th).astype(np.uint8)[:nchips // 2 * 2].reshape(-1, 2)
    valid = pairs[:, 0] != pairs[:, 1]
    nbits = len(valid) if valid.all() else np.argmin(valid)
    return Demod(fc, t0, T, pairs[:nbits, 1], snr)


# frame decoding (at bit level) and validation

# bit: sync position in the burst's bits, index: byte +3,
# payload: bytes +4..L-4 as on air, raw: sync..CRC as on air
Frame = namedtuple("Frame", "bit index payload raw")

def _crc_ok(data, length):
    return length <= len(data) and crc24(data[3:length - 3]) == int.from_bytes(data[length - 3:length], "big")

# Given a bunch of bits parse some frames
# Uses the sync word for frame detectiong and crc to validate it
# It attempts decoding for both host and client (since block length is implicit)
def parse_frames(bits):
    """
    Frames in a burst: sync word, then the length whose CRC matches. The
    known lengths go first: a frame whose CRC ends in 00 also passes the
    check one byte short (no final xor), so "shortest match" is wrong.
    """
    bits = np.asarray(bits, np.uint8)
    sync = np.unpackbits(np.frombuffer(SYNC, np.uint8)).tobytes()
    haystack = bits.tobytes()
    frames = []
    pos = haystack.find(sync)
    while pos >= 0:
        data = np.packbits(bits[pos:pos + (len(bits) - pos) // 8 * 8]).tobytes()
        candidates = [HOST_LEN, CLIENT_LEN] + list(range(11, len(data) + 1))
        length = next((l for l in candidates if _crc_ok(data, l)), None)
        if length is None:
            break
        raw = data[:length]
        frames.append(Frame(pos, raw[3], raw[4:-3], raw))
        pos = haystack.find(sync, pos + length * 8)
    return frames


# handles files and their content

# start/end: detected extent, t0: first chip edge, T: chip length (all in
# absolute samples); a frame's sync is at t0 + 2 * T * frame.bit
Burst = namedtuple("Burst", "start end ch freq snr t0 T frames")

def channel_offset(ch, center=CENTER, fs=FS):
    off = CHANNELS[ch] - center
    return (off + fs / 2) % fs - fs / 2

# Finds validated bursts, it finds them using power thresholds, then attempts
# demodulation + decoding. Only valid bursts are returned.
def decode_window(start, x, core, center=CENTER, fs=FS):
    found = []
    for ch in (0, 1):
        off = channel_offset(ch, center, fs)
        for s, e in find_bursts(x, off, fs):
            if not core[0] <= s < core[1]:
                continue
            d = demodulate(x[s - MARGIN:e + MARGIN], off, fs)
            frames = parse_frames(d.bits) if d else []
            if frames:
                found.append(Burst(start + s, start + e, ch, CHANNELS[ch] + d.fc - off, d.snr,
                                   start + s - MARGIN + d.t0, d.T, frames))
    return sorted(found, key=lambda b: b.t0)


# yields a field content burst by burst
def decode_file(path, center=CENTER, fs=FS):
    for start, x, core in read_iq(path):
        yield from decode_window(start, x, core, center, fs)


