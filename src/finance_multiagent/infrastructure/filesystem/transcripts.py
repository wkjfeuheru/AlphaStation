"""Atomic, content-addressed history archive; failures propagate to the caller."""
import hashlib
import os
from tempfile import NamedTemporaryFile

class TranscriptArchive:
    def __init__(self, directory):
        self.directory = directory

    def __call__(self, thread_key, raw):
        path = self.directory / hashlib.sha256(thread_key.encode()).hexdigest()
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with NamedTemporaryFile(mode="w", dir=path, delete=False, encoding="utf8") as output:
            output.write(raw)
        os.replace(output.name, path / (digest + ".json"))
        return path / (digest + ".json")
