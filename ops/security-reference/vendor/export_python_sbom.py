#!/usr/bin/env python3
"""Export installed distribution names/versions, without credentials or install URLs."""
import argparse
import datetime
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import uuid
from urllib.parse import quote

def build_sbom(pairs):
    found = {}
    for name, version in pairs:
        if not name or not version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("Missing/invalid installed distribution metadata")
        canonical = re.sub(r"[-_.]+", "-", name).lower()
        if canonical in found and found[canonical] != version:
            raise ValueError("Multiple installed versions for " + canonical)
        found[canonical] = version
    components = []
    for name, version in sorted(found.items()):
        purl = "pkg:pypi/" + quote(name, safe="-") + "@" + quote(version, safe=".-")
        components.append({"type": "library", "bom-ref": purl, "name": name,
                           "version": version, "purl": purl})
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "serialNumber": "urn:uuid:" + str(uuid.uuid4()),
            "metadata": {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                         "properties": [{"name": "python.version", "value": platform.python_version()},
                                        {"name": "host.architecture", "value": platform.machine()}]},
            "components": components}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    try:
        pairs = [(d.metadata.get("Name"), d.version) for d in importlib.metadata.distributions()]
        sbom = build_sbom(pairs)
        a.output.parent.mkdir(parents=True, exist_ok=True)
        with a.output.open("x") as f:
            json.dump(sbom, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("INVENTORY:", len(sbom["components"]))
        print("SBOM:", a.output)
        print("Inventory only: scan and compare scanner package coverage separately.")
    except (OSError, ValueError) as exc:
        p.error(str(exc))

if __name__ == "__main__":
    main()
