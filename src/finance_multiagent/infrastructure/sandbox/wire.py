"""Docker runner wire and resource policy (unchanged limits)."""
from dataclasses import dataclass
from ...harness.ports.sandbox import LANGUAGES, StrictModel, Result, BashResult, INPUT_BYTES, OUTPUT_BYTES, FRAME_BYTES, CALL_BYTES

BASH_ARCHIVE_BYTES = 68 * 1024 * 1024
BASH_FRAME_BYTES = 96 * 1024 * 1024

@dataclass(frozen=True)
class WirePolicy:
    result_model: type[StrictModel]
    input_bytes: int
    output_bytes: int
    frame_bytes: int
    supports_calls: bool
    program_name: str
    output_tmpfs: str


_OUTPUT_TMPFS = "rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700"
_WIRE_POLICIES = {
    "javascript": WirePolicy(Result, INPUT_BYTES, OUTPUT_BYTES, FRAME_BYTES, True, "program.mjs", _OUTPUT_TMPFS),
    "python": WirePolicy(Result, INPUT_BYTES, OUTPUT_BYTES, FRAME_BYTES, False, "program.py", _OUTPUT_TMPFS),
    "bash": WirePolicy(BashResult, BASH_ARCHIVE_BYTES + CALL_BYTES, BASH_ARCHIVE_BYTES, BASH_FRAME_BYTES,
                       False, "program.sh", "rw,nosuid,nodev,size=192m,uid=10001,gid=10001,mode=0700"),
}


def wire_policy(language: LANGUAGES):
    return _WIRE_POLICIES[language]


@dataclass(frozen=True)
class Policy:
    nano_cpus: int
    memory: int
    seconds: float


def policy(language: LANGUAGES, remaining=None):
    defaults = {"javascript": Policy(500_000_000, 512 * 1024**2, 120),
                "python": Policy(1_000_000_000, 2 * 1024**3, 300),
                "bash": Policy(1_000_000_000, 2 * 1024**3, 300)}
    selected = defaults[language]
    if remaining is None:
        return selected
    return Policy(selected.nano_cpus, selected.memory, min(selected.seconds, remaining))
