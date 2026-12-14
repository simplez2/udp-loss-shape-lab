"""Single-request HTTPS experiment for an operator-selected local UDP service."""
import argparse
import http.client
import ipaddress
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import socket
from socketserver import ThreadingMixIn
import ssl
import sys
import threading


LIMIT = 1200
IO_TIMEOUT = 5.0
UDP_TIMEOUT = 1.0
MEDIA = "application/octet-stream"
PAGE = b"""<!doctype html><meta charset="utf-8"><title>UDP lab</title>
<h1>UDP lab</h1><p>HTTPS request/reply experiment.
POST /datagram requires a client certificate. One fixed local UDP service.</p>"""


def tls_context(role, cert, key, trust):
    ctx = ssl.SSLContext(role)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_alpn_protocols(["http/1.1"])
    # Do not inherit public roots for client authentication.
    ctx.load_verify_locations(cafile=str(trust))
    ctx.load_cert_chain(cert, key)
    if role == ssl.PROTOCOL_TLS_SERVER:
        # GET / is public. Check the pinned peer separately on every POST.
        ctx.verify_mode = ssl.CERT_OPTIONAL
    return ctx


def body_length(headers):
    if "Transfer-Encoding" in headers:
        return None
    sizes = headers.get_all("Content-Length", [])
    if len(sizes) != 1 or not re.fullmatch(r"[1-9][0-9]{0,3}", sizes[0]):
        return None
    return int(sizes[0])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        # Do not retain request lines, headers or payloads.
        pass

    def reply(self, status, data=b"", content_type=MEDIA):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def handle_expect_100(self):
        self.reply(417)
        return False

    def do_GET(self):
        if self.path == "/":
            self.reply(200, PAGE, "text/html; charset=utf-8")
        else:
            self.reply(404)

    def do_POST(self):
        if self.path != "/datagram":
            return self.reply(404)
        if self.connection.getpeercert(binary_form=True) != self.server.client_der:
            return self.reply(403)
        hosts = self.headers.get_all("Host", [])
        if (self.request_version != "HTTP/1.1" or len(hosts) != 1 or not hosts[0].strip()
                or self.headers.defects or "Expect" in self.headers):
            return self.reply(400)
        if self.headers.get_all("Content-Type") != [MEDIA]:
            return self.reply(415)
        n = body_length(self.headers)
        if n is None:
            return self.reply(400)
        if n > LIMIT:
            return self.reply(413)
        data = self.rfile.read(n)
        if len(data) != n:
            return self.reply(400)
        # One ephemeral source port per exchange; never accept a target from HTTP.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.settimeout(UDP_TIMEOUT)
                udp.connect(("127.0.0.1", self.server.udp_port))
                udp.send(data)
                response = udp.recv(LIMIT + 1)
        except TimeoutError:
            return self.reply(504)
        except OSError:
            return self.reply(502)
        if not 1 <= len(response) <= LIMIT:
            return self.reply(502)
        self.reply(200, response)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True

    def __init__(self, addr, udp_port, cert, key, client_cert):
        self.udp_port = udp_port
        self.context = tls_context(ssl.PROTOCOL_TLS_SERVER, cert, key, client_cert)
        self.client_der = ssl.PEM_cert_to_DER_cert(Path(client_cert).read_text("ascii"))
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(addr, Handler)

    def process_request(self, request, addr):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, addr)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, addr):
        try:
            request.settimeout(IO_TIMEOUT)
            with self.context.wrap_socket(request, server_side=True) as conn:
                self.finish_request(conn, addr)
                # Send TLS close_notify before the socket closes. An unread body
                # from an early HTTP rejection can otherwise reset the stream.
                conn.settimeout(0.25)
                conn.unwrap().close()
        except OSError:
            # Includes untrusted certificates, peers closing early, and idle peers.
            pass
        finally:
            request.close()
            self.slots.release()


def exchange(host, port, ctx, data):
    if not 1 <= len(data) <= LIMIT:
        raise ValueError(f"expected 1..{LIMIT} input bytes")
    conn = http.client.HTTPSConnection(host, port, context=ctx, timeout=IO_TIMEOUT)
    try:
        conn.request("POST", "/datagram", data, {"Content-Type": MEDIA})
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"HTTP {resp.status}")
        n = body_length(resp.headers)
        if n is None or n > LIMIT or resp.headers.get_all("Content-Type") != [MEDIA]:
            raise ValueError("invalid response framing")
        data = resp.read(n)
        if len(data) != n:
            raise ValueError("incomplete response")
        return data
    finally:
        conn.close()


def port(value):
    n = int(value)
    if not 1 <= n <= 65535:
        raise argparse.ArgumentTypeError("expected port 1..65535")
    return n


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    server = commands.add_parser("serve")
    client = commands.add_parser("send")
    for cmd in (server, client):
        cmd.add_argument("--port", type=(int if cmd is server else port), default=8443)
        cmd.add_argument("--cert", required=True)
        cmd.add_argument("--key", required=True)
    server.add_argument("--bind", type=ipaddress.IPv4Address, default="127.0.0.1")
    server.add_argument("--udp-port", type=port, required=True)
    server.add_argument("--client-cert", required=True)
    client.add_argument("--host", default="127.0.0.1")
    client.add_argument("--server-ca", required=True)
    args = parser.parse_args()
    if args.mode == "serve":
        if not 0 <= args.port <= 65535:
            parser.error("expected port 0..65535")
        if not any(args.bind in ipaddress.IPv4Network(net) for net in
                   ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            parser.error("use a specific loopback or private IPv4 address")
        addr = (str(args.bind), args.port)
        with Server(addr, args.udp_port, args.cert, args.key, args.client_cert) as svc:
            print(f"HTTPS listening at {addr[0]}:{svc.server_port}", flush=True)
            svc.serve_forever()
    else:
        ctx = tls_context(ssl.PROTOCOL_TLS_CLIENT, args.cert, args.key, args.server_ca)
        payload = sys.stdin.buffer.read(LIMIT + 1)
        sys.stdout.buffer.write(exchange(args.host, args.port, ctx, payload))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, http.client.HTTPException) as err:
        sys.exit(str(err))
