# TCP/IP–CAN Bridge

A Simulink CAN command-packing model and Python prototypes for transporting classical CAN messages across a TCP stream to Linux SocketCAN. The current framing carries a 32-bit ID, DLC and eight data bytes in 13 bytes. Client reads loop until a complete frame arrives. The separate UDP ACK experiment is under experiments/.

The first bridge under versions/ uses an older inbound length. The later bridge uses the 13-byte contract on both sides. Source snapshots retain prototype behavior and use configurable addresses with loopback defaults. The Linux bridge also retains a legacy port-recovery helper. Review it before running and use an isolated virtual CAN interface for testing. Standardize the wire byte order before connecting cross-platform clients. Live motor or network tests are outside the evidence for this import.
