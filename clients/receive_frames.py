import os
import socket
import struct

# TCP/IP Client Configuration
TCP_IP = os.environ.get("TCP_IP", "127.0.0.1")
TCP_PORT = 5001
BUFFER_SIZE = 13  # 4 bytes (CAN ID) + 1 byte (DLC) + 8 bytes (Data)

def recv_full(sock, size):
    """ Ensure we receive the full packet of `size` bytes """
    data = b""
    while len(data) < size:
        packet = sock.recv(size - len(data))  # Get remaining bytes
        if not packet:
            return None  # Connection closed
        data += packet
    return data

# Connect to server
client_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
client_socket.connect((TCP_IP, TCP_PORT))
print(f"Connected to {TCP_IP}:{TCP_PORT}")

try:
    while True:
        data = recv_full(client_socket, BUFFER_SIZE)  # Ensure full packet
        if data is None:
            print("Server disconnected.")
            break

        # Unpack CAN message: ID (4 bytes) + DLC (1 byte) + Data (8 bytes)
        can_id, dlc, raw_data = struct.unpack("IB8s", data)
        data_bytes = raw_data[:dlc]  # Extract only valid bytes

        # Print CAN message correctly (no decoding issue)
        print(f"CAN ID: {hex(can_id)}, DLC: {dlc}, Data: {data_bytes.hex()}")
except KeyboardInterrupt:
    print("Client shutting down...")
finally:
    client_socket.close()
