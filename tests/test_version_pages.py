import shutil
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from resources.version_pages import version_pages

ROOT = Path(__file__).parents[1]


def stage_site(site):
    site.mkdir()
    for name in ("index.html", "description.html", "pyscript.toml", "resources/build_info.py",
                 "resources/page_vna.html"):
        destination = site / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination)
    config = tomllib.loads((site / "pyscript.toml").read_text())
    wheel = site / next(package for package in config["packages"] if package.startswith("./"))
    wheel.parent.mkdir(parents=True)
    wheel.write_bytes(b"test wheel contents")
    return wheel


def test_versions_html_config_modules_and_wheel_together(tmp_path):
    site = tmp_path / "site"
    wheel = stage_site(site)
    original_config = tomllib.loads((site / "pyscript.toml").read_text())
    revision = "a" * 40

    version_pages(site, revision, "v1.0-1-gaaaaaaa")

    config = tomllib.loads((site / "pyscript.toml").read_text())
    assert config["packages"][:2] == ["numpy", "matplotlib"]
    package = config["packages"][2]
    assert package == f"./dist/{revision}/{wheel.name}"
    assert (site / package).read_bytes() == wheel.read_bytes()
    for (old_source, old_target), (source, target) in zip(
        original_config["files"].items(), config["files"].items(), strict=True
    ):
        assert parse_qs(urlsplit(source).query) == {"v": [revision]}
        assert target == (old_target or urlsplit(old_source).path)
    index = (site / "index.html").read_text()
    assert f'./resources/index.py?v={revision}' in index
    assert f'config="./pyscript.toml?v={revision}"' in index
    assert f'./resources/styles.css?v={revision}' in index
    assert 'https://pyscript.net/releases/2025.8.1/core.js' in index
    assert index.index("delete WebAssembly.Suspending") < index.index("core.js")
    assert index.index("delete WebAssembly.promising") < index.index("core.js")
    description = (site / "description.html").read_text()
    assert f'?v={revision}#' in (site / "resources/page_vna.html").read_text()
    assert f'./images/nanovna_h4.jpg?v={revision}' in description
    assert 'https://github.com/hugen79/NanoVNA-H/releases/tag/1.2.52' in description
    assert f'BUILD_ID = "{revision}"' in (site / "resources/build_info.py").read_text()
    assert 'GIT_COMMIT = "v1.0-1-gaaaaaaa"' in (site / "resources/build_info.py").read_text()
    assert 'BUILD_ID = "local (development)"' in (ROOT / "resources/build_info.py").read_text()


def test_new_commit_changes_module_and_wheel_urls_even_with_same_package_version(tmp_path):
    sites = [tmp_path / "first", tmp_path / "second"]
    configs = []
    for site, revision in zip(sites, ("a" * 40, "b" * 40), strict=True):
        stage_site(site)
        version_pages(site, revision, revision[:7])
        configs.append(tomllib.loads((site / "pyscript.toml").read_text()))
    assert configs[0]["packages"][2] != configs[1]["packages"][2]
    assert set(configs[0]["files"]).isdisjoint(configs[1]["files"])
    assert list(configs[0]["files"].values()) == list(configs[1]["files"].values())


def test_rejects_invalid_revision_without_modifying_site(tmp_path):
    site = tmp_path / "site"
    stage_site(site)
    original = (site / "pyscript.toml").read_bytes()
    with pytest.raises(ValueError, match="commit ID"):
        version_pages(site, "../../not-a-commit", "invalid")
    assert (site / "pyscript.toml").read_bytes() == original


def test_preserves_other_query_parameters_and_fragment_in_html(tmp_path):
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.urls = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.urls.append(dict(attrs)["href"])

    site = tmp_path / "site"
    stage_site(site)
    (site / "links.html").write_text(
        '<a href="./description.html?mode=help&amp;v=old&amp;topic=fifo#resistance">Help</a>'
        '<a href="#local">Local</a>'
        '<a href="https://example.com/help?v=external">External</a>'
    )
    revision = "c" * 40

    version_pages(site, revision, revision[:7])

    links = Links()
    links.feed((site / "links.html").read_text())
    assert links.urls == [
        f"./description.html?mode=help&topic=fifo&v={revision}#resistance",
        "#local", "https://example.com/help?v=external",
    ]
