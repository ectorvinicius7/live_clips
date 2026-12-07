from worker.tasks.processing import format_srt_timestamp, make_ai_windows


def test_format_srt_timestamp():
    assert format_srt_timestamp(3661.25) == "01:01:01,250"


def test_make_ai_windows():
    segments = [
        {"inicio": 0, "fim": 60, "texto": "Primeira parte"},
        {"inicio": 60, "fim": 120, "texto": "Segunda parte"},
        {"inicio": 120, "fim": 180, "texto": "Terceira parte"},
    ]
    windows = make_ai_windows(segments, window_seconds=120, overlap_seconds=20)
    assert windows
    assert windows[0]["inicio"] == 0
    assert "Primeira parte" in windows[0]["texto"]
