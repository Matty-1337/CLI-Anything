"""
Tests for _safe_extract: restoring an archive never writes outside the restore folder.
"""

import io
import tarfile

import pytest

from cli_anything.unimol_tools.core.cleanup import _safe_extract


def _archive(path, members):
    with tarfile.open(path, "w:gz") as tar:
        for name, kind, target in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                data = b"weights"
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                info.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                info.linkname = target
                tar.addfile(info)


def test_extracts_a_normal_archive(tmp_path):
    archive = tmp_path / "run.tar.gz"
    _archive(archive, [("run_1/model.pth", "file", None)])
    dest = tmp_path / "experiments"
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        _safe_extract(tar, str(dest))
    assert (dest / "run_1" / "model.pth").read_bytes() == b"weights"


def test_refuses_a_member_outside_the_folder(tmp_path):
    archive = tmp_path / "evil.tar.gz"
    _archive(archive, [("../escaped.txt", "file", None)])
    dest = tmp_path / "experiments"
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar, pytest.raises(ValueError, match="escapes"):
        _safe_extract(tar, str(dest))
    assert not (tmp_path / "escaped.txt").exists()


def test_refuses_a_link_pointing_outside_the_folder(tmp_path):
    archive = tmp_path / "link.tar.gz"
    _archive(archive, [("run_1/link", "symlink", "../../outside")])
    dest = tmp_path / "experiments"
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar, pytest.raises(ValueError, match="link points outside"):
        _safe_extract(tar, str(dest))


def test_refuses_a_hardlink_pointing_outside_the_folder(tmp_path):
    archive = tmp_path / "hard.tar.gz"
    # Hardlink names are relative to the archive root: this one resolves above it.
    _archive(archive, [("run_1/h", "hardlink", "run_1/../../outside")])
    dest = tmp_path / "experiments"
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar, pytest.raises(ValueError, match="link points outside"):
        _safe_extract(tar, str(dest))
