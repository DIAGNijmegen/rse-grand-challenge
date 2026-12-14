#!/usr/bin/env python3
"""
Updates the versions and sha256 checksums of the pre-built tools that are
fetched in the Dockerfile (dart-sass, crane and sagemaker-shim).

All metadata (versions, publish dates and asset checksums) comes from the
GitHub releases API, using the ``gh`` CLI (which needs ``GH_TOKEN``). Only
stable releases that are at least MIN_RELEASE_AGE_DAYS old are considered.
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"
MIN_RELEASE_AGE_DAYS = 7


@dataclass(frozen=True)
class Asset:
    # Name of the release asset
    name: str
    # Regex matching the sha256 in the Dockerfile, the first group is
    # replaced by the new checksum
    sha_pattern: str


@dataclass(frozen=True)
class Tool:
    repo: str
    # Regex matching the version in the Dockerfile, the first group is
    # replaced by the new version
    version_pattern: str
    # Renders the version stored in the Dockerfile from the release tag
    version_from_tag: callable
    # Renders the asset definitions from the Dockerfile version
    assets: callable


TOOLS = MappingProxyType(
    {
        "dart-sass": Tool(
            repo="sass/dart-sass",
            version_pattern=r"(?m)^ARG DART_SASS_VERSION=(\S+)$",
            version_from_tag=lambda tag: tag,
            assets=lambda v: [
                Asset(
                    name=f"dart-sass-{v}-linux-x64.tar.gz",
                    sha_pattern=r"amd64\) SASS_ARCH=x64; SASS_SHA256=([0-9a-f]{64})",
                ),
                Asset(
                    name=f"dart-sass-{v}-linux-arm64.tar.gz",
                    sha_pattern=r"arm64\) SASS_ARCH=arm64; SASS_SHA256=([0-9a-f]{64})",
                ),
            ],
        ),
        "crane": Tool(
            repo="google/go-containerregistry",
            version_pattern=r"(?m)^ARG CRANE_VERSION=(\S+)$",
            version_from_tag=lambda tag: tag,
            assets=lambda v: [
                Asset(
                    name="go-containerregistry_Linux_x86_64.tar.gz",
                    sha_pattern=r"amd64\) CRANE_ARCH=x86_64; CRANE_SHA256=([0-9a-f]{64})",
                ),
                Asset(
                    name="go-containerregistry_Linux_arm64.tar.gz",
                    sha_pattern=r"arm64\) CRANE_ARCH=arm64; CRANE_SHA256=([0-9a-f]{64})",
                ),
            ],
        ),
        "sagemaker-shim": Tool(
            repo="DIAGNijmegen/rse-sagemaker-shim",
            version_pattern=r"(?m)^ARG COMPONENTS_SAGEMAKER_SHIM_VERSION=(\S+)$",
            # Tags are prefixed with a "v", the Dockerfile version is not
            version_from_tag=lambda tag: tag.removeprefix("v"),
            assets=lambda v: [
                Asset(
                    name=f"sagemaker-shim-{v}-Linux-x86_64.tar.gz",
                    sha_pattern=(
                        r'echo "([0-9a-f]{64})  /opt/sagemaker-shim/'
                        r"sagemaker-shim-\$\{COMPONENTS_SAGEMAKER_SHIM_VERSION\}"
                        r"-Linux-x86_64\.tar\.gz"
                    ),
                ),
            ],
        ),
    }
)


def get_releases(repo):
    output = subprocess.run(
        ["gh", "api", f"repos/{repo}/releases?per_page=50"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(output)


def find_release(tool):
    """Newest stable release that is old enough and has all assets"""
    cutoff = datetime.now(timezone.utc) - timedelta(days=MIN_RELEASE_AGE_DAYS)

    releases = sorted(
        (r for r in get_releases(tool.repo) if r["published_at"]),
        key=lambda r: r["published_at"],
        reverse=True,
    )

    for release in releases:
        if release["draft"] or release["prerelease"]:
            continue

        published = datetime.fromisoformat(
            release["published_at"].replace("Z", "+00:00")
        )
        if published > cutoff:
            continue

        version = tool.version_from_tag(release["tag_name"])
        digests = {a["name"]: a.get("digest") for a in release["assets"]}

        if all(
            (digests.get(asset.name) or "").startswith("sha256:")
            for asset in tool.assets(version)
        ):
            return version, digests

    raise RuntimeError(
        f"No suitable release found for {tool.repo} "
        f"(at least {MIN_RELEASE_AGE_DAYS} days old)"
    )


def replace_group(content, pattern, new_value):
    """Replaces group 1 of the one and only match of pattern"""
    matches = list(re.finditer(pattern, content))
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected exactly one match for {pattern!r}, "
            f"found {len(matches)}"
        )
    match = matches[0]
    return content[: match.start(1)] + new_value + content[match.end(1) :]


def main():
    content = DOCKERFILE.read_text()

    for name, tool in TOOLS.items():
        current = re.search(tool.version_pattern, content).group(1)
        version, digests = find_release(tool)

        content = replace_group(content, tool.version_pattern, version)
        for asset in tool.assets(version):
            sha = digests[asset.name].removeprefix("sha256:")
            content = replace_group(content, asset.sha_pattern, sha)

        if current == version:
            print(f"{name}: {current} (up to date)")
        else:
            print(f"{name}: {current} -> {version}")

    DOCKERFILE.write_text(content)


if __name__ == "__main__":
    sys.exit(main())
