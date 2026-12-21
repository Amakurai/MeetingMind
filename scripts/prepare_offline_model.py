"""Download the pinned multilingual CTranslate2 model for an optional offline build."""

from __future__ import annotations

import argparse
import hashlib
import tempfile
from pathlib import Path
from urllib.request import urlopen

REVISION = "536b0662742c02347bc0e980a01041f333bce120"
ROOT = f"https://huggingface.co/Systran/faster-whisper-small/resolve/{REVISION}"
# Hugging Face reports the LFS SHA-256 for weights and Git blob IDs for text files.
FILES = {
    "config.json": "e5047537059bd8f182d9ca64c470201585015187",
    "tokenizer.json": "7818adb6de9fa3064d3ff81226fdd675be1f6344",
    "vocabulary.txt": "c9074644d9d1205686f16d411564729461324b75",
    "model.bin": "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
}


def matches(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    if len(expected) == 64:
        digest = hashlib.sha256()
    else:
        digest = hashlib.sha1(f"blob {path.stat().st_size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


def prepare(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        target = directory / name
        if matches(target, expected):
            print(f"Verified {name}")
            continue
        print(f"Downloading {name} ...", flush=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staged = Path(temporary) / name
            with urlopen(f"{ROOT}/{name}", timeout=90) as response, staged.open("wb") as out:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    out.write(chunk)
            if not matches(staged, expected):
                raise ValueError(f"Model file did not match {REVISION}: {name}")
            staged.replace(target)
        print(f"Verified {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    prepare(parser.parse_args().directory)
