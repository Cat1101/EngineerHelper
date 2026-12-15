"""Copy a presentation, replacing its single embedded MP4 without editing slides."""

import argparse
import hashlib
from pathlib import Path
from zipfile import ZipFile


def replace_demo(original: Path, video: Path, output: Path) -> None:
    payload = video.read_bytes()
    if payload[4:8] != b"ftyp":
        raise ValueError("Expected an MP4 file")
    with ZipFile(original) as source:
        movies = [
            name for name in source.namelist()
            if name.startswith("ppt/media/") and name.lower().endswith(".mp4")
        ]
        if len(movies) != 1:
            raise ValueError("Expected exactly one embedded MP4")
        movie = movies[0]
        with ZipFile(output, "x") as target:
            for entry in source.infolist():
                data = payload if entry.filename == movie else source.read(entry)
                target.writestr(entry, data)
    with ZipFile(output) as result:
        if result.testzip() or result.read(movie) != payload:
            raise ValueError("Embedded video verification failed")
    print(movie, hashlib.sha256(payload).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    replace_demo(**vars(parser.parse_args()))
