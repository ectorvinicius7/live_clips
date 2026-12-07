from app.services.ai import validate_cuts


def test_validate_cuts_accepts_valid_cut():
    payload = {
        "cortes": [
            {
                "titulo": "Esperanca em meio a prova",
                "transcricao": "Uma mensagem completa com contexto.",
                "inicio": 30.0,
                "fim": 90.0,
            }
        ]
    }
    result = validate_cuts(payload, duration=120)
    assert result[0]["fim"] == 90.0


def test_validate_cuts_rejects_invalid_interval():
    payload = {
        "cortes": [
            {
                "titulo": "Corte invalido",
                "transcricao": "Texto",
                "inicio": 100,
                "fim": 90,
            }
        ]
    }
    try:
        validate_cuts(payload)
    except ValueError:
        return
    raise AssertionError("Intervalo invalido deveria ser rejeitado")
