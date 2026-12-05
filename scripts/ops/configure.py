"""Create a local .env once. Existing credentials are never overwritten."""
from pathlib import Path
import secrets

root = Path(__file__).resolve().parents[2]
template = (root / ".env.example").read_text(encoding="utf-8")
for key in ("FMA_DB_PASSWORD", "FMA_STORAGE_PASSWORD"):
    template = template.replace(key + "=\n", key + "=" + secrets.token_hex(32) + "\n")
try:
    with (root / ".env").open("x", encoding="utf-8") as output:
        output.write(template)
    (root / ".env").chmod(0o600)
    print("Created .env")
except FileExistsError:
    print("Using existing .env")
