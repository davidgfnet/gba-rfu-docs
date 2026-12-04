#!/usr/bin/env python3
"""
rfudump.py - dumps every frame in an IQ capture file

    rfudump.py capture.cs8[.gz] [--center HZ] [--fs HZ] [--no-descramble]

One metadata line per burst, then its data, one line per block (split at
the sync words)
"""

import argparse
import rfu

def main():
    ap = argparse.ArgumentParser(description="Print every GBA wireless frame in an IQ capture.")
    ap.add_argument("file", help=".cs8 or .cs8.gz capture")
    ap.add_argument("--center", type=float, default=rfu.CENTER, help="tuner centre in Hz (default 2441.36e6)")
    ap.add_argument("--fs", type=float, default=rfu.FS, help="sample rate (default 20e6)")
    ap.add_argument("--no-descramble", dest="descramble", action="store_false",
                    help="print the block exactly as sent on air")
    a = ap.parse_args()

    for n, b in enumerate(rfu.decode_file(a.file, a.center, a.fs)):
        host = len(b.frames[0].raw) == rfu.HOST_LEN
        if host and n > 0:
            print()
        t = (b.t0 + 2 * b.T * b.frames[0].bit) / a.fs * 1e6
        print("frame t=%.2f ch=%d freq=%.3f snr=%.0f burst=%d blocks=%d src=%s"
              % (t, b.ch, b.freq / 1e6, b.snr, n, len(b.frames), "host" if host else "client"))
        for f in b.frames:
            data = f.raw
            if a.descramble:
                data = f.raw[:4] + rfu.descramble(f.payload) + f.raw[-3:]
            print(data.hex(" "))


if __name__ == "__main__":
    main()

