from worker.tasks.processing import format_srt_timestamp, make_ai_windows


def test_format_srt_timestamp():
    assert format_srt_timestamp(3661.25) == "01:01:01,250"


def test_make_ai_windows():
    segments = [
        {"inicio": 0, "fim": 60, "texto": "Primeira parte"},
        {"inicio": 60, "fim": 120, "texto": "Segunda parte"},
        {"inicio": 110, "fim": 130, "texto": "Trecho de sobreposicao"},
        {"inicio": 130, "fim": 180, "texto": "Terceira parte"},
    ]
    windows = make_ai_windows(segments, window_seconds=120, overlap_seconds=20)
    assert len(windows) == 2
    assert windows[0]["inicio"] == 0
    assert windows[1]["inicio"] == 100
    assert "Primeira parte" in windows[0]["texto"]
    assert windows[0]["segmentos"] == segments[:3]
    assert windows[1]["segmentos"] == segments[1:]
    for window in windows:
        identities = {
            (segment["inicio"], segment["fim"], segment["texto"])
            for segment in window["segmentos"]
        }
        assert len(window["segmentos"]) == len(identities)


def test_make_ai_windows_keeps_whisper_timestamps_absolute():
    segments = [
        {"inicio": 105.0, "fim": 115.0, "texto": "Sobreposicao"},
        {"inicio": 130.0, "fim": 150.0, "texto": "Fim"},
    ]

    windows = make_ai_windows(segments, window_seconds=120, overlap_seconds=20)

    assert windows[0]["segmentos"][0]["inicio"] == 105.0
    assert windows[1]["segmentos"][0]["inicio"] == 105.0
    assert windows[1]["segmentos"][1]["inicio"] == 130.0
