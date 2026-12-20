"""Execute the local reference, isolated from networks, host mounts and credentials."""

import subprocess  # nosec B404

from baton.projection import decode
from baton.schema import Json, canonical


def exercise(labels: list[str]) -> Json:
    # Docker mounts a new in-memory directory for each container.
    scratch = "/tmp:rw,mode=1777,size=384m"  # nosec B108
    command = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        scratch,
        "--memory=2g",
        "--cpus=2",
        "--pids-limit=256",
        "state-baton-lab:1",
    ]
    result = subprocess.run(
        command,
        input=canonical(labels),
        stdout=subprocess.PIPE,  # nosec B603
        check=True,
        timeout=1000,
    )
    return decode(result.stdout)
