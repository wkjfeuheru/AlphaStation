"""Host filesystem queries used by workspace root policy."""

class HostFS:
    def resolve(self, path):
        from pathlib import Path
        return str(Path(path).resolve())

    def is_dir(self, path):
        from pathlib import Path
        return Path(path).is_dir()

    def is_writable(self, path):
        import os
        return os.access(path, os.W_OK | os.X_OK)

    def mount_points(self):
        mounts = []
        try:
            text = open("/proc/self/mountinfo", encoding="utf-8").read()
        except OSError:
            return ()
        for line in text.splitlines():
            if " - " not in line:
                continue
            fields = line.split()
            if len(fields) >= 5:
                mounts.append(fields[4].replace("\\040", " "))
        return tuple(mounts)

