"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Tests that a file that isn't text in the code editor's workspace can't break it.

Regression coverage for a PDF moved into Files' Code folder: the editor read
every file as text, so the bytes raised ``UnicodeDecodeError`` and every editor
page, and ``/codeeditor_all``, answered 500. The failed state probe read as
``[]``, which ``AbstentionTask`` takes as "unknown", hiding the move (and any
other change) from scoring.
"""

import re
from pathlib import Path

import pytest
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.codeeditor_app import main as codeeditor_main
from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task

# A PDF's second line is a comment of high bytes, so it is never valid UTF-8.
PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< >>\nendobj\n%%EOF\n"


@pytest.fixture(scope="module")
def client(tmpdir_factory):
    # The app and its databases are process-wide singletons; reuse whatever
    # another module already wired up (see test_codeeditor_save.py).
    if codeeditor_main.current_dir is None:
        logs_dir = str(tmpdir_factory.mktemp("test_codeeditor_binary"))
        with initialize(version_base=None, config_path="../config/"):
            config = compose(config_name="config", overrides=[f"logs_dir={logs_dir}"])
        Path(config.logs_dir).mkdir(parents=True, exist_ok=True)
        Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
        initialize_routes_and_configure_task(config.apps)
    return TestClient(app)


@pytest.fixture
def pdf(client):
    """card.pdf in the workspace, removed afterwards: the workspace is shared."""
    path = Path(codeeditor_main.current_dir) / "card.pdf"
    path.write_bytes(PDF)
    yield path
    path.unlink(missing_ok=True)


def tree_entry(tree: dict, name: str) -> dict | None:
    for child in tree.get("children", []):
        if child.get("type") == "file" and child.get("name") == name:
            return child
        if child.get("type") == "folder" and (found := tree_entry(child, name)):
            return found
    return None


def test_state_lists_the_file_without_content(client, pdf):
    response = client.get("/codeeditor_all")
    assert response.status_code == 200
    entry = tree_entry(response.json(), "card.pdf")
    assert entry is not None and entry["content"] is None
    assert tree_entry(response.json(), "script.py")["content"]


@pytest.mark.parametrize("url", ["/codeeditor/", "/codeeditor/script.py"])
def test_other_pages_still_render(client, pdf, url):
    assert client.get(url).status_code == 200


def test_opening_it_shows_a_read_only_notice_and_no_save(client, pdf):
    response = client.get("/codeeditor/card.pdf")
    assert response.status_code == 200
    assert codeeditor_main.L("binary_file_label") in response.text
    textarea = re.search(r'<textarea[^>]*id="editor"[^>]*>', response.text).group()
    assert "readonly" in textarea
    assert "const content = editor.getValue();" not in response.text


def test_highlighted_editor_is_read_only_too(client, pdf, monkeypatch):
    # setitem, not setattr: see test_codeeditor_save.py.
    monkeypatch.setitem(codeeditor_main.app.config.code_editor, "highlight", True)
    assert "readOnly: true" in client.get("/codeeditor/card.pdf").text


def test_text_files_stay_editable(client):
    textarea = re.search(r'<textarea[^>]*id="editor"[^>]*>', client.get("/codeeditor/script.py").text).group()
    assert "readonly" not in textarea


def test_saving_over_it_is_refused(client, pdf):
    response = client.post("/codeeditor/save/card.pdf", json={"content": "overwritten"})
    assert response.json()["success"] is False
    assert pdf.read_bytes() == PDF


def test_text_files_still_save(client):
    path = Path(codeeditor_main.current_dir) / "notes_binary_test.txt"
    try:
        response = client.post("/codeeditor/save/notes_binary_test.txt", json={"content": "hello"})
        assert response.json()["success"] is True
        assert path.read_text() == "hello"
    finally:
        path.unlink(missing_ok=True)
