
# GBA RFU documentation

This is an attempt at a better documentation about the GBA RFU (Wireless
Adapter) device.

Most of the existing knowledge about this device comes from
github.com/afska/gba-link-connection including code and examples. This was
used to implement RFU emulation in gpsp as well.

Here we tried to reverse engineer the device at the RF level with the goals:

 - Better understand how the radio device works in general
 - Better understand how certain commands and configuration bits work
 - Understand how data is transmitted over the air: encoding, channels, timing.
 - Lay the ground work for possible clones of the device (or compatible device)
 - Document missing bits here and there such as quirks and other funny stuff

## What's in here

The reverse engineering process is explained in docs/REVERSING.md, tries to be
accurate on the process followed to reverse the protocol.

Information and descriptions about the underlying RF protocol can be found at
docs/RF_LAYER.md. This might require some superficial knowledge about the
device and how it works at a higher level, but I'm biased here.

In the traces/ dir you can find some raw-but-filtered IQ traces I captured
as well as part of their decoder output. These have been key to understand
how this thing works and are quite representative of the behaviour of the device.

The tools directory include some LLM generated tools to decode an IQ signal
(it assumes IQ samples, 8bit, at 20Msamples/sec). Contains routines to locate
bursts, demodulate them and parse the packet.


### Disclaimer

This reverse engineering work started a while back, but only got far enough
to be usable after I threw an LLM to it. Some of the work was guess working
and bruteforce, for which an agent is great at. Most (if not all) claims have
been however verified and validated, so I'm confident the docs are more or
less accurate.

