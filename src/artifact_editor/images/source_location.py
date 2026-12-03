"""Translate validated source illustrations to their desktop bind-mount paths."""
from functools import lru_cache
import os
from pathlib import Path

import httpx


@lru_cache(maxsize=1)
def container_mounts():
    transport = httpx.HTTPTransport(uds="/var/run/docker.sock")
    with httpx.Client(transport=transport, timeout=3) as client:
        response = client.get(f"http://docker/containers/{os.environ['HOSTNAME']}/json")
        response.raise_for_status()
        return response.json()["Mounts"]


def desktop_path(path):
    # Resolve book symlinks first: archived books may live on external storage.
    path = Path(path).resolve()
    if not Path("/.dockerenv").exists():
        return path
    for mount in sorted(container_mounts(), key=lambda item: len(item["Destination"]), reverse=True):
        destination = Path(mount["Destination"])
        if path.is_relative_to(destination) and mount["Type"] == "bind":
            return Path(mount["Source"]) / path.relative_to(destination)
    raise ValueError("This file has no desktop folder mapping.")
