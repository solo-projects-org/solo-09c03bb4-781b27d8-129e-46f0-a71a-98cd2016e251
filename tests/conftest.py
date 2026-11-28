import io

import pytest

from app import create_app


@pytest.fixture()
def app(tmp_path):
    db_path = str(tmp_path / "test_survey.db")
    application = create_app(db_path)
    application.config.update(TESTING=True)
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def csv_bytes(text: str) -> io.BytesIO:
    return io.BytesIO(text.encode("utf-8"))


def upload(client, path: str, text: str, field: str = "file"):
    return client.post(
        path,
        data={field: (csv_bytes(text), "upload.csv")},
        content_type="multipart/form-data",
    )


BASE_CSV = """\
户号,区,年收入
H1,甲区,0
H2,甲区,100
H3,乙区,100
"""


@pytest.fixture()
def loaded_client(client):
    resp = upload(client, "/households/import", BASE_CSV)
    assert resp.status_code == 200
    return client
