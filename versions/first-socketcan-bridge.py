import socket
import can
import struct
import threading
import time
import os
import subprocess
import psutil
from contextlib import contextmanager

# Configuration
TCP_IP = os.environ.get("TCP_IP", "127.0.0.1")
TCP_PORT = 5001
BUFFER_SIZE = 13  # (4 byte CAN ID + 1 byte DLC + 8 byte DATA)
CAN_CHANNEL = os.environ.get("CAN_CHANNEL", "vcan0")
# Global flag for controlling threads
running = True

def get_pid_using_port(port):
    """Find the PID of the process using the specified port"""
    try:
        result = subprocess.run(
            ['lsof', '-i', f':{port}', '-t'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        if result.stdout:
            return int(result.stdout.strip())
    except (subprocess.SubprocessError, ValueError):
        pass
    return None

def kill_process(pid):
    """Kill a process by PID"""
    try:
        process = psutil.Process(pid)
        process.terminate()  # Try to terminate gracefully first
        try:
            process.wait(timeout=2)
        except psutil.TimeoutExpired:
            process.kill()  # Force kill if not responding
        return True
    except psutil.NoSuchProcess:
        return False
    except Exception as e:
        print(f"Error killing process {pid}: {e}")
        return False

@contextmanager
def ensure_port_available(ip, port):
    """Context manager to ensure port is available"""
    pid = get_pid_using_port(port)
    if pid:
        print(f"Port {port} is in use by PID {pid}, attempting to kill...")
        if kill_process(pid):
            print(f"Successfully killed process {pid}")
        else:
            print(f"Failed to kill process {pid}")
            raise RuntimeError(f"Port {port} is still in use")

    # Set up socket with reuse
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    
    try:
        server_socket.bind((ip, port))
        server_socket.listen(5)
        print(f"Successfully bound to {ip}:{port}")
        yield server_socket
    finally:
        server_socket.close()

def can_to_tcp_handler(conn, bus):
    """Thread function to send CAN messages to TCP client"""
    try:
        while running:
            msg = bus.recv(timeout=1)
            if msg and conn:
                can_id = msg.arbitration_id
                dlc = len(msg.data)
                data = msg.data.ljust(8, b'\x00')
                packed_data = struct.pack("IB8s", can_id, dlc, data)
                try:
                    conn.sendall(packed_data)
                    print(f"Sent to TCP: CAN ID={hex(can_id)}, DLC={dlc}, Data={data.hex()}")
                except (socket.error, OSError):
                    print("TCP send error, closing connection")
                    return
    except Exception as e:
        print(f"CAN to TCP thread error: {e}")

def tcp_to_can_handler(conn, bus):
    """Thread function to receive from TCP and send to CAN"""
    try:
        while running:
            try:
                data = conn.recv(8)
                if not data:
                    print("TCP connection closed by client")
                    return

                msg = can.Message(
                    arbitration_id=0x123,
                    data=list(data),
                    is_extended_id=False
                )
                bus.send(msg)
                print(f"Sent to CAN: {data.hex()}")
            except (socket.error, OSError):
                print("TCP receive error, closing connection")
                return
    except Exception as e:
        print(f"TCP to CAN thread error: {e}")

def handle_client(conn, addr, bus):
    """Handle a single client connection"""
    print(f"Client connected: {addr}")
    try:
        can_thread = threading.Thread(
            target=can_to_tcp_handler,
            args=(conn, bus),
            daemon=True
        )
        tcp_thread = threading.Thread(
            target=tcp_to_can_handler,
            args=(conn, bus),
            daemon=True
        )
        
        can_thread.start()
        tcp_thread.start()
        
        while running and can_thread.is_alive() and tcp_thread.is_alive():
            time.sleep(0.1)
            
    finally:
        print(f"Closing connection with {addr}")
        try:
            conn.close()
        except:
            pass

def main():
    global running
    
    # Initialize CAN bus
    try:
        bus = can.interface.Bus(channel=CAN_CHANNEL, bustype='socketcan')
        print("CAN bus initialized")
    except Exception as e:
        print(f"Failed to initialize CAN bus: {e}")
        return

    try:
        with ensure_port_available(TCP_IP, TCP_PORT) as server_socket:
            while running:
                try:
                    print("Waiting for new connection...")
                    conn, addr = server_socket.accept()
                    handle_client(conn, addr, bus)
                except KeyboardInterrupt:
                    print("Shutdown requested")
                    running = False
                except Exception as e:
                    print(f"Connection error: {e}")
                    time.sleep(1)
    finally:
        print("Cleaning up resources...")
        bus.shutdown()
        print("Server shutdown complete")

if __name__ == "__main__":
    main()
