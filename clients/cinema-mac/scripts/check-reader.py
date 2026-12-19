"""Loopback-only media fixture for check-reader.swift. No library or credentials."""
import http.server
import re
import subprocess
import sys
import threading
import time

SIZE = 64 * 1024 * 1024


class Media(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    resumed = False
    dropped_empty = False
    failed_hint = False
    first_slow = True
    slow_hedge_primary_started = False
    slow_hedged = False
    slow_alt_primary_started = False
    slow_alt_failed = False
    idle_stall_first = True
    idle_resumed = False

    def handle(self):
        try:
            super().handle()
        except ConnectionResetError:
            pass  # Cancelling an in-flight range closes its HTTP connection.

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/promote" and Media.first_slow:
            Media.first_slow = False
            time.sleep(4)
            return
        if self.path == "/stall":
            time.sleep(4)
            return
        start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
        end = min(SIZE - 1, end)
        if self.path == "/drop" and start == 65536:
            Media.resumed = True
        if self.path == "/hint" and start == SIZE - 256 * 1024:
            Media.failed_hint = True
            self.send_error(503)
            return
        if self.path == "/slow-hedge":
            is_primary = not Media.slow_hedge_primary_started and start == 0
            if is_primary:
                Media.slow_hedge_primary_started = True
            else:
                if start > 0:
                    Media.slow_hedged = True
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            chunk = bytes(range(251)) * 1024
            try:
                if is_primary:
                    # Drip ~64 KB/s so watchdog triggers slow HoL hedge while primary still overlaps.
                    while start <= end:
                        step = min(4096, end - start + 1)
                        self.wfile.write(chunk[start % 251:][:step])
                        self.wfile.flush()
                        start += step
                        time.sleep(0.06)
                else:
                    # Brief delay lets primary advance past altStart to test overlap trimming.
                    time.sleep(0.08)
                    while start <= end:
                        data = chunk[start % 251:][:end - start + 1]
                        self.wfile.write(data)
                        start += len(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self.path == "/slow-hedge-alt-fail":
            is_primary = not Media.slow_alt_primary_started and start == 0
            if is_primary:
                Media.slow_alt_primary_started = True
            else:
                Media.slow_alt_failed = True
                self.send_error(503)
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            chunk = bytes(range(251)) * 1024
            try:
                # Start slow until alternate fails, then deliver remaining bytes at full speed.
                for _ in range(8):
                    if start > end:
                        break
                    step = min(4096, end - start + 1)
                    self.wfile.write(chunk[start % 251:][:step])
                    self.wfile.flush()
                    start += step
                    time.sleep(0.06)
                while start <= end:
                    data = chunk[start % 251:][:end - start + 1]
                    self.wfile.write(data)
                    start += len(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self.path == "/idle-stall":
            is_first = Media.idle_stall_first and start == 0
            if is_first:
                Media.idle_stall_first = False
            elif start == 32768:
                Media.idle_resumed = True
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            chunk = bytes(range(251)) * 1024
            try:
                if is_first:
                    sent = 0
                    while sent < 32768 and start <= end:
                        step = min(8192, 32768 - sent, end - start + 1)
                        self.wfile.write(chunk[start % 251:][:step])
                        self.wfile.flush()
                        start += step
                        sent += step
                    # Stall silently without closing socket until client idle timeout cancels.
                    time.sleep(5)
                else:
                    while start <= end:
                        data = chunk[start % 251:][:end - start + 1]
                        self.wfile.write(data)
                        start += len(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(200 if self.path == "/ignored" else 206)
        offset = start + int(self.path == "/wrong")
        self.send_header("Content-Range", f"bytes {offset}-{end}/{SIZE}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if self.path == "/truncated" or (self.path == "/drop" and start == 0):
            self.close_connection = True
            if self.path == "/drop" and not Media.dropped_empty:
                Media.dropped_empty = True
                return
            end = start + (0 if self.path == "/truncated" else 65535)
        chunk = bytes(range(251)) * 1024
        if self.path == "/hint" and start == 0:
            self.wfile.write(bytes.fromhex("1a45dfa3"))
            start = 4
        try:
            while start <= end:
                data = chunk[start % 251:][:end - start + 1]
                self.wfile.write(data)
                start += len(data)
            if self.path == "/drop" and self.close_connection:
                # Let URLSession deliver the partial payload before the FIN.
                time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Media) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        subprocess.run([sys.argv[1], f"http://127.0.0.1:{server.server_port}"], check=True, timeout=30)
        assert Media.resumed and Media.failed_hint
        assert Media.slow_hedged, "expected slow HoL hedge alternate request"
        assert Media.slow_alt_failed, "expected slow hedge failing alternate request"
        assert Media.idle_resumed, "expected idle-timeout range resume at 32768"
        server.shutdown()
