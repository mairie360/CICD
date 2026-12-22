#!/usr/bin/env python3
"""One repository_dispatch per published image, to the versions repository (MAIR-1473).

Standard library and `gh` only. Environment: VERSIONS_REPOSITORY, ENVIRONMENT, IMAGES (one
`<image> <version> <digest>` per line), GH_TOKEN; GITHUB_REPOSITORY, GITHUB_SHA and GITHUB_RUN_ID name
the origin in the commit of the versions repository.
"""

import json
import os
import re
import subprocess
import sys

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# X.Y.Z-dev.N (MAIR-1270), X.Y.Z-rc.N, X.Y.Z, or the dev-<sha> tags of the previous major.
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-(?:dev|rc)\.\d+)?|(?:dev|staging)-[0-9a-f]{7,40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def parse(text):
    images = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 3 or not (NAME.fullmatch(fields[0]) and VERSION.fullmatch(fields[1]) and DIGEST.fullmatch(fields[2])):
            raise ValueError(f"expected `<image> <version> <sha256 digest>`, got: {line.strip()!r}")
        images.append(tuple(fields))
    if not images:
        raise ValueError("no image to declare")
    return images


def payload(environment, image, env):
    name, version, digest = image
    return {
        "event_type": "service-version",
        "client_payload": {
            "environment": environment, "service": name, "version": version, "digest": digest,
            "source": {"repository": env.get("GITHUB_REPOSITORY", ""), "sha": env.get("GITHUB_SHA", ""),
                       "run_id": env.get("GITHUB_RUN_ID", "")},
        },
    }


def main(env=os.environ):
    repository = env.get("VERSIONS_REPOSITORY", "")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        print(f"::error title=Declare version::invalid versions repository {repository!r}")
        return 2
    try:
        images = parse(env.get("IMAGES", ""))
    except ValueError as error:
        print(f"::error title=Declare version::{error}")
        return 2
    failed = False
    for image in images:
        body = json.dumps(payload(env.get("ENVIRONMENT") or "dev", image, env))
        result = subprocess.run(["gh", "api", "-X", "POST", f"repos/{repository}/dispatches", "--input", "-"],
                                input=body, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"::error title=Declare version::{image[0]} {image[1]} was published but {repository} refused it: {result.stderr.strip()}")
            failed = True
        else:
            print(f"{image[0]} {image[1]} declared to {repository}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
