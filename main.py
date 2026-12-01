from __future__ import annotations 
import socket
import threading

try:
    from server.http_server import handle_client
except ImportError:
    from http_server import handle_client

try:
    from server import db
except ImportError:
    import db

HOST = "0.0.0.0"
PORT = 8080
BACKLOG = 128

def run_server(host: str = HOST, port: int = PORT) -> None:
    db.init_db()
    # IPv4 + streaming TCP socket
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) # for resuing port after server stop
    server_sock.bind((host, port))
    server_sock.listen(BACKLOG)
    print(f"HTTP/TCP server listening on http://{host}:{port}")

    try:
        while True:
            client_sock, addr = server_sock.accept()
            thread = threading.Thread(
                target=handle_client,
                args =(client_sock, addr),
                daemon = True,
            )
            thread.start()
    except KeyboardInterrupt:
        print("\nServer shutting down...")
    finally:
        server_sock.close()

if __name__ == "__main__":
    run_server()