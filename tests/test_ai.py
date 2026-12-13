import json
from unittest.mock import Mock

import pytest
import requests

from app.services.ai import (
    GeminiProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    _build_messages,
    get_ai_provider,
    validate_cuts,
)
from app.services.errors import ConfigurationError, PermanentServiceError, TemporaryServiceError


VALID_CUTS = {
    "cortes": [
        {
            "titulo": "Esperanca em meio a prova",
            "transcricao": "Uma mensagem completa com contexto.",
            "inicio": 30.0,
            "fim": 90.0,
        }
    ]
}


def mock_response(body, status_code=200):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = body
    return response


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


def test_validate_cuts_rejects_cut_exceeding_video_duration():
    payload = {
        "cortes": [
            {
                "titulo": "Corte fora da duracao",
                "transcricao": "Trecho original.",
                "inicio": 30.0,
                "fim": 90.0,
            }
        ]
    }
    with pytest.raises(ValueError, match="Corte excede a duracao do video"):
        validate_cuts(payload, duration=80.0)


def test_validate_cuts_accepts_170_seconds_and_rejects_longer_cuts():
    payload = {
        "cortes": [
            {
                "titulo": "Corte no limite",
                "transcricao": "Trecho original.",
                "inicio": 0.0,
                "fim": 170.0,
            }
        ]
    }

    assert validate_cuts(payload)[0]["fim"] == 170.0
    payload["cortes"][0]["fim"] = 171.0
    with pytest.raises(ValueError, match="entre 15 e 170 segundos"):
        validate_cuts(payload)


def test_validate_cuts_rejects_more_than_three_cuts():
    payload = {"cortes": VALID_CUTS["cortes"] * 4}

    with pytest.raises(ValueError, match="no maximo 3 cortes"):
        validate_cuts(payload)


def test_validate_cuts_rejects_empty_title():
    payload = {
        "cortes": [
            {
                "titulo": " ",
                "transcricao": "Uma mensagem completa com contexto.",
                "inicio": 30.0,
                "fim": 90.0,
            }
        ]
    }
    with pytest.raises(ValueError, match="Titulo e transcricao sao obrigatorios"):
        validate_cuts(payload)


def test_prompt_requires_relevant_titles_and_includes_placeholder_json_example():
    system_prompt = _build_messages([], None)[0]["content"]

    assert "título curto, claro e baseado no conteúdo literal" in system_prompt
    assert "nunca retorne título vazio" in system_prompt
    assert "Não transforme cada segmento nem cada janela em um corte" in system_prompt
    assert "placeholders; nunca os retorne literalmente" in system_prompt
    assert "todas as janelas em conjunto" in system_prompt
    assert "Não sugira cortes repetidos ou" in system_prompt
    assert "Gere exatamente 3 cortes distintos" in system_prompt
    assert "15 e 170 segundos" in system_prompt
    assert (
        '{"cortes":['
        '{"inicio":30.0,"fim":60.0,"titulo":"Título 1",'
        '"transcricao":"Primeiro trecho literal"},'
        '{"inicio":120.0,"fim":150.0,"titulo":"Título 2",'
        '"transcricao":"Segundo trecho literal"},'
        '{"inicio":210.0,"fim":240.0,"titulo":"Título 3",'
        '"transcricao":"Terceiro trecho literal"}]}'
        in system_prompt
    )


def test_build_messages_sends_individual_segments_with_absolute_timestamps():
    shared_segment = {"inicio": 105.0, "fim": 115.0, "texto": "Trecho sobreposto"}
    windows = [
        {
            "inicio": 0.0,
            "fim": 120.0,
            "texto": "Trecho sobreposto",
            "segmentos": [shared_segment],
        },
        {
            "inicio": 100.0,
            "fim": 180.0,
            "texto": "Trecho sobreposto",
            "segmentos": [shared_segment],
        },
    ]

    user_payload = json.loads(_build_messages(windows, 180.0)[1]["content"])

    assert user_payload["duracao_video"] == 180.0
    assert user_payload["janelas"][0]["segmentos"] == [shared_segment]
    assert user_payload["janelas"][1]["segmentos"] == [shared_segment]


def test_get_ai_provider_selects_ollama(app):
    with app.app_context():
        app.config["AI_PROVIDER"] = "ollama"
        assert isinstance(get_ai_provider(), OllamaProvider)


def test_ollama_processes_valid_response_without_api_key(app, monkeypatch):
    response = mock_response({"message": {"content": json.dumps(VALID_CUTS)}})
    post = Mock(return_value=response)
    monkeypatch.setattr("app.services.ai.requests.post", post)

    with app.app_context():
        app.config.update(
            AI_PROVIDER="ollama",
            AI_API_KEY="",
            AI_API_URL="http://localhost:11434/api/chat",
            AI_MODEL="qwen2.5:1.5b",
        )
        result = get_ai_provider().analyze_segments(
            [
                {
                    "inicio": 0,
                    "fim": 120,
                    "texto": "A mensagem transcrita",
                    "segmentos": [
                        {
                            "inicio": 30,
                            "fim": 90,
                            "texto": "A mensagem transcrita",
                        }
                    ],
                }
            ],
            duration=120,
        )

    assert result == VALID_CUTS["cortes"]
    request_payload = post.call_args.kwargs["json"]
    assert request_payload["model"] == "qwen2.5:1.5b"
    assert request_payload["stream"] is False
    assert request_payload["format"] == "json"
    assert "Authorization" not in post.call_args.kwargs["headers"]
    assert post.call_args.kwargs["timeout"] == 300
    assert post.call_count == 1
    sent_window = json.loads(request_payload["messages"][1]["content"])["janelas"][0]
    assert sent_window["segmentos"] == [
        {"inicio": 30, "fim": 90, "texto": "A mensagem transcrita"}
    ]


def test_ollama_connection_failure_is_temporary(app, monkeypatch):
    post = Mock(side_effect=requests.ConnectionError("Ollama is unavailable"))
    monkeypatch.setattr("app.services.ai.requests.post", post)

    with app.app_context():
        app.config.update(AI_PROVIDER="ollama", AI_API_KEY="")
        with pytest.raises(TemporaryServiceError, match="Ollama"):
            get_ai_provider().analyze_segments([])


def test_ollama_invalid_response_is_permanent(app, monkeypatch):
    response = mock_response({"message": {"content": "not JSON"}})
    monkeypatch.setattr("app.services.ai.requests.post", Mock(return_value=response))

    with app.app_context():
        app.config.update(AI_PROVIDER="ollama", AI_API_KEY="")
        with pytest.raises(PermanentServiceError, match="formato invalido"):
            get_ai_provider().analyze_segments([])


def test_openai_compatible_provider_still_requires_api_key(app):
    with app.app_context():
        app.config.update(AI_PROVIDER="openai", AI_API_KEY="")
        assert isinstance(get_ai_provider(), OpenAICompatibleProvider)
        with pytest.raises(ConfigurationError):
            get_ai_provider().analyze_segments([])


def test_openai_compatible_provider_still_processes_valid_response(app, monkeypatch):
    response = mock_response(
        {"choices": [{"message": {"content": json.dumps(VALID_CUTS)}}]}
    )
    post = Mock(return_value=response)
    monkeypatch.setattr("app.services.ai.requests.post", post)

    with app.app_context():
        app.config.update(AI_PROVIDER="openai", AI_API_KEY="test-key")
        result = get_ai_provider().analyze_segments([])

    assert result == VALID_CUTS["cortes"]
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"
    assert post.call_args.kwargs["timeout"] == 120


def test_gemini_requests_json_with_the_required_cuts_schema(app, monkeypatch):
    response = mock_response(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps(VALID_CUTS)}]
                    }
                }
            ]
        }
    )
    post = Mock(return_value=response)
    monkeypatch.setattr("app.services.ai.requests.post", post)

    with app.app_context():
        app.config.update(
            AI_PROVIDER="gemini",
            AI_API_KEY="test-key",
            AI_MODEL="gemini-test",
        )
        provider = get_ai_provider()
        result = provider.analyze_segments([])

    assert isinstance(provider, GeminiProvider)
    assert result == VALID_CUTS["cortes"]
    assert post.call_args.args[0].endswith("/models/gemini-test:generateContent")
    assert post.call_args.kwargs["headers"]["x-goog-api-key"] == "test-key"
    generation_config = post.call_args.kwargs["json"]["generationConfig"]
    assert generation_config["responseMimeType"] == "application/json"
    assert generation_config["responseSchema"]["required"] == ["cortes"]
    assert generation_config["responseSchema"]["properties"]["cortes"]["items"][
        "required"
    ] == ["inicio", "fim", "titulo", "transcricao"]
