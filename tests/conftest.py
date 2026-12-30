import socketserver
import struct
import threading

import pytest

from ecoflow_insights import db

BASE = 40001


class FakeBattery(socketserver.ThreadingTCPServer):
    """Speaks just enough Modbus TCP. Registers not in the dict do not exist."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.registers = {}
        self.functions = set()
        self.offline = False
        self.errors = {}  # offset: the error a register answers with
        self.drops = set()  # offsets that make it close the connection
        super().__init__(("127.0.0.1", 0), Handler)

    def put(self, offset, fmt, *values):
        raw = struct.pack(">" + fmt, *values)
        for i, (word,) in enumerate(struct.iter_unpack(">H", raw)):
            self.registers[BASE + offset + i] = word


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while head := self.rfile.read(12):
            tid, _, _, unit, function, address, count = struct.unpack(">HHHBBHH", head)
            self.server.functions.add(function)
            asked = range(address - BASE, address - BASE + count)
            if self.server.offline or self.server.drops.intersection(asked):
                return
            try:
                words = [self.server.registers[address + i] for i in range(count)]
                body = struct.pack(f">BB{count}H", 3, count * 2, *words)
            except KeyError:
                body = bytes([0x83, 2])
            if error := next((self.server.errors[o] for o in asked if o in self.server.errors), None):
                body = bytes([0x83, error])
            self.wfile.write(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)


def pytest_addoption(parser):
    parser.addoption("--save-pages", action="store_true", help="accept what the pages say now as right, after a change that was meant")


@pytest.fixture
def battery():
    server = FakeBattery()
    server.put(0x0003, "16s", b"ES21TEST00000001")
    server.put(0x000B, "I", 0x01010722)
    server.put(0x0206, "4fH", 400.0, 10.0, 0.0, -390.0, 55)
    server.put(0x0016, "h", 390)
    server.put(0x2401, "f", 0.0)
    server.put(0x0870, "f", 41.5)
    server.put(0x0821, "H", 55)  # pack 1 exists, packs 2 and 3 do not
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "test.db")
    yield connection
    connection.close()
