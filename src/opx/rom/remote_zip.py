"""Reading a few images out of an official OTA package on the server, without downloading all of it.

The package is a zip whose payload.bin is stored (not compressed), so the zip's directory, the payload's
manifest and one partition's data are each a range request away. Used to fetch abl / engineering_cdt
(a few MB) from a 9 GB package. The link and request headers are the phone updater's (otadl), and an
expired signed link is renewed by asking the original link again.
"""

from __future__ import annotations

import io
import struct
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from opx import otadl
from opx.rom import payload as pl

BLOCK = 256 * 1024  # read granularity: the zip directory and the manifest come in a few requests


class RemoteError(RuntimeError):
    pass


class HttpReader(io.RawIOBase):
    """A seekable read-only file over HTTP range requests (one small cache block)."""

    def __init__(self, source_url: str, headers: dict[str, str], hosts: tuple[str, ...] | None = None,
                 opener=None):
        super().__init__()
        self.source, self.headers, self.hosts = source_url, headers, hosts
        self.opener = opener or urllib.request.urlopen
        try:
            target = otadl.probe(source_url, headers, self.opener, hosts)
        except otadl.DownloadError as e:
            raise RemoteError(str(e)) from e
        if not (target.ranges and target.size):
            raise RemoteError("The server doesn't allow partial downloads for this package.")
        self.url, self.size = target.url, target.size
        self.pos = 0
        self.cache: tuple[int, bytes] = (-1, b"")
        self.requests = 0
        self.renewed = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self.pos, 2: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def _fetch(self, start: int, end: int) -> bytes:
        """Bytes start..end (inclusive), renewing an expired link once or twice."""
        for _attempt in range(3):
            req = urllib.request.Request(self.url, headers={**self.headers, "Range": f"bytes={start}-{end}"})
            self.requests += 1
            try:
                with self.opener(req, timeout=60) as resp:
                    status = getattr(resp, "status", None) or resp.getcode()
                    data = resp.read()
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 410) and self.renewed < 2:
                    self.renewed += 1
                    try:
                        self.url = otadl.probe(self.source, self.headers, self.opener, self.hosts).url
                    except otadl.DownloadError as err:
                        raise RemoteError(str(err)) from err
                    continue
                raise RemoteError(f"The official server refused part of the package (HTTP {e.code}).") from e
            except (urllib.error.URLError, OSError) as e:
                raise RemoteError(f"Can't reach the official server: {getattr(e, 'reason', e)}") from e
            if status != 206 or len(data) != end - start + 1:
                raise RemoteError("The official server sent the wrong part of the package.")
            return data
        raise RemoteError("The official server keeps refusing the download link.")

    def read_at(self, offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        if offset < 0 or offset + length > self.size:
            raise RemoteError("read past the end of the package")
        start, data = self.cache
        if start <= offset and offset + length <= start + len(data):
            return data[offset - start:offset - start + length]
        if length >= BLOCK:  # big reads (partition data) go straight through
            return self._fetch(offset, offset + length - 1)
        end = min(self.size, offset + BLOCK) - 1
        data = self._fetch(offset, end)
        self.cache = (offset, data)
        return data[:length]

    def readinto(self, b) -> int:
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        chunk = self.read_at(self.pos, n)
        b[:n] = chunk
        self.pos += n
        return n


class RemoteSource(pl.ByteSource):
    """payload.bin inside the remote zip, as a payload ByteSource."""

    def __init__(self, reader: HttpReader, base: int, size: int, label: str):  # noqa: D107
        self.reader, self.base, self.size, self.label = reader, base, size, label
        self.path = Path(label)

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0 or offset + length > self.size:
            raise pl.PayloadError("read past the end of the payload")
        return self.reader.read_at(self.base + offset, length)


def open_payload(reader: HttpReader) -> pl.Payload:
    """The payload of a remote OTA zip (only its directory and manifest are read)."""
    try:
        zf = zipfile.ZipFile(reader)
        info = zf.getinfo("payload.bin")
    except (zipfile.BadZipFile, KeyError) as e:
        raise RemoteError("This package has no payload.bin: not a full OTA zip.") from e
    if info.compress_type != zipfile.ZIP_STORED:
        raise RemoteError("payload.bin is compressed inside this package.")
    header = reader.read_at(info.header_offset, 30)
    if header[:4] != b"PK\x03\x04":
        raise RemoteError("The package's zip structure is damaged.")
    name_len, extra_len = struct.unpack("<HH", header[26:30])
    base = info.header_offset + 30 + name_len + extra_len
    try:
        return pl.parse(RemoteSource(reader, base, info.file_size, f"{reader.source}!payload.bin"))
    except pl.PayloadError as e:
        raise RemoteError(f"Can't read the package's payload: {e}") from e


def fetch_images(reader: HttpReader, names: list[str], out_dir: Path) -> dict[str, Path]:
    """Extract `names` from the remote package into out_dir/<name>.img (hash-checked by payload.extract)."""
    payload = open_payload(reader)
    out_dir.mkdir(parents=True, exist_ok=True)
    made = {}
    for name in names:
        try:
            made[name] = pl.extract(payload, name, out_dir / f"{name}.img")
        except (KeyError, pl.PayloadError) as e:
            raise RemoteError(f"Can't take {name} from the package: {e}") from e
    return made
