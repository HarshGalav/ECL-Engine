"""Make .xlsx/.docx files byte-reproducible.

Both formats are ZIP archives whose entries carry the wall-clock time, and the libraries
stamp a 'modified' property. The archive is rewritten with fixed entry timestamps and
properties set to the reporting date (ADR 0016).
"""

from __future__ import annotations

import re
import zipfile
from datetime import date
from pathlib import Path

ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_STAMP = re.compile(rb"(<dcterms:(created|modified)[^>]*>)[^<]*(</dcterms:)")


def normalise(path: Path, as_of: date) -> None:
    stamp = f"{as_of.isoformat()}T00:00:00Z".encode()
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w") as dst:
        for name in sorted(src.namelist(), key=lambda n: (n != "[Content_Types].xml", n)):
            info = zipfile.ZipInfo(name, ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            data = src.read(name)
            if name == "docProps/core.xml":
                data = _STAMP.sub(rb"\g<1>" + stamp + rb"\g<3>", data)
            dst.writestr(info, data, compresslevel=6)
    tmp.replace(path)
