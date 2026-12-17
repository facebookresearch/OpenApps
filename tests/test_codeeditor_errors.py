"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""Bad requests to the code editor get an answer the user can see, never a
500, and never touch anything outside the workspace.

The editor's routes take a workspace-relative path straight from the URL.
Before this, a percent-encoded ``..`` read or wrote outside the workspace
(the containment check was a string prefix test, so ``../codeeditor_evil``
passed it), an empty path deleted the whole workspace, a NUL byte or a path
through a file answered 500, and errors echoed the host's absolute paths. A
500 is invisible to the agent -- the editor's ``fetch`` handlers expect JSON
-- and a workspace emptied or written outside of corrupts the
``/codeeditor_all`` state a task is scored on.

Every test runs on its own copy of the workspace, with a sibling folder
whose name shares the workspace's prefix, so an escape is detectable and a
destructive case can't break the shared workspace other modules use.
"""

import os
import shutil
from pathlib import Path

import pytest
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.codeeditor_app import main as codeeditor

SECRET = "outside the workspace"


@pytest.fixture(scope="module")
def seeded_workspace(tmp_path_factory):
    # Put the singleton back afterwards: a later module that finds
    # `current_dir` set assumes the start page is already serving the editor,
    # which configuring the editor's own app here does not do.
    before = codeeditor.current_dir, getattr(codeeditor.app, "config", None)
    logs_dir = tmp_path_factory.mktemp("codeeditor_errors")
    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config", overrides=[f"logs_dir={logs_dir}"])
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    codeeditor.set_environment(config.apps)
    yield Path(codeeditor.current_dir)
    codeeditor.current_dir, codeeditor.app.config = before


@pytest.fixture
def workspace(seeded_workspace, tmp_path, monkeypatch):
    root = tmp_path / "codeeditor"
    shutil.copytree(seeded_workspace, root)
    sibling = tmp_path / "codeeditor_evil"
    sibling.mkdir()
    (sibling / "secret.txt").write_text(SECRET)
    monkeypatch.setattr(codeeditor, "current_dir", f"{root}/")
    return root


@pytest.fixture
def client(workspace):
    # 500s come back as responses, so a test can assert on them.
    return TestClient(codeeditor.app, raise_server_exceptions=False)


def snapshot(root: Path) -> dict:
    """Every file under ``root`` (including the sibling) with its content."""
    return {
        str(path.relative_to(root.parent)): path.read_bytes() if path.is_file() else None
        for path in sorted(root.parent.rglob("*"))
    }


def refused(response, root: Path) -> str:
    """Assert a JSON refusal the editor's handlers can show; return its text."""
    assert response.status_code in (200, 400), response.text
    data = response.json()
    assert data["success"] is False
    assert data["error"].strip()
    # The host's absolute paths are no business of the agent's.
    assert str(root) not in data["error"]
    assert os.path.realpath(root) not in data["error"]
    return data["error"]


class TestOpeningAPath:
    @pytest.mark.parametrize("path", [
        "..%2F..%2F..%2Fetc%2Fhosts",
        "..%2Fcodeeditor_evil%2Fsecret.txt",  # shares the workspace's prefix
        "..%2Fcodeeditor_evil",
        "%2E%2E",  # encoded, or the client would normalise it away
        "a%00b.py",  # NUL: open() raises ValueError
        "script.py/inner.py",  # a path through a file: NotADirectoryError
        "x" * 300 + ".py",  # ENAMETOOLONG
    ])
    def test_is_a_not_found_page(self, client, path):
        response = client.get(f"/codeeditor/{path}")
        assert response.status_code == 404
        assert SECRET not in response.text
        assert codeeditor.L("path_not_found_label") in response.text
        # Still the editor, with its way back.
        assert 'href="/codeeditor"' in response.text

    def test_a_new_file_still_opens_empty(self, client):
        """`Untitled-1` doesn't exist until it is saved, and opens blank."""
        assert client.get("/codeeditor/Untitled-1").status_code == 200

    def test_unicode_names_open(self, client, workspace):
        (workspace / "café.py").write_text("x = 1\n")
        response = client.get("/codeeditor/caf%C3%A9.py")
        assert response.status_code == 200 and "x = 1" in response.text


class TestSaving:
    def save(self, client, path, **kwargs):
        return client.post(f"/codeeditor/save/{path}", **kwargs)

    @pytest.mark.parametrize("kwargs", [
        {},  # no body at all
        {"json": {}},
        {"json": {"content": None}},
        {"json": {"content": 5}},
        # FastHTML parses every POST body before any handler runs
        # (`fasthtml.core._wrap_req`), so these two are a 500 on every POST
        # route of every app, out of the editor's reach. The editor's own
        # page always posts a JSON object; only a hand-made request gets here.
        pytest.param({"content": b"not json", "headers": {"content-type": "application/json"}},
                     marks=pytest.mark.xfail(strict=True, reason="FastHTML parses the body first")),
        pytest.param({"json": ["content"]},
                     marks=pytest.mark.xfail(strict=True, reason="FastHTML parses the body first")),
    ])
    def test_a_malformed_request_is_a_400_with_a_reason(self, client, workspace, kwargs):
        before = snapshot(workspace)
        response = self.save(client, "script.py", **kwargs)
        assert response.status_code == 400
        refused(response, workspace)
        assert snapshot(workspace) == before

    def test_a_form_body_still_saves(self, client, workspace):
        assert self.save(client, "script.py", data={"content": "a = 1\n"}).json()["success"]
        assert (workspace / "script.py").read_text() == "a = 1\n"

    @pytest.mark.parametrize("path", [
        "..%2Fcodeeditor_evil%2Fpwned.txt",
        "..%2Fcodeeditor_evil%2Fsecret.txt",
        "",  # the workspace folder itself
        "developing",  # a folder
        "script.py/inner.py",  # through a file
        "a%00b.py",
        "x" * 300 + ".py",
        "new%23file.py",  # a new name the editor's own links can't reach
        "blank/%20%20/name.py",
    ])
    def test_is_refused_and_writes_nothing(self, client, workspace, path):
        before = snapshot(workspace)
        refused(self.save(client, path, json={"content": "pwned"}), workspace)
        assert snapshot(workspace) == before

    def test_a_file_deleted_meanwhile_is_saved_again(self, client, workspace):
        """What every editor does: Save writes the buffer back."""
        (workspace / "script.py").unlink()
        assert self.save(client, "script.py", json={"content": "back\n"}).json()["success"]
        assert (workspace / "script.py").read_text() == "back\n"

    def test_very_large_content_saves(self, client, workspace):
        content = "x" * 5_000_000
        assert self.save(client, "big.txt", json={"content": content}).json()["success"]
        assert (workspace / "big.txt").stat().st_size == len(content)

    def test_text_that_cannot_be_encoded_is_refused(self, client, workspace):
        response = self.save(client, "lone.txt", content=b'{"content": "\\ud800"}',
                             headers={"content-type": "application/json"})
        refused(response, workspace)


class TestRenaming:
    def rename(self, client, old, new=None):
        params = {} if new is None else {"new_file": new}
        return client.post(f"/codeeditor/rename/{old}", params=params)

    def test_a_missing_new_name_is_a_400_with_a_reason(self, client, workspace):
        response = self.rename(client, "script.py")
        assert response.status_code == 400
        refused(response, workspace)

    @pytest.mark.parametrize("old,new", [
        ("script.py", ""),
        ("script.py", "   "),
        ("script.py", "developing/  "),
        ("script.py", "a\x00b.py"),
        ("script.py", "it's.py"),
        ("script.py", "50%.py"),
        ("script.py", "basic_imports.py"),  # onto an existing file
        ("script.py", "developing"),  # onto an existing folder
        ("nope.py", "other.py"),  # nothing to rename
        ("script.py", "../codeeditor_evil/script.py"),
        ("script.py", "/tmp/script.py"),
        ("..%2Fcodeeditor_evil%2Fsecret.txt", "stolen.txt"),
        ("", "renamed_workspace"),  # the workspace folder itself
        ("developing", "developing/inside"),  # a folder into itself
    ])
    def test_is_refused_and_moves_nothing(self, client, workspace, old, new):
        before = snapshot(workspace)
        refused(self.rename(client, old, new), workspace)
        assert snapshot(workspace) == before

    def test_onto_an_existing_name_says_so(self, client, workspace):
        error = refused(self.rename(client, "script.py", "basic_imports.py"), workspace)
        assert error == codeeditor.L("name_taken_label")

    @pytest.mark.parametrize("new", ["café.py", "sub dir/moved.py", "developing/moved.py"])
    def test_unicode_spaces_and_slashes_are_allowed(self, client, workspace, new):
        assert self.rename(client, "script.py", new).json()["success"]
        assert (workspace / new).is_file()
        assert not (workspace / "script.py").exists()


class TestDeletingAndFolders:
    @pytest.mark.parametrize("path", ["", "%2E", "developing%2F%2E%2E",
                                      "..%2Fcodeeditor_evil%2Fsecret.txt",
                                      "..%2Fcodeeditor_evil", "nope.py", "a%00b"])
    def test_delete_is_refused_and_removes_nothing(self, client, workspace, path):
        before = snapshot(workspace)
        refused(client.post(f"/codeeditor/delete/{path}"), workspace)
        assert snapshot(workspace) == before

    def test_the_workspace_survives_a_delete_of_its_root(self, client, workspace):
        client.post("/codeeditor/delete/")
        assert workspace.is_dir() and (workspace / "script.py").is_file()

    @pytest.mark.parametrize("path", ["", "..%2Fcodeeditor_evil%2Fnew",
                                      "script.py/sub", "%20%20", "a%00b", "developing"])
    def test_create_folder_is_refused_and_makes_nothing(self, client, workspace, path):
        before = snapshot(workspace)
        refused(client.post(f"/codeeditor/create_folder/{path}"), workspace)
        assert snapshot(workspace) == before

    def test_a_folder_can_still_be_created_and_deleted(self, client, workspace):
        assert client.post("/codeeditor/create_folder/new dir").json()["success"]
        assert (workspace / "new dir").is_dir()
        assert client.post("/codeeditor/delete/new dir").json()["success"]
        assert not (workspace / "new dir").exists()


def test_the_state_endpoint_is_unaffected(client, workspace):
    for path in ("..%2Fcodeeditor_evil%2Fx", "", "a%00b"):
        client.post(f"/codeeditor/delete/{path}")
        client.post(f"/codeeditor/save/{path}", json={"content": "x"})
    response = client.get("/codeeditor_all")
    assert response.status_code == 200
    names = {child["name"] for child in response.json()["children"]}
    assert {"script.py", "developing", "basic_imports.py"} <= names
