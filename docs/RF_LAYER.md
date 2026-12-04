
# RFU physical/RF layer

This is a reversed engineered description of the RF protocol used by the GBA
RFU. To reverse this, we used the knowledge we already had about the system
(ie. davidgfnet's gpsp rfu implementation, afska's gba-link-connection, etc).

We captured traces (real in-game ones as well as synthetic ones purposely
built for certain test cases) using a HackRF One device and manually
decoding the IQ samples to decode and recover the RF signal. In some cases
we also captured the serial connection to the RFU device, to better
understand the timing and the data being transferred.

We tried to make everything evidence-based, but there are probably some
assumptions here or there, we couldn't validate certain things a 100%.


## Top level view

In short, the device consists on an MCU that interfaces, via serial
port, with the GBA CPU, and an RF chip (MC13190) that handles the RF rx and tx.
The MCU <-> GBA protocol is not described here, just the RF side of things.

The radio works in a host-client star topology: a host (also called master or
parent depending on the sources) and up to 4 clients (or children) can be
connected and transmit data between host and clients (clients do not exchange
data directly but through the host).

From what we saw, as well as from the FCC filing docs, we know the device
uses two channels in the 2.4GHz band and uses some ASK modulation.

## Radio details

### Electrical spec (from manual)

According to the MC13190 docs, the receiving path looks like:

Antenna -> LNA -> AM demodulator -> Band pass filter -> Comparator

That means that there is no channel selection, but rather direct detection,
this matches what we observed later in the packet reception.

For the sending path, there's channel selection, the MC13190 chip can use
many frequencies (up to 256), but the RFU only uses two of them.

Logic data -> AM modulator (60%) -> Filter -> RF modulator -> Antenna

As per datasheet we also know the sending rate is ~5Mbit/sec.

![MC13190 diagram)(/images/mc13190.png)

### Frequency hopping

GBA RFU uses two frequencies:

| name | freq       |
|------|------------|
| f0   | 2426.0 MHz |
| f1   | 2456.5 MHz |

These are aproximate, since the oscillator drifts over time (temperature),
so we can't exactly measure them. Due to the reception technique used
(direct AM demodulation) it should be possible to transmit at other frequencies
and the receptor would pick it up just fine.

### ASK modulation

As opposed to some other ASK modulations, this device uses a slightly
different approach. The manual already mentions that it does AM 60%,
but also mentions that min is 50% and max is 88% (60% being typical).
This matches our tests (we measured ~50%+).

To send a high state (ASK_hi) it sends a high powered carrier, and
to send a low state (ASK_lo) it sends a carrier 3 to 5 times less
powerful (amplitude). We assume it's to ensure there's always a
carrier, so the comparator can detect and compare both states (and perhaps
distinguish from "no carrier", ie. when the device is not sending any
data).

### Line coding

Like the manual specifies, the signal uses Manchester encoding. The encoding
is as follows:

| bit  | ASK seq     |
|------|-------------|
| 0    | High + Low  |
| 1    | Low  + High |

This is mostly to avoid that long 0 or 1 sequences drive the radio average
power to a low or high level, which would break the comparator stage
(it needs to be able to guess a good average level to properly distinguish
the two symbols). Also the detection path has a band filter, which would
break if long identical sequences appear, due to DC rejection.

### RF burst encoding

The main structure of a transmission burst looks like:

|    Ramp up     |   Preamble   |  Block 0  |  Block 1 | ... | Tail |
  30-50 symbols      Nx0 bits      B bits

The ramp up region is just a plain carrier at ASK_lo. We imagine this is
to detect the carrier (ie. by comparing to background noise) and enable or
disable the receiver (perhaps to save some power when no carrier is detected).

The preamble is a sequence of N zero bits (ie. alternating ASK hi + ASK lo)
sequence. The number of bits is different for host packets (N=96 for host,
N=10 for clients). This sequence is usually used to warm up the comparator
and ensure it separates ASK hi and lo levels easily.

Data blocks follow, each of them with its own CRC, header, etc. Hosts
can send 2 to 4 blocks (of 42 bytes each) whereas clients send one block
of 40 bytes.

We did measure some symbols in the tail, but it might be just noise or a
ramp down from the modulator, usually 1-3 symbols long.

### RF block format

Each of the previous blocks, regardless of host or client has the following
format:

| Sync bytes  |  Block index  |      Payload     |   CRC24   |
    3 bytes        1 byte        33 or 35 bytes     3 bytes

Sync bytes and CRC are sent in the clear, however block index and payload
are sent scrambled, see below. The data contents of the block are:

 - Sync bytes: constants 0x90 0xAE 0xC7
 - Block index: 0 to 3
 - Payload: user data contents sent by the upper layer
 - CRC24: A CRC calculated on block index + payload

The CRC24 is calculated on the received bytes (without descrambling them first)
which makes sense, since we can quickly detect if the packet is correct before
decoding it.

#### CRC24

This uses the standard OpenPGP CRC-24 (also RTCM 104v3 according to wikipedia),
which is:

 - Polynomial: 0x864CFB (x^24+x^23+x^18+x^17+x^14+x^11+x^10+x^7+x^6+x^5+x^4+x^3+x+1)
 - MSB first, unreflected, init at 0x864CFB

We assume that, after detecting the sync bytes, the CRC is clocked with the
input bytes, and at the end the CRC value is checked. If the CRC valued is
clocked in, the CRC24 LFSR value should be zero at the end (most likely
the check the radio MCU does since it's very cheap).

#### Scrambling

Block ID and payload are scrambled. Not sure why (maybe some sort of "cheap"
obfuscation or attempt at encryption), since manchester encoding already
ensures the signal is balanced it terms of symbols. This is usually done
to ensure that the number of bits in the stream is balanced, probably not a
coincidence that the sync bytes are also balanced (12 set bits / 24 bits).
Perhaps manchester encoding came later in the development of the device and
there was a requirements that the bytestream was as white as possible.

To scramble the block we use another LFSR:

 - Free-running Fibonacci LFSR with poly: x^11 + x^9 + 1
 - Initialized with value 1

The output of this LFSR is XOR'ed with the received bits to decode them.
As expected, all blocks use the same state and the same bitstream (since
the LFSR is reseted right after receiving the SYNC bytes), it's a mere
bit whitener. Thus it is possible to just xor with the pre-calculated bytes.


## Logical layer format and encoding

Once an RF frame is decoded, descrambled, processed and checked, we have
one 33 byte block (client) or 2+ blocks of 35 bytes each. Data blocks
are merely concatenated in the later case. These data packets feature a header
that's slightly different depending on whether the device is a host or a client
but are quite similar.

This header is used to encode lots of state, like connection status, device
IDs, broadcast data, etc. but also more usual information like data length.

### Logical frame header

The main header has the following format:

| byte  | name        | host                               | client                             | details                     |
|-------|-------------|------------------------------------|------------------------------------|-----------------------------|
| 0     | version     | 0x01                               | 0x01                               | Constant                    |
| 1     | seq         | Packet sequence number (0x01-0xff) | Likewise                           | Increments on every packet  |
| 2     | flags       | Flags bitfield                     | Flags bitfield (similiar)          | Some bits are populated     |
| 3     | ?           | 0x00                               | 0x00                               | Seems constant              |
| 4-5   | deviceID    | own device ID                      | Likewise                           |                             |
| 6     | blockcnt    | Number of blocks - 1               | Same, therefore always zero        |                             |
| 7     | ?           | 0x00                               | 0x00                               | Seems constant              |
| 8-9   | peerID      | ID of slot 0 client                | Hosts's ID                         |                             |
| 10    | slotInfo    | Next free slot, 0xff for none      | 0x00                               | New clients connection info |
| 11    | counterA    | Frame counter / MF timing          | Likewise but tracks client's side  | See below                   |
| 12    | counterB    | Similar to counterA                | Echoes host value + slotID         | See below                   |
| 13-14 | prng_lfsr   | PRNG LFSR state                    | Echoes host value                  | See PRNG LFSR below         |
| 15    | ?           | 0x00                               | 0x00                               | Perhaps length MSB ?        |
| 16    | length      | Packet length + header             | Similar (can also be zero)         | See below                   |

Host extended header:

| byte  | name        | description                             | details                                       |
|-------|-------------|-----------------------------------------|-----------------------------------------------|
| 17    | TXcounter   | Host TX counter (0-ff)                  | Similar to seq, but also counts retransmits   |
| 18-25 | clients     | 4x16bit client IDs, 0 if empty          | Slot 0 to 3, clientID on each slot            |
| 26-49 | bcast       | Broadcast data, 24 byte announcement    | AP Broadcast, is always sent on every packet  |
| 50+   | data        | The actual data sent by the GBA client  | User defined data. Limited to 87 bytes        |


Basic information is being sent on every frame, like: version, sequence number,
block count, sender ID, length, etc. There are a bunch of fields that look
constant, ie. byte 3 or 15. The length field is calculated in a funny way:
it is the length in bytes, including the headers) plus number of blocks.
For clients this is a fixed +18 but for hosts depends on the number of blocks
needed to send the message.

Sequence numbers are valid from 1 to 255. The zero value is used only on
certain cases: empty packets to indicate this is a keep-alive packet or a
pure broadcast packet (no data is being sent).

`flags` contains three known bits:

 - `flags[7]` is set when the packet is being transmitted at frequency f0
 - `flags[3]` is set as an ACK bit. When it's set the host should ignore the
   data in the packet. This is merely an ACK no new data is sent.
 - `flags[0]` is set for of hosts, clear for clients.

counterA has two fields: `counterA[2:1]` encodes the frame count mod 4 (each
device has its own frame counter it seems, so they are always offseted). For
`counterA[0]` it seems that it is 0 for master frames 0 to 3, or 1 otherwise.

counterB has two fields as well: `counterB[7:6]` contains the master frame
LSB (2 bits), and `counterB[4:3]` contains the subframe number. For clients
this is just a copy of the host's byte, but `counterB[1:0]` contain the slot
number as well.

Using these two counters it is possible to know what the host timing looks like:

```
  framecnt = counterA[2:1];                      # Counts up to 4 device frames
  mfcnt = (counterA[0] << 2) | counterB[7:6];    # Valid range is 0-5
  subframecnt = counterB[4:3];                   # Valid range is 0-2
```

### Host-Client connections

Hosts and clients can connect to each other by following a simple discovery
and response process:

 - Host starts announcing its presence, with its 24 byte broadcast field.
   Hosts use the slotInfo header field to indicate if they accept new clients
   and in which slot the new client should go.
 - The host sends a beacon every 24MF (in MF0), that is ~66.7ms, to announce
   its presence. This lasts until the host stops (EndHost command).
   Every time the host starts announcing, a new random device ID is used.
 - A client picks up the host by passively scanning (BroadcastRead) and
   builds a list of hosts (device IDs and slotInfo too).
 - To connect to a host the client responds to the next packet it sends.
   In its response the client will take the next free slot (as per slotInfo)
   and respond with dummy data (flags.bit3 set and zero/dummy data).
 - The client keeps doing that until the host acknowledges its connection.
   Usually this happens on the very next packet. The host will include the
   client ID in the relevant `clients` array. This is the signal for the
   client to understand it is now connected.
 - From this point on, the host expects the client to answer all host frames
   (if the client has nothing to send it will send a dummy response), if a
   client doesn't respond, the host might re-send the same frame a few times.
 - When the client shuts down (or resets the RFU, etc) or sends a disconnect
   command, the client stops replying to the host messages. The host will
   keep retrying for a while. After a certain time the host won't retry anymore
   and consider the client dead/gone. It won't however remove the client
   from the relevant slot. The host has to also use the disconnect command to
   remove the client, then it will disappear from the slot list.

This workflow can also happen while other clients are already connected. The
host sends data packets and if it has no packet to send, the radio device will
send an announcement every 24MF as usual.

#### Keep-alive packets

When the master doesn't actively send any packet (ie. the software never
programs a packet to be sent), the RFU still sends some keep-alive packets.
These packets are sent on MF0, every 4 device frames, provided the previous
4 frames did not send any data (if any data is sent, it resets the timer).
These packets are also a bit special: their sequence number is 0x00, which
is an out-of-range number of the field (wraps around from 0xff to 0x01).
The data being sent is usually the last packet the radio sent (or empty if
no packet was ever sent).

Clients will not report this packet, that is, no package reception will be
recorded to the application. In general it seems that any packet with the same
sequence number as the last received packet is simply ignored (for the purposes
of handing it to the GBA). Clients will however ACK the packet as they would
with any other. They might also respond with a valid packet (repeating the
last sent packet) or an empty one (flags.bit3 set).

#### Retransmission

When a host doesn't receive an ACK from a client (even if it received some
other ACKs from other clients) it will re-transmit the frame. This happens
automatically, there are some registers that control the maximum number of
retransmits. See the timing of said retransmissions below.


## Timing, retransmission and collision avoidance

The host is the "master" of the channel; when it sends a frame, clients respond
immediately, following a rather strict timing. The host has, however, some
timing requirements of its own. We can express this on frames and windows where
different devices can or must transmit.

### Main timing reference frame

If we consider a GBA frame (roughly 16.67ms since the framerate is roughly
60fps), we can call it "device frame". Each device frame has:

```

 +-- Device frame 0 --+-- Device frame 1 --+-- Device frame n --+
 |     ~16.67ms       |
 |                    |
 |                    +--------------------------------------+
 |                                                           |
 |                                                           |
 +-- MF0 --+-- MF1 --+-- MF2 --+-- MF3 --+-- MF4 --+-- MF5 --+
 |  2.7ms  |
 |         |
 |         +-----------------------------------------+
 |                                                   |
 |                                                   |
 +------------+------------+------------+------------+
 | subframe 0 | subframe 1 | subframe 2 | subframe 3 |
 |   ~0.7ms   |            |            |  (EMPTY)   |
 +------------+------------+------------+------------+

  one MF = 4 subframes: transmission can only happen in 0, 1 or 2
```

Master frames (MF) are roughly 2.77ms, with each subframe being ~0.7ms.
Each device frame has 6 master frames.

Communication can occur once per MF, that's 6 times per GBA device frame
(which limits the total rate to around ~30KiB/s for the host and
around 5.5KiB/s for clients, assuming no packet loss, retransmissions, etc).
Within that MF, data can only be exchanged in one subframe. This is a TDMA
mechanism to allow multiple parties in the near area. There are collision
detection and retransmission mechanisms in place to ensure that we don't
need perfect non-overlapping TDMA for things to work.

### Host and client TDMA

In a given subframe there's time for around 3300 bits. We know that the host
packets are ~1500 bits long, and clients are ~350 bits or so, that leaves
enough time for all devices to transmit in a subframe.

Host transmits first, and clients pick that frame and reply. Clients respond
in slot order, from 0 to 3, with quite a tight fit:

```
  0         100       200       300       400       500       600    694   (us)
  +---------+---------+---------+---------+---------+---------+--------+
  [===== host ====]                                                        host, 2 blocks (166 us)
  [============ host ===========]                                          host, 4 blocks (308 us)
                                   [- S0 -]                                slot 0 reply at +334 us
                                           [- S1 -]                        slot 1 reply at +410 us
                                                   [- S2 -]                slot 2 reply at +486 us
                                                           [- S3 -]        slot 3 reply at +562 us
  |                                                                    |
  |<--------------------- one subframe = 694 us ---------------------->|
```

There is a small gap between the host and the first client, but the other
clients pretty much respond back to back. Since clients only process the
host packet and ignore other clients, they are most likely responding at a
precalculated time-off after the host packet is detected (regardless of its
size). We can observe how the clients feature almost no gap between their
transmissions. There's also a small gap at the end of the subframe (unused).

### Subframe and frequency hopping

We described that the host might change frequency channels and also subframe.
That is, it doesn't always transmit at the same frequency nor the same subframe.
In our experiments it seemed at first that frequency hopping was periodic and
subframe hopping looked very random. With some long running traces it was
possible to infer some patterns.

For the frequency hopping part, we were not able to identify how exactly it
happens. It could be a simple timer that's not attached to the main frame
timing, since it seems a bit inconsistent. We could however note that the
frequency channel changes on the following events:

When connected to clients:
 - After ~100MF of the last hop
 - A client doesn't respond to a request (ie. a collision, bad RX, ...)

When not connected (just announcing itself via broadcast data);
 - Every 24MF (that is, hops on every announce packet)

Subframe selection is based on the state of the PRNG LFSR. This register is
used to determine where to start a host transaction on every MF. Clients
don't have to track this, since they just respond to their host when it sends
a packet. They could however be tracking this to, perhaps, enter a low power
state in the subframes they know the host won't be transmitting (guessing).

#### PRNG LFSR

The host has a 16 bit LFSR register used for pseudorandom number generation.
This register is used to calculate the next subframe to use for transmission,
mostly a "random" pattern to minimize collsions. To ensure collisions are
minimized it seems the device features 8 possible LFSR polynomials and one
of them is chosen at "random":

| idx | init | mask |    polynomial    |
|-----|------|------|------------------|
|  0  | 3989 | a011 | x¹⁶+x¹⁵+x¹³+x⁴+1 |
|  1  | 9d09 | 0491 | x¹⁶+x¹⁰+x⁷+x⁴+1  |
|  2  | a919 | 3081 | x¹⁶+x¹³+x¹²+x⁷+1 |
|  3  | 1b89 | 8211 | x¹⁶+x¹⁵+x⁹+x⁴+1  |
|  4  | 9fd9 | 0641 | x¹⁶+x¹⁰+x⁹+x⁶+1  |
|  5  | db9b | 4203 | x¹⁶+x¹⁴+x⁹+x+1   |
|  6  | c99b | 5003 | x¹⁶+x¹⁴+x¹²+x+1  |
|  7  | 891b | 1083 | x¹⁶+x¹²+x⁷+x+1   |

The polynomial of choice is based on the (supposedly) random host ID:

`idx = ((id >> 8) ^ id) & 7`

This polynomial is clocked on every master frame, regardless of whether data
is sent in that master frame. To calculate the next subframe to use:

`subframe_num = (LFSR[15] + 2 * LFSR[11] + LFSR[7] + 2 * LFSR[3]) mod 3`

This expression is calculated before the LFSR is clocked and used for the next
data frame.

## Interface addendum

### RFU config bits (command 0x17)

The configuration word is partially described, as something like:

  - bits 31..16 -> magic value 0x003C
  - bits 15..08 -> transmission count (retry count)
  - bits 07..00 -> wait timeout (waiting commands)

We could refine the transmission count: this can hold a valid value from
1 to 128. Anything above is the same as 1.

Bits 31..16 are described as:

  - Bits 20..19: client disconnect timeout
  - Bits 17..16: allowed slot count
  - Bits 23..22: allowed channels

The client disconnect timeout maps to values 1 to 4 seconds. This timeout
is reflected in the LinkQuality command bytes (ie. a faster timeout drives
the quality signal to zero much faster).

Allowed slots has already been described, values 0..3 represent the number
allowed slots, mapped 0..3 -> 4..1.

Allowed channels is mapped as: 0 -> use both dynamically, 1 -> Use f0, 3 -> f1.
The value 2 is not mapped and it returns an error if used.



