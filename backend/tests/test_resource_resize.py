import time
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.services.resource_service import build_resized_image, compute_resized_size


client = TestClient(app)


@pytest.mark.parametrize(
    ("src_w", "src_h", "kwargs", "expected"),
    [
        (1600, 1200, {"mode": "scale", "scale_percent": 50}, (800, 600)),
        (800, 600, {"mode": "scale", "scale_percent": 150}, (1200, 900)),
        (1600, 1200, {"mode": "width", "width": 800}, (800, 600)),
        (1200, 1600, {"mode": "height", "height": 800}, (600, 800)),
        (1600, 800, {"mode": "max_edge", "max_edge": 1000}, (1000, 500)),
        (800, 1600, {"mode": "max_edge", "max_edge": 1000}, (500, 1000)),
        (1600, 1200, {"mode": "exact", "width": 1024, "height": 576}, (1024, 576)),
    ],
)
def test_compute_resized_size(
    src_w: int, src_h: int, kwargs: dict, expected: tuple[int, int]
) -> None:
    assert compute_resized_size(src_w, src_h, **kwargs) == expected


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"mode": "unknown"}, "不支持的缩放模式"),
        ({"mode": "scale", "scale_percent": 0}, "缩放比例"),
        ({"mode": "scale", "scale_percent": 900}, "缩放比例"),
        ({"mode": "width", "width": 9000}, "目标宽度"),
        ({"mode": "max_edge", "max_edge": None}, "最长边尺寸"),
    ],
)
def test_compute_resized_size_validation(kwargs: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        compute_resized_size(1000, 800, **kwargs)


def test_build_resized_image_preserves_png_alpha() -> None:
    source = BytesIO()
    Image.new("RGBA", (800, 400), (20, 140, 220, 160)).save(source, format="PNG")
    source.seek(0)

    data, width, height, extension, mime = build_resized_image(
        source, mode="scale", scale_percent=50
    )

    assert (width, height) == (400, 200)
    assert extension == ".png"
    assert mime == "image/png"
    with Image.open(BytesIO(data)) as resized:
        assert resized.size == (400, 200)
        assert resized.mode == "RGBA"


def test_batch_resize_api_creates_multiple_resized_resources() -> None:
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    uploaded_ids: list[int] = []
    for idx, dims in enumerate([(800, 600), (600, 1200)]):
        buf = BytesIO()
        Image.new("RGB", dims, (idx * 60 + 20, 80, 120)).save(buf, format="JPEG")
        resp = client.post(
            "/api/v1/resources",
            params={"media_type": "image", "direction": "input"},
            files={"file": (f"resize-src-{idx}.jpg", buf.getvalue(), "image/jpeg")},
            headers=headers,
        )
        assert resp.status_code == 201
        uploaded_ids.append(resp.json()["id"])

    resp = client.post(
        "/api/v1/resources/batch-resize",
        json={"resource_ids": [*uploaded_ids, 99999999], "mode": "max_edge", "max_edge": 400},
        headers=headers,
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["created"]) == 2
    assert len(payload["failed"]) == 1
    assert payload["failed"][0]["resource_id"] == 99999999
    assert (payload["created"][0]["width"], payload["created"][0]["height"]) == (400, 300)
    assert (payload["created"][1]["width"], payload["created"][1]["height"]) == (200, 400)
    for rid in uploaded_ids:
        assert client.get(f"/api/v1/resources/{rid}", headers=headers).status_code == 200

    bad = client.post(
        "/api/v1/resources/batch-resize",
        json={"resource_ids": uploaded_ids, "mode": "scale", "scale_percent": 0},
        headers=headers,
    )
    assert bad.status_code == 400


def test_batch_resize_async_job_completes_in_background() -> None:
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    uploaded_ids: list[int] = []
    for idx, dims in enumerate([(600, 400), (400, 800)]):
        buf = BytesIO()
        Image.new("RGB", dims, (40, idx * 80 + 50, 180)).save(buf, format="PNG")
        resp = client.post(
            "/api/v1/resources",
            params={"media_type": "image", "direction": "input"},
            files={"file": (f"async-src-{idx}.png", buf.getvalue(), "image/png")},
            headers=headers,
        )
        assert resp.status_code == 201
        uploaded_ids.append(resp.json()["id"])

    submit = client.post(
        "/api/v1/resources/batch-resize-async",
        json={"resource_ids": [*uploaded_ids, 99999999], "mode": "scale", "scale_percent": 50},
        headers=headers,
    )
    assert submit.status_code == 202
    job_id = submit.json()["job_id"]
    assert submit.json()["total"] == 3

    final = submit.json()
    for _ in range(40):
        poll = client.get(f"/api/v1/resources/batch-resize-jobs/{job_id}", headers=headers)
        assert poll.status_code == 200
        final = poll.json()
        if final["status"] in ("completed", "failed"):
            break
        time.sleep(0.1)

    assert final["status"] == "completed"
    assert final["progress"] == 100
    assert final["processed"] == 3
    assert len(final["created"]) == 2
    assert len(final["failed"]) == 1
    sizes = sorted((item["width"], item["height"]) for item in final["created"])
    assert sizes == [(200, 400), (300, 200)]
