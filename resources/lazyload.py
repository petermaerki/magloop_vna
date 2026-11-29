import pathlib

from pyscript.web import page


def load(selector: str, filename: str) -> None:
    """Load a html fragment from the pyscript file system into the element 'selector'."""
    try:
        html = pathlib.Path(filename).read_text()
        page[selector].innerHTML = html
        print(f"Loaded {filename} into {selector}")
    except Exception as e:
        print(f"Error: Failed to load {filename}: {e}!")
