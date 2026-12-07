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
BUFFER_SIZE = 13  # Expected packet size from TCP: (4 byte CAN ID + 1 byte DLC + 8 byte DATA)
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
            text=True,
            check=False # Don't raise exception on non-zero exit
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
            print(f"Process {pid} did not terminate gracefully, killing...")
            process.kill()  # Force kill if not responding
        return True
    except psutil.NoSuchProcess:
        print(f"Process {pid} not found.")
        return False # Already gone or never existed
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
            print(f"Successfully killed process {pid}. Waiting a moment for port to free up...")
            time.sleep(1) # Give a moment for the OS to release the port
        else:
            # If kill_process returned False because the process was already gone,
            # we might still be able to bind. If it truly failed, then raise error.
            # Re-check if port is free
            if get_pid_using_port(port):
                 print(f"Failed to kill process {pid} or port still in use.")
                 raise RuntimeError(f"Port {port} is still in use")
            else:
                print(f"Process {pid} was likely already gone or port freed up.")


    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    
    try:
        server_socket.bind((ip, port))
        server_socket.listen(5) # Increased backlog slightly
        print(f"Successfully bound to {ip}:{port}")
        yield server_socket
    finally:
        print(f"Closing server socket {ip}:{port}")
        server_socket.close()

def recv_full(sock, size):
    """ Ensure we receive the full packet of `size` bytes """
    global running
    data = b""
    sock.settimeout(0.1) # Set a timeout for individual recv calls
    while len(data) < size and running:
        try:
            packet = sock.recv(size - len(data))  # Get remaining bytes
            if not packet:
                return None  # Connection closed
            data += packet
        except socket.timeout:
            if not running: # Check if shutdown was signaled during timeout
                return None
            continue # Continue if still running, just a timeout on this recv attempt
        except socket.error as e:
            print(f"Socket error in recv_full: {e}")
            return None # Error in receiving
    sock.settimeout(None) # Reset to blocking if needed elsewhere, or keep timeout
    if len(data) == size:
        return data
    else: # Didn't receive full size, likely because running became false
        return None


def can_to_tcp_handler(conn, bus):
    """Thread function to send CAN messages to TCP client"""
    global running
    print("CAN to TCP handler started.")
    try:
        while running:
            msg = bus.recv(timeout=0.1) # Timeout to allow checking 'running' flag
            if not running:
                break
            if msg and conn:
                can_id = msg.arbitration_id
                dlc = msg.dlc # Use msg.dlc directly
                # Ensure data is 8 bytes, padding with 0 if shorter
                data_payload = bytes(msg.data).ljust(8, b'\x00')
                
                # Pack as: CAN ID (unsigned int, 4 bytes), DLC (unsigned char, 1 byte), Data (8 bytes)
                # Assuming native byte order for 'I' and 'B'. 
                # If Simulink sends with a specific endianness (e.g. little '<'), match it here.
                packed_data_to_tcp = struct.pack("IB8s", can_id, dlc, data_payload)
                
                try:
                    conn.sendall(packed_data_to_tcp)
                    # print(f"CAN to TCP: Sent ID={hex(can_id)}, DLC={dlc}, Data={data_payload[:dlc].hex()}") # Log actual data sent
                except (socket.error, OSError) as e:
                    if running: # Only print if not already shutting down
                        print(f"TCP send error in can_to_tcp_handler: {e}, closing client connection.")
                    return # Exit this handler thread
    except Exception as e:
        if running:
            print(f"Unexpected error in CAN to TCP thread: {e}")
    finally:
        print("CAN to TCP handler stopping.")


def tcp_to_can_handler(conn, bus):
    """Thread function to receive 13-byte CAN frame from TCP and send to CAN bus"""
    global running
    print("TCP to CAN handler started.")
    try:
        while running:
            try:
                # Expect 13 bytes: CAN ID (4 bytes, uint32) + DLC (1 byte, uint8) + Data (8 bytes)
                packed_data_from_tcp = recv_full(conn, BUFFER_SIZE) # BUFFER_SIZE should be 13
                
                if not packed_data_from_tcp:
                    if running:
                        print("TCP connection (tcp_to_can_handler) closed by client or recv_full error.")
                    # running = False # Let main loop or other conditions handle global running flag
                    return # Exit this handler thread

                # Unpack the received 13-byte packet
                # 'I' is unsigned int (4 bytes), 'B' is unsigned char (1 byte), '8s' is 8-char string (bytes)
                # This assumes native byte order. If Simulink sends little-endian explicitly, use "<IB8s".
                can_id_recv, dlc_recv, data_payload_recv = struct.unpack("IB8s", packed_data_from_tcp)
                
                actual_data_to_send = data_payload_recv[:dlc_recv] # Use only relevant bytes based on DLC

                # Basic validation (optional, but good)
                if not (0 <= can_id_recv <= 0x7FF): # For standard 11-bit ID
                     print(f"Warning: Received CAN ID {hex(can_id_recv)} from TCP seems out of standard 11-bit range.")
                     # Decide whether to proceed or skip. For now, we'll try to send.
                if not (0 <= dlc_recv <= 8):
                    print(f"Warning: Received DLC {dlc_recv} from TCP is invalid. Clamping to 8.")
                    dlc_recv = min(dlc_recv, 8) # Clamp DLC
                    actual_data_to_send = data_payload_recv[:dlc_recv]


                msg = can.Message(
                    arbitration_id=int(can_id_recv),      # Use the CAN ID received from TCP
                    data=list(actual_data_to_send),       # Use the data payload received, sliced by DLC
                    dlc=int(dlc_recv),                    # Use the DLC received
                    is_extended_id=False                  # Assume standard ID
                )
                bus.send(msg)
                print(f"TCP to CAN: Sent ID={hex(can_id_recv)}, DLC={dlc_recv}, Data={actual_data_to_send.hex()} to CAN bus")

            except socket.timeout: # From recv_full if it times out and running is still true
                if not running: break
                continue 
            except (socket.error, OSError) as e:
                if running:
                    print(f"TCP receive/CAN send error in tcp_to_can_handler: {e}, closing client connection.")
                # running = False # Let main loop handle global running
                return # Exit this handler thread
            except struct.error as e:
                print(f"Error unpacking data from TCP in tcp_to_can_handler: {e}. Received: {packed_data_from_tcp.hex() if packed_data_from_tcp else 'None'}")
                break 
            except Exception as e: 
                if running:
                    print(f"Unexpected error in tcp_to_can_handler loop: {e}")
                break

    except Exception as e: 
        if running:
            print(f"Unhandled error in TCP to CAN thread function: {e}")
    finally:
        print("TCP to CAN handler stopping.")


def handle_client(conn, addr, bus):
    """Handle a single client connection with two threads"""
    global running
    print(f"Client connected: {addr}")
    
    # Reset running flag for new client session if it was set to False by previous client disconnect
    # This part is tricky if 'running' is truly global for the whole server.
    # For simplicity, let's assume 'running' controls the threads for THIS client.
    # If 'running' is meant to shut down the whole server, this needs rethinking.
    # For now, let's make a local_running for these threads.
    local_running = True 
    
    # Create a wrapper for can_to_tcp_handler that uses local_running
    def can_to_tcp_wrapper(conn_w, bus_w, lr_flag_obj):
        try:
            while lr_flag_obj[0]:
                msg = bus_w.recv(timeout=0.1)
                if not lr_flag_obj[0]: break
                if msg and conn_w:
                    can_id = msg.arbitration_id
                    dlc = msg.dlc
                    data_payload = bytes(msg.data).ljust(8, b'\x00')
                    packed_data_to_tcp = struct.pack("IB8s", can_id, dlc, data_payload)
                    try:
                        conn_w.sendall(packed_data_to_tcp)
                    except (socket.error, OSError):
                        print(f"TCP send error (can_to_tcp for {addr}), closing client.")
                        lr_flag_obj[0] = False # Signal other thread for this client
                        return
        except Exception as e_w:
            print(f"CAN to TCP wrapper error for {addr}: {e_w}")
        finally:
            print(f"CAN to TCP wrapper for {addr} stopping.")


    # Create a wrapper for tcp_to_can_handler that uses local_running
    def tcp_to_can_wrapper(conn_w, bus_w, lr_flag_obj):
        try:
            while lr_flag_obj[0]:
                packed_data_from_tcp = recv_full(conn_w, BUFFER_SIZE) # BUFFER_SIZE = 13
                if not lr_flag_obj[0]: break
                if not packed_data_from_tcp:
                    print(f"TCP connection (tcp_to_can for {addr}) closed by client or recv_full error.")
                    lr_flag_obj[0] = False # Signal other thread
                    return
                try:
                    can_id_recv, dlc_recv, data_payload_recv = struct.unpack("IB8s", packed_data_from_tcp)
                    actual_data_to_send = data_payload_recv[:dlc_recv]
                    
                    # Basic validation
                    if not (0 <= can_id_recv <= 0x7FF): 
                         print(f"Warning: RX from TCP for {addr}: CAN ID {hex(can_id_recv)} out of range.")
                    if not (0 <= dlc_recv <= 8):
                        print(f"Warning: RX from TCP for {addr}: DLC {dlc_recv} invalid. Clamping.")
                        dlc_recv = min(dlc_recv, 8)
                        actual_data_to_send = data_payload_recv[:dlc_recv]

                    msg = can.Message(
                        arbitration_id=int(can_id_recv), data=list(actual_data_to_send),
                        dlc=int(dlc_recv), is_extended_id=False
                    )
                    bus_w.send(msg)
                    print(f"TCP to CAN ({addr}): Sent ID={hex(can_id_recv)}, DLC={dlc_recv}, Data={actual_data_to_send.hex()}")
                except struct.error as e_w:
                    print(f"Error unpacking TCP data for {addr}: {e_w}. Data: {packed_data_from_tcp.hex() if packed_data_from_tcp else 'None'}")
                    lr_flag_obj[0] = False; return
                except (socket.error, OSError) as e_w: # Should be caught by recv_full, but as a safeguard
                    print(f"Socket error in tcp_to_can_wrapper for {addr}: {e_w}")
                    lr_flag_obj[0] = False; return
        except Exception as e_w:
            print(f"TCP to CAN wrapper error for {addr}: {e_w}")
        finally:
            print(f"TCP to CAN wrapper for {addr} stopping.")


    lr_flag_obj = [True] # Use a list to pass by reference to threads

    can_thread = threading.Thread(target=can_to_tcp_wrapper, args=(conn, bus, lr_flag_obj), daemon=True)
    tcp_thread = threading.Thread(target=tcp_to_can_wrapper, args=(conn, bus, lr_flag_obj), daemon=True)
    
    can_thread.start()
    tcp_thread.start()
    
    try:
        while lr_flag_obj[0] and running: # Check global running flag as well
            # Keep main thread for this client alive while sub-threads run
            # and global 'running' is true
            if not can_thread.is_alive() or not tcp_thread.is_alive():
                lr_flag_obj[0] = False # If one dies, signal the other
            time.sleep(0.1)
    except KeyboardInterrupt: # Allow Ctrl+C to stop this client handling and server
        print(f"KeyboardInterrupt in handle_client for {addr}")
        lr_flag_obj[0] = False
        global running # Declare intent to modify global
        running = False # Signal main server loop to stop
    finally:
        print(f"Stopping threads for client {addr}...")
        lr_flag_obj[0] = False # Ensure threads are signaled to stop
        if can_thread.is_alive():
            can_thread.join(timeout=0.5)
        if tcp_thread.is_alive():
            tcp_thread.join(timeout=0.5)
        print(f"Closing connection with {addr}")
        try:
            conn.shutdown(socket.SHUT_RDWR) # Gracefully shutdown send/receive
        except:
            pass
        try:
            conn.close()
        except:
            pass
        print(f"Connection with {addr} fully closed.")


def main():
    global running
    running = True # Ensure running is true at start
    
    # Initialize CAN bus
    bus = None
    try:
        # Ensure CAN interface is down before trying to set bitrate, then up
        # This can sometimes help if 'ip link set canX type can bitrate ...' fails
        # when the interface is already up with a different config.
        print(f"Attempting to configure {CAN_CHANNEL}...")
        os.system(f"sudo ip link set {CAN_CHANNEL} down")
        time.sleep(0.1)
        os.system(f"sudo ip link set {CAN_CHANNEL} type can bitrate 1000000")
        time.sleep(0.1)
        os.system(f"sudo ip link set {CAN_CHANNEL} up")
        time.sleep(0.1)
        bus = can.interface.Bus(channel=CAN_CHANNEL, bustype='socketcan', receive_own_messages=False)
        print(f"CAN bus '{CAN_CHANNEL}' initialized")
    except Exception as e:
        print(f"Failed to initialize CAN bus '{CAN_CHANNEL}': {e}")
        print("Please ensure the CAN interface is properly configured (e.g., using 'sudo ip link set can1 up type can bitrate 1000000').")
        return

    try:
        with ensure_port_available(TCP_IP, TCP_PORT) as server_socket:
            server_socket.settimeout(1.0) # Timeout for server_socket.accept()
            print(f"TCP Server listening on {TCP_IP}:{TCP_PORT}")
            client_threads = []
            while running:
                try:
                    print("Waiting for new TCP connection...")
                    conn, addr = server_socket.accept()
                    # For each client, create a new thread to handle it
                    # This allows multiple Simulink instances (or other clients) if needed,
                    # though typically one Simulink model will connect.
                    client_handler_thread = threading.Thread(target=handle_client, args=(conn, addr, bus), daemon=True)
                    client_threads.append(client_handler_thread)
                    client_handler_thread.start()
                    
                    # Clean up finished client threads (optional, good practice)
                    client_threads = [t for t in client_threads if t.is_alive()]

                except socket.timeout: # From server_socket.accept()
                    if not running: # Check if shutdown was requested during timeout
                        break
                    continue # Continue waiting for connections if still running
                except KeyboardInterrupt:
                    print("\nShutdown requested by Ctrl+C in main server loop.")
                    running = False
                    break 
                except Exception as e:
                    print(f"Error accepting new connection: {e}")
                    time.sleep(1) # Wait a bit before retrying to accept
            
            print("Main server loop ending. Waiting for client threads to finish...")
            for t in client_threads:
                if t.is_alive():
                    t.join(timeout=1.0) # Give client handlers time to finish

    except RuntimeError as e: # From ensure_port_available
        print(f"RuntimeError during server setup: {e}")
    except KeyboardInterrupt: # Catch Ctrl+C if it happens before accept loop
        print("\nShutdown requested by Ctrl+C during server setup.")
        running = False
    except Exception as e:
        print(f"Unhandled exception in main: {e}")
    finally:
        print("Initiating final cleanup...")
        running = False # Ensure all threads know to stop
        if bus:
            print("Shutting down CAN bus interface...")
            bus.shutdown()
        print("Server shutdown complete.")

if __name__ == "__main__":
    main()