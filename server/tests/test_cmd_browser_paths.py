"""`maxxing browser set/show PATH`: which project / topic a path names."""
from __future__ import annotations

import pytest

from maxxing import cmd_browser


def test_an_absolute_path_outside_the_workspace_is_refused(mx):
    (mx["ws"] / "projects/tmp/topics/x").mkdir(parents=True)
    (mx["ws"] / "projects/acme").mkdir(parents=True)
    assert cmd_browser._path("tmp/x") == "topic:projects/tmp/topics/x"
    for raw in ("/tmp/x", "/acme"):
        with pytest.raises(SystemExit) as e:
            cmd_browser._path(raw)
        assert "Not in the workspace" in str(e.value)
    assert cmd_browser._path(str(mx["ws"] / "projects/acme")) == "project:projects/acme"


def test_a_topic_whose_folder_is_a_symlink_is_found_by_its_full_path(mx, tmp_path):
    (mx["ws"] / "projects/acme/topics").mkdir(parents=True)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (mx["ws"] / "projects/acme/topics/linked").symlink_to(real)
    assert cmd_browser._path(str(mx["ws"] / "projects/acme/topics/linked")) == cmd_browser._path("acme/linked") \
        == "topic:projects/acme/topics/linked"
    with pytest.raises(SystemExit):
        cmd_browser._path(str(mx["ws"] / "projects/acme/topics/../../../etc"))
