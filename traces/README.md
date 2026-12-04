
These are some captures I took, where the non-burst data has been cleared for privacy reasons.


Trace name     | Description
-------------------------------------------------------------------------------
baseline_xx    | GBA1 hosts, for 3s, then GBA2 connects, disconnect after 15s
baseline_2p_xx | Same as above but we play with the magic byte 2
host_xx        | GBA1 hosts and magic byte 2 is tested for 7c and fc values
freq_hop       | GBA1 hosts in isolation
host_retry     | GBA1 hosts, GBA2 connects and then disconnects


Traces are captured using the following command:

`hackrf_transfer -r pt_a_baseline.cs8 -f 2441360000 -s 20000000 -b 28000000 -a 0 -l 16 -g 8`

Which abuses aliasing and filtering to capture both signals (spaced 30MHz)


 - baseline_2p shows most of the header fields, the connection/disconnection behaviour
   and the timing patterns (freq hopping, subframe hopping, etc).

 - baseline_2p_xx and host_xx demonstrate some of the config bits.

 - freq_hop shows how frequency hoping works and how often and when hosts emit beacons.

 - host_retry tests retransmission and connection status by playing with maxTransmissions and other
   config bits.


