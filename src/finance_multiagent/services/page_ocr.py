"""Bounded local OCR for a single PDF page. No document data leaves the worker."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic


def extract(raw, page, deadline):
    def run(command):
        remaining = min(12, deadline - monotonic())
        if remaining <= 0:
            raise TimeoutError()
        return subprocess.run(command, timeout=remaining, check=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

    if deadline <= monotonic():
        return None
    try:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source, image = folder/"input.pdf", folder/"page"
            source.write_bytes(raw)
            run(["pdftoppm","-f",str(page),"-l",str(page),"-singlefile","-scale-to","1800",
                 "-gray","-png",str(source),str(image)])
            result = run(["tesseract",str(image.with_suffix(".png")),"stdout","-l","chi_sim+eng"])
            return result.decode("utf-8",errors="replace").strip()[:4000] or None
    except (OSError, TimeoutError, subprocess.SubprocessError):
        return None
