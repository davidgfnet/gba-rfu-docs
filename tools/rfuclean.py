#!/usr/bin/env python3

# Used to "clean" a dump. This just finds all bursts in a dump and then
# artifically clears any regions between them (to zero), so they are
# much smaller (compressible) and don't really show all my home 2.4 traffic :)

import argparse, sys
import rfu
import numpy as np

def keep_zones(bursts, margin):
    """Burst ranges widened by `margin` samples, merged where they touch."""
    zones = []
    for b in bursts:
        s, e = max(0, b.start - margin), b.end + margin
        if zones and s <= zones[-1][1]:
            zones[-1][1] = max(zones[-1][1], e)
        else:
            zones.append([s, e])
    return zones


def main():
    ap = argparse.ArgumentParser(description="Zero everything in an IQ capture except the GBA bursts.")
    ap.add_argument("input", help=".cs8 or .cs8.gz capture")
    ap.add_argument("output", help=".cs8 or .cs8.gz to write")
    ap.add_argument("--margin", type=float, default=100, help="us kept around each burst (default 100)")
    ap.add_argument("--center", type=float, default=rfu.CENTER, help="tuner centre in Hz (default 2441.36e6)")
    ap.add_argument("--fs", type=float, default=rfu.FS, help="sample rate (default 20e6)")
    a = ap.parse_args()

    # pass 1: find the bursts
    bursts = list(rfu.decode_file(a.input, a.center, a.fs))
    zones = keep_zones(bursts, int(a.margin * 1e-6 * a.fs))

    # pass 2: copy the zones, zero the rest
    chunk = 1 << 22                         # samples per read
    pos = 0                                 # absolute sample of this chunk
    kept = 0
    z = 0                                   # first zone not yet passed
    with rfu.open_iq(a.input) as src, rfu.open_iq(a.output, "wb") as dst:
        while True:
            raw = np.frombuffer(src.read(2 * chunk), np.int8).reshape(-1, 2)
            if len(raw) == 0:
                break
            out = np.zeros_like(raw)
            end = pos + len(raw)
            while z < len(zones) and zones[z][1] <= pos:
                z += 1
            for s, e in zones[z:]:
                if s >= end:
                    break
                s, e = max(s, pos) - pos, min(e, end) - pos
                out[s:e] = raw[s:e]
                kept += e - s
            dst.write(out.tobytes())
            pos = end

    print("%s: %d bursts, %d zones, kept %.2f s of %.2f s (%.1f %%)"
          % (a.output, len(bursts), len(zones), kept / a.fs, pos / a.fs, 100 * kept / max(pos, 1)),
          file=sys.stderr)


if __name__ == "__main__":
    main()


