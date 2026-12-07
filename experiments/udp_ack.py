import os
import socket
import threading
import time
import struct

DEST_IP = os.environ.get("DEST_IP", "127.0.0.1")
DEST_PORT = 5005
RETRIES = 5
TIMEOUT = 0.01  # 10 ms

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.settimeout(TIMEOUT)

seq_num = 0  # Sequence number for tracking packets

def send_data():
    global seq_num
    while True:
        data = f"Hello {seq_num}".encode()
        packet = struct.pack("!I", seq_num) + data  # Prefix with sequence number
        
        for _ in range(RETRIES):
            sock.sendto(packet, (DEST_IP, DEST_PORT))
            try:
                ack, _ = sock.recvfrom(1024)
                ack_num = struct.unpack("!I", ack)[0]
                if ack_num == seq_num:
                    print(f"ACK received for {seq_num}")
                    break  # Packet acknowledged, move to next
            except socket.timeout:
                print(f"Timeout! Retrying {seq_num}")
        
        seq_num += 1
        time.sleep(0.0005)  # Send at ~2 kHz

send_thread = threading.Thread(target=send_data)
send_thread.start()
