"""Prepare local Chinese-English OPUS-MT models using official Marian archives."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import ssl
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

import certifi
from ctranslate2.converters import OpusMTConverter


MODELS = {
    "zh-en": ("zho-eng", "9749101f963f552a270ff4de0c8b69c88f51c358d6b4cc87760aff2cffcf4067"),
    "en-zh": ("eng-zho", "ab90e5583fa3ec46d8c5c50f106cbd65221978cd052c7e2059981439325ae24b"),
}
WEIGHTS = "opus.spm32k-spm32k.transformer.model1.npz.best-perplexity.npz"
VOCAB = "opus.spm32k-spm32k.vocab.yml"
COPY = ("source.spm", "target.spm", "LICENSE", "README.md")
REQUIRED = {*COPY, "NOTICE.txt", "model.bin", "config.json", "shared_vocabulary.json"}


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def prepare(directory: Path, archives: Path | None = None) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for direction, (pair, expected) in MODELS.items():
        target = directory / direction
        url = f"https://object.pouta.csc.fi/Tatoeba-MT-models/{pair}/opus-2020-07-17.zip"
        if target.exists():
            manifest = target / "SHA256SUMS"
            lines = manifest.read_text(encoding="ascii").splitlines() if manifest.is_file() else []
            hashes = {line[66:]: line[:64] for line in lines}
            if REQUIRED <= hashes.keys() and all(
                (target / name).is_file() and sha256(target / name) == hashes[name] for name in REQUIRED
            ):
                print(f"Verified {direction}")
                continue
            raise ValueError(f"Use a new output directory or check the incomplete model: {target}")
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            work = Path(temp)
            archive = (archives or work) / f"{pair}.zip"
            if not archives:
                print(f"Downloading {url}", flush=True)
                ctx = ssl.create_default_context(cafile=certifi.where())
                with urlopen(url, timeout=120, context=ctx) as response, archive.open("wb") as out:
                    shutil.copyfileobj(response, out, 1024 * 1024)
            if sha256(archive) != expected:
                raise ValueError(f"Unexpected archive contents: {url}")
            print(f"Converting {direction} to CPU int8", flush=True)
            with ZipFile(archive) as model:
                for name in (WEIGHTS, VOCAB, "decoder.yml", *COPY):
                    model.extract(name, path=work)
            converted = work / "converted"
            OpusMTConverter(str(work)).convert(str(converted), quantization="int8")
            for name in COPY:
                shutil.copyfile(work / name, converted / name)
            (converted / "NOTICE.txt").write_text(
                "OPUS-MT by the Language Technology Research Group, University of Helsinki.\n"
                f"{url}\nConverted from Marian to CTranslate2 INT8 for MeetingMind.\n"
                "Original model license in LICENSE (CC BY 4.0).\n"
                "https://creativecommons.org/licenses/by/4.0/\n", encoding="utf-8",
            )
            sums = "".join(f"{sha256(file)}  {file.name}\n" for file in sorted(converted.iterdir()))
            (converted / "SHA256SUMS").write_text(sums, encoding="ascii")
            converted.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--archives", type=Path, help="Optional directory containing zho-eng.zip and eng-zho.zip.")
    args = parser.parse_args()
    prepare(args.directory, args.archives)
