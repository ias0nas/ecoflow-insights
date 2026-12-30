"""What is on the local network: batteries, which announce themselves once Modbus TCP is enabled, and other recorders."""
import socket
import threading
import time
from dataclasses import dataclass

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf

SERVICE = "_ecoflow._tcp.local."
RECORDER = "_ecoflow-log._tcp.local."  # what a recorder announces, so that a second one is noticed before it is installed


@dataclass(frozen=True)
class Found:
    model: str
    serial: str
    host: str
    port: int


def discover(seconds=20):
    """Look until something answers. Replies often get lost, and a fresh attempt helps."""
    deadline = time.monotonic() + seconds
    while True:
        found = _attempt()
        if found or time.monotonic() >= deadline:
            return found


def _attempt(wait=4, linger=1.5):
    names = set()

    def on_change(zeroconf, service_type, name, state_change):
        names.add(name)

    with Zeroconf() as zc:
        ServiceBrowser(zc, SERVICE, handlers=[on_change])
        give_up = time.monotonic() + wait
        while not names and time.monotonic() < give_up:
            time.sleep(0.1)
        if names:
            time.sleep(linger)  # there may be more than one battery
        found = []
        for name in sorted(names):
            info = zc.get_service_info(SERVICE, name)
            addresses = info.parsed_scoped_addresses() if info else []
            if not addresses:
                continue
            text = {k.decode(): (v or b"").decode() for k, v in info.properties.items()}
            host = next((a for a in addresses if ":" not in a), addresses[0])
            found.append(Found(text.get("model", "?"), text.get("serial", ""), host, info.port))
        return found


def computer():
    """The name of this computer, as people know it."""
    return socket.gethostname().removesuffix(".local").split(".")[0] or "this computer"


def own_address():
    """This computer's address on the local network, or None. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # an address that belongs to nobody
            found = s.getsockname()[0]
        except OSError:
            return None
    return None if found.startswith("127.") else found


def recorders(seconds=4):
    """The names of the computers here that are recording. Not every network passes these messages on."""
    names = set()
    try:
        with Zeroconf() as zc:
            ServiceBrowser(zc, RECORDER, handlers=[lambda name, **_: names.add(name.removesuffix(f".{RECORDER}"))])
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                time.sleep(0.1)
    except OSError:
        pass  # without a network there is no other computer either
    return sorted(names)


class Announcer:
    """Says on the network that this computer is recording, and nothing more. If it fails, nobody is worse off."""

    def __init__(self):
        self._address = self._zc = None
        self._lock = threading.Lock()

    def refresh(self):
        """When there is a network, and again if this computer has another address on it. Does not keep anyone waiting."""
        threading.Thread(target=self._announce, daemon=True).start()

    def _announce(self):
        with self._lock:
            address = own_address()
            if address == self._address:
                return
            self._close()
            try:
                self._zc = Zeroconf()
                # Without asking who has this name: after a crash that would be this computer itself, for a while
                self._zc.register_service(ServiceInfo(RECORDER, f"{computer()}.{RECORDER}", port=1), cooperating_responders=True)
                self._address = address
            except Exception:
                self._close()

    def _close(self):
        if self._zc:
            self._zc.close()
        self._zc = self._address = None

    def close(self):
        with self._lock:
            self._close()
