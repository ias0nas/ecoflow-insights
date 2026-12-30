"""A deliberately read-only Modbus TCP client: function code 03 is all it knows."""
import socket
import struct
import time

TIMEOUT = 15       # seconds. Owners report short stalls that recover without reconnecting.
RECONNECT_GAP = 1  # seconds. The battery ignores a connection made right after another closes.


class ModbusError(Exception):
    """The device answered, but refused the request."""

    def __init__(self, code):
        super().__init__(f"modbus exception {code}")
        self.code = code


class Client:
    """One connection. The battery serves one client at a time: a second one cuts off the first."""

    _closed_at = {}

    def __init__(self, host, port=502, unit=1, timeout=TIMEOUT):
        self.unit = unit
        self._tid = 0
        self._address = (host, port)
        since_close = time.monotonic() - self._closed_at.get(self._address, float("-inf"))
        time.sleep(max(0, RECONNECT_GAP - since_close))
        self._sock = socket.create_connection(self._address, timeout=timeout)

    def close(self):
        self._sock.close()
        self._closed_at[self._address] = time.monotonic()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _receive(self, size):
        data = b""
        while len(data) < size:
            chunk = self._sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError("device closed the connection")
            data += chunk
        return data

    def read(self, address, count):
        """Return count registers as big-endian bytes."""
        self._tid = (self._tid + 1) & 0xFFFF
        self._sock.sendall(struct.pack(">HHHBBHH", self._tid, 0, 6, self.unit, 3, address, count))
        tid, _, length, _ = struct.unpack(">HHHB", self._receive(7))
        if tid != self._tid or not 3 <= length <= 254:
            raise ConnectionError("response does not match the request")
        body = self._receive(length - 1)
        if body[0] == 0x83:
            raise ModbusError(body[1])
        if body[0] != 3 or body[1] != count * 2 or len(body) != count * 2 + 2:
            raise ConnectionError("malformed response")
        return body[2:]
