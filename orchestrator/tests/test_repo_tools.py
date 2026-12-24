from pathlib import Path

import pytest

from mas.tools.repo_tools import PathSecurityError, RepoTools, detect_risk_flags


def test_repo_tools_blocks_path_traversal(tmp_path: Path):
    repo = RepoTools(tmp_path)
    with pytest.raises(PathSecurityError):
        repo.resolve_safe("../outside.py")
    with pytest.raises(PathSecurityError):
        repo.resolve_safe("/etc/passwd")
    with pytest.raises(PathSecurityError):
        repo.resolve_safe(".git/config")


def test_repo_tools_read_write_inside_workspace(tmp_path: Path):
    repo = RepoTools(tmp_path)
    repo.write_file("app/hello.py", "print('hi')\n")
    assert repo.read_file("app/hello.py") == "print('hi')\n"
    assert "app/hello.py" in repo.list_files()


def test_detect_risk_flags():
    flags = detect_risk_flags(["app/main.py", "pyproject.toml", "migrations/001_init.py"])
    assert len(flags) == 2
    assert any("pyproject.toml" in f for f in flags)
    assert any("migrations/001_init.py" in f for f in flags)
