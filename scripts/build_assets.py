"""Build immutable browser assets and a template manifest from readable sources."""
from pathlib import Path
import hashlib
import json
import re

root = Path(__file__).resolve().parents[1] / "static"
target = root / "build"
target.mkdir(exist_ok=True)
manifest = {}


def compact_css(text: str) -> bytes:
    s = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*([{};:,])\s*", r"\1", s)
    return s.replace(";}", "}").encode("utf-8")


for folder in ("js", "css"):
    for source in sorted((root / folder).glob("*." + folder)):
        raw = source.read_text(encoding="utf-8")
        data = compact_css(raw) if folder == "css" else raw.encode("utf-8")
        name = f"{source.stem}.{hashlib.sha256(data).hexdigest()[:16]}{source.suffix}"
        (target / name).write_bytes(data)
        manifest[source.relative_to(root).as_posix()] = name

(target / "manifest.json").write_text(
    json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
)
for obsolete in target.iterdir():
    if obsolete.name not in {*manifest.values(), "manifest.json"}:
        obsolete.unlink()