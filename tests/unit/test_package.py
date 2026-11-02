from importlib.metadata import version
from pathlib import Path

import mo_harness


def test_public_version_matches_reference() -> None:
    assert mo_harness.__version__ == "0.1.0"


def test_distribution_metadata_matches_public_version() -> None:
    assert version("mo-harness") == mo_harness.__version__


def test_import_comes_from_current_src_tree() -> None:
    project_root = Path(__file__).resolve().parents[2]
    expected = (project_root / "src" / "mo_harness" / "__init__.py").resolve()

    assert Path(mo_harness.__file__).resolve() == expected