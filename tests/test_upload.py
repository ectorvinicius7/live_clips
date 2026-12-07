from io import BytesIO

from app.services.upload_service import _looks_like_mp4


def test_mp4_signature_detection():
    mp4 = BytesIO(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
    assert _looks_like_mp4(mp4)
    assert mp4.tell() == 0


def test_invalid_signature_detection():
    assert not _looks_like_mp4(BytesIO(b"plain text"))
