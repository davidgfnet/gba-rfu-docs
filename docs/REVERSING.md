
# How to reverse a radio

To reverse the radio internals I used:

 - A HackRF One device
 - A few GBAs + RFUs
 - A DSlogic analyzer (GBA-RFU serial port)
 - LinkRawWireless_lab ROM
 - Claude Opus

And of course some previous knowledge. I worked in implementing RFU in my gpsp
branch, with thelp from afska, who had done a lot of reversing the protocol
in the past (mostly from the software/serial side of things, guessing commands,
what they do, etc). Games like Pokemon (who have been mostly decompiled) are
also a huge help here. With this knowledge we already had and some ideas and
assumptions on how the radio must work, so in some cases it was more of a
guess-then-validate kind of work. However, when feeding the LLM I held back
some data, since I wanted it to find certain things on its own, to ensure I
was not biasing the process towards my own assumptions.

## First steps

Using afska's gba-link-connection and some of the demos in the repo, I wrote a
small ROM that just sends data. This allows two devices to connect and exchange
data. We refined this ROM adding more options like send/receive rate, config
bytes tweakings, etc.

Before I started this attempt I had collected some traces in the past and
already failed at decoding them. However I noticed how all traces start with
a regular carrier, followed by some sort of sync/training sequence, and then
the actual data. This was some useful information I fed to the LLM.

We captured some basic traces, like the baseline trace. From this trace output,
and from what we know about the device datasheet, it was trivial to write a
small decoder. My first attempts involved using AM detection (as per manual)
but didn't work well, the data seemed random. The LLM wrote a better receptor
based on proper heterodyne demodulation: it finds the actual frequency using
an FFT and finding the peak, then it shifts frequency and filters/demodulates.
This is all done in the complex domain, which I had some trouble remembering.

Given that we already knew (more or less) the frequency bands from the FCC
filing, we could confirm that there were data bursts on both bands. Since
the HackRF one doesn't have enough BW to sample both, I started only recording
at one band. The LLM however had other plans: proposed tuning at the central
frequency, using the 28MHz filter, and let aliasing do its job (since the
sampling rate is 20Msamples/sec we can't capture the 30MHz+ band we need).
The signals located at f+15Mhz and f-15Mhz are aliased at -5MHz and +5MHz
approximately. They are also quite attenuated but using a metal box and
placing the antenna a few cms did the trick.

Equiped with the aliasing trick, and the demodulator, we could start dumping
some good looking signals, and the last remaining step to get some bits was
the Manchester decoding. The signal sampling rate is too poor to do a good
job. The LLM proposed a clever algorithm: use least squares to try to guess
the best sampling starting point as well as frequency. This gets us the
frames and their associated bits. We could see how the first bytes sent are
just a sequence of zeros, and before them, some carrier. This is most likely
to warmup the comparators and whatever auto-gain amplifier they use, so it
can trivially separate zeros from ones in the decoding phase.

To speed up things and later to make dumps smaller, we used the idea of
measuring power in the two bands that we care about, and compare it with a
running average, only when the power jumps we consider the region. We find
the occasional Bluetooth/Wifi data burst but works rather well to speed up
the decoding.

We also noticed in these first tests, that the host packet announcement
seems to jump frequencies on every transmission.

## Decoding frames

Once packets are decoded, we observed some bytes that repeat all over the
place: 0x90 0xae 0xc7. An initial assumption, given that they occur quite
early in the stream (but also later) and that they have a balanced number of
bits, is that they form a sync sequence (something the decoder would look for
to mark the start of a packet). They usually come right after the training
sequence, so it is reasonable to think they are.

In host packets we could find two said sync sequences, sometimes 3 or 4
depending on the packet size (ie. how many bytes we send). Right after these
three bytes we see 0, 1, 2 or 3, which to us might indicate either block
numbering or client numbering. Since we did this tests on a single device
the latter hypothesis can be ignored.

The next step was a bit more involved: sending zeros would show some random
looking and non-zero sequence. It was however the same across blocks. Here
the LLM was invaluable since it recognized this as an LFSR scrambling
immediately. It guessed it was an LFSR and then used the Berlekamp-Massey
algorithm to determine the order of the polynomial and guess it (some brutefoce
was involved!). Therefore we learned that there's scrambling and that it's
used in these block bytes to scramble the message.

After that we went on discovering the CRC24, this was also LLM's work and
would have never had guessed it. It was obvious there was a CRC since the
last 3 bytes are always very random-looking (right before the next sync)
but not how they were calculated. The LLM correctly found the polynomial and
we validated this against all the traces that we had.

## Client frames/ACK

It is also quite noticeable that clients reply right after the host's frame.
When a client is connected it will transmit after the master is done: a similar
carrier + training sequence (albeit shorter) is visible after the host frame.
The client frame seems to follow the same data structure, just shorter: sync,
bytes, same scrambling mechanism, etc.

## Understanding the data header and payload

Once data was laid out in the plain, it was quite noticeable that the blocks
are most likely concatenated (in the host's case). We worked under that
assumption to decode the actual data.

Since the data was controlled and known to us, we quickly determined that
there's a header, slightly different for host and client (size and content).
From the early traces we recovered: sequence numbers, constants or suspected
constants, device IDs, block counts and data length, etc. Some of the header
fields looked very random though. Here we determined some interesting bits:
flags encodes the frequency channel (which makes sense since the receiver
doesn't produce that information), there might be some counters for
retransmission (hard to see in a trace of this kind tho), etc.

The host header contains some extra information, clearly visible when we use
more clients: the IDs of every connected client are always broadcasted, the
same as the broadcast data (24 bytes) that hosts always announce for clients
to connect. This clarified some of the original questions we had around hosts:
do they send separate broadcast and data messages over the air? (I did
implement them this way in gpsp, since we didn't know any better and seemed
reasonble, ie. 802.11 works this way).

Some of the connection process (connect, disconnect, timeouts, etc) were
mostly guessed. By manually playing with the test rom, we connected and
disconnected (or moved the device away) and observed the trace to see how
the frames look like.

## Making sense of timing

After playing with data sizes, it was quite obvious that the host sends 2-4
data blocks, yet clients always respond assuming the host will send 4 blocks,
that is, they never respond too early (which makes sense otherwise it would
be a shit show, should a client misinterpret a host or something).
Working from the hypothesis that the smallest "frame" unit would be something
around 550 to 700us, since this is our best guess at the maximum burst size,
we noticed that the spacing/gaps between burst start were always roughly
divisible by 694us.

In this case the LLM did a lot of the boring work of looking for patterns:
minimum/maximum gaps, number of transmissions per "slot", etc. If we divide
time in a grid of 694us chunks, and each slot is a transmission window,
we could conclude that: there's never a back to back transmission, so always
a gap at least of 1 slot, and it seems that some slots are never used,
in this case n mod 4 = k (depending on the frame of reference, but it
was obvious later that only the first 3 slots were used and the 4th was
always empty.

This gives us the second smallest unit: 4 slots form some sort of bigger
slot. In these bigger slots we only find one transmission, and which slot
it choses to do so (besides the 4th being unused) seemed pseudorandom.
Here the LLM promptly found some bit correlation in the counterA/B fields.
Two bits would explain the slot selection, some other bits might correlate
with bigger groups of slots.

Due to the fact that host beacons are sent every master frame and always
in the MF0, the LLM deduced that there must be bigger slots grouping these
master frames by 6. Again it found some correlation in the header counters
that mapped to MF number. The number seemed reasonable since 6*MF is almost
exactly a GBA video frame.

### PRNG LFSR reversing

Since the PRNG LFSR state is transmitted (bytes 13-14 in the header) it
was actually possible to figure it out. Had it been hidden we would need
a lot of data to recover it, most likely.

Here LLMs were invaluable: noticing that the values are always unique
(they wrap around 64K) which is very unlikely for random 16 bit values,
noticing they were linear (I'd do this by bruteforcing but the LLM used
a transition-matrix recovery), and finally brute-forcing all possible
polynomials. Morever it noticed that the polynomial for each trace was
different, for which we used many traces to reverse them all. Once it
was clear there were 8 possible polynomials, and using a few traces, it
noticed that the choice was not random: the device ID is related to it.

From there it went on finding relationshipts between LFSR state and
timing. Things such as frame/subframe correlation are perfect and it found
them by bruteforcing.

## Config bits

We did a bit of bruteforcing the config bits (bits 31..16 of the 0x17 command)
and by setting or clearing one at a time, and comparing the traces with the
baseline one, we discovered that they can be used to control the frequency
channels, client timeouts, etc. Measuring the retransmission patterns was
invaluable here, hence the most common test was to power off the client and
force retransmissions/disconnect. There are probably more hidden features here
for sure.

