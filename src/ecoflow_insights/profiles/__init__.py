"""Device profiles: which registers exist, and how to read them. The maps are TOML data."""
import math
import struct
import tomllib
from dataclasses import dataclass
from importlib import resources

from ..modbus import ModbusError

_FORMATS = {"u16": ">H", "i16": ">h", "u32": ">I", "i32": ">i", "f32": ">f"}
_MAX_WORDS = 125


@dataclass(frozen=True)
class Register:
    key: str
    offset: int
    type: str
    unit: str
    kind: str = "gauge"
    poll: str = "slow"
    min: float | None = None
    max: float | None = None
    deadband: float = 0

    @property
    def words(self):
        if self.type == "version":
            return 2
        if self.type.startswith("str"):
            return int(self.type[3:])
        return struct.calcsize(_FORMATS[self.type]) // 2

    def decode(self, raw):
        if self.type == "version":
            return ".".join(str(b) for b in raw)
        if self.type.startswith("str"):
            return raw.split(b"\0")[0].decode("ascii", "replace").strip()
        return struct.unpack(_FORMATS[self.type], raw)[0]

    def plausible(self, value):
        if isinstance(value, str):
            return True
        return (math.isfinite(value)
                and (self.min is None or value >= self.min)
                and (self.max is None or value <= self.max))


class Profile:
    def __init__(self, data):
        self.name = data["name"]
        self.base_address = data["base_address"]
        self.serial_prefixes = data["serial_prefixes"]
        self.registers = [Register(key=k, **v) for k, v in data["registers"].items()]

    def polled(self, poll):
        return [r for r in self.registers if r.poll == poll]


def load_profiles():
    files = resources.files(__name__).iterdir()
    return [Profile(tomllib.loads(f.read_text("utf-8")))
            for f in sorted(files, key=lambda f: f.name) if f.name.endswith(".toml")]


def _blocks(registers):
    """Group adjacent registers so each group can be read in one request."""
    block, end = [], None
    for reg in sorted(registers, key=lambda r: r.offset):
        if block and (reg.offset != end or end + reg.words - block[0].offset > _MAX_WORDS):
            yield block
            block = []
        block.append(reg)
        end = reg.offset + reg.words
    if block:
        yield block


class Reader:
    """Reads a profile's registers, remembering the ones this device does not have."""

    def __init__(self, client, profile):
        self.client = client
        self.profile = profile
        self.unsupported = set()
        self.answered = set()
        self.doubtful = set()  # what was being read when the connection broke. Read last, so the rest comes first.

    def read(self, registers, refused=None, values=None):
        """Return {key: value} for every register the device supports.

        One that it has but does not want to give raises an error, or is added to `refused` if that is a dict.
        `values` can be a dict to fill, to have what was read even if the connection breaks on the way.
        """
        values = {} if values is None else values
        blocks = _blocks(r for r in registers if r.key not in self.unsupported)
        for block in sorted(blocks, key=lambda block: any(reg.key in self.doubtful for reg in block)):
            keys = {reg.key for reg in block}
            try:
                self._read_block(block, values, refused)
            except OSError:
                self.doubtful |= keys
                raise
            self.doubtful -= keys
        return values

    def _read_block(self, block, values, refused):
        start = block[0].offset
        count = block[-1].offset + block[-1].words - start
        try:
            raw = self.client.read(self.profile.base_address + start, count)
        except ModbusError as error:
            # 2 = no such register. Anything else may be temporary, and so is this for one that answered before.
            missing = error.code == 2 and not (len(block) == 1 and block[0].key in self.answered)
            if not missing and refused is None:
                raise
            if len(block) > 1:  # find out which ones it is about
                for reg in block:
                    self._read_block([reg], values, refused)
            elif missing:
                self.unsupported.add(block[0].key)
            else:
                refused[block[0].key] = error
            return
        for reg in block:
            at = (reg.offset - start) * 2
            values[reg.key] = reg.decode(raw[at:at + reg.words * 2])
            self.answered.add(reg.key)


def identify(client):
    """Return (reader, info, model) for whichever supported device is connected."""
    for profile in load_profiles():
        reader = Reader(client, profile)
        info = reader.read(profile.polled("info"))
        model = profile.serial_prefixes.get(info.get("serial", "")[:4])
        if model:
            return reader, info, model
    raise LookupError("Connected, but this is not a supported model. "
                      "See 'Adding a model' in the README.")
