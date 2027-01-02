"""A made-up battery on this computer, for trying an update. It answers until it is stopped."""
import socketserver
import struct

PORT = 18502
SERIAL = "ES21TEST00000001"
BASE = 40001
registers = {}


def put(offset, fmt, *values):
    for i, (word,) in enumerate(struct.iter_unpack(">H", struct.pack(">" + fmt, *values))):
        registers[BASE + offset + i] = word


put(0x0003, "16s", SERIAL.encode())
put(0x000B, "I", 0x01010722)
put(0x0206, "4fH", 400.0, 10.0, 0.0, -390.0, 55)
put(0x0016, "h", 390)
put(0x2401, "f", 0.0)
put(0x0870, "f", 41.5)
put(0x0821, "H", 55)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while head := self.rfile.read(12):
            tid, _, _, unit, _, address, count = struct.unpack(">HHHBBHH", head)
            try:
                body = struct.pack(f">BB{count}H", 3, count * 2, *[registers[address + i] for i in range(count)])
            except KeyError:
                body = bytes([0x83, 2])  # there is no such register
            self.wfile.write(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)


if __name__ == "__main__":
    Server(("127.0.0.1", PORT), Handler).serve_forever()
