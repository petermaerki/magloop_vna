"""Bind the staged Pages assets to the Git commit being published."""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import tomllib
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from resources.build_info import BUILD_ID, GIT_COMMIT

HTML_URL = re.compile(r"""(\b(?:src|href|config)\s*=\s*)(["'])(.*?)\2""")


def versioned_url(url: str, revision: str) -> str:
    parts = urlsplit(url)
    if parts.scheme or parts.netloc or not parts.path:
        return url
    query = [(key, value) for key, value in parse_qsl(parts.query) if key != "v"]
    query.append(("v", revision))
    return urlunsplit(parts._replace(query=urlencode(query)))


def version_pages(site: Path, revision: str, git_commit: str) -> None:
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("The Pages build requires a full, lowercase Git commit ID")
    if not git_commit.strip():
        raise ValueError("The Pages build requires a Git description")
    config_path = site / "pyscript.toml"
    config_text = config_path.read_text(encoding="utf-8")
    config = tomllib.loads(config_text)
    for package in config["packages"]:
        if not package.startswith("./"):
            continue
        path = Path(package)
        if path.suffix != ".whl":
            raise ValueError(f"Unsupported local PyScript package: {package}")
        versioned_path = path.parent / revision / path.name
        destination = site / versioned_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / path, destination)
        config_text = config_text.replace(
            json.dumps(package), json.dumps(f"./{versioned_path.as_posix()}")
        )
    for source, destination in config["files"].items():
        target = destination or urlsplit(source).path
        original = f"{json.dumps(source)} = {json.dumps(destination)}"
        replacement = f"{json.dumps(versioned_url(source, revision))} = {json.dumps(target)}"
        if original not in config_text:
            raise ValueError(f"Cannot version the PyScript file entry: {source}")
        config_text = config_text.replace(original, replacement)
    config_path.write_text(config_text, encoding="utf-8")

    build_info = site / "resources" / "build_info.py"
    original = f"BUILD_ID = {json.dumps(BUILD_ID)}"
    text = build_info.read_text(encoding="utf-8")
    if text.count(original) != 1:
        raise ValueError("Cannot set the deployment build identity")
    commit_original = f"GIT_COMMIT = {json.dumps(GIT_COMMIT)}"
    if text.count(commit_original) != 1:
        raise ValueError("Cannot set the deployment Git description")
    text = text.replace(original, f"BUILD_ID = {json.dumps(revision)}")
    text = text.replace(commit_original, f"GIT_COMMIT = {json.dumps(git_commit)}")
    build_info.write_text(text, encoding="utf-8")
    for path in site.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        text = HTML_URL.sub(
            lambda match: (
                f"{match[1]}{match[2]}"
                f"{html.escape(versioned_url(html.unescape(match[3]), revision), quote=True)}"
                f"{match[2]}"
            ),
            text,
        )
        path.write_text(text, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path, help="staged Pages directory, not the source tree")
    parser.add_argument("revision", help="full Git commit ID")
    parser.add_argument("git_commit", help="Git description of the source tree")
    args = parser.parse_args()
    if args.site.resolve() == Path(__file__).resolve().parents[1]:
        parser.error("Refusing to version the source tree; pass the staged Pages directory")
    version_pages(args.site, args.revision, args.git_commit)
    print(f"Pages build: {args.revision}")


if __name__ == "__main__":
    main()
