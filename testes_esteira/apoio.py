"""Apoio aos testes de integração: modelo falso, rotas administrativas, registro e verificador."""

import json
import subprocess
import sys
import time
from collections.abc import AsyncGenerator

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from esteira import config


class ModeloFalso(BaseLlm):
    """Devolve as respostas na ordem, uma por chamada, e guarda o que recebeu."""

    model: str = "modelo-falso"
    respostas: list[str] = Field(default_factory=list)
    entradas: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        ultima = llm_request.contents[-1] if llm_request.contents else None
        self.entradas.append("".join(p.text or "" for p in (ultima.parts if ultima else []) or []))
        if not self.respostas:
            raise AssertionError("o modelo falso foi chamado mais vezes do que o roteiro prevê")
        texto = self.respostas.pop(0)
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))


class ModeloQueFalha(BaseLlm):
    """Falha em toda chamada, como um modelo sem cota."""

    model: str = "modelo-que-falha"
    chamadas: int = 0

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.chamadas += 1
        raise RuntimeError("cota do modelo esgotada (simulada)")
        yield  # pragma: no cover


def extracao(**campos) -> str:
    return json.dumps({c: campos.get(c) for c in ("tipo", "pessoa", "time", "cargo", "nivel")}, ensure_ascii=False)


def servicos_no_ar() -> bool:
    try:
        return httpx.get(f"{config.SISTEMAS_URL}/admin/falhas", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def diretorio_no_ar() -> bool:
    try:
        httpx.get(config.DIRETORIO_URL, timeout=2)
        return True
    except httpx.HTTPError:
        return False


def admin(metodo: str, rota: str, **kwargs):
    resposta = httpx.request(metodo, f"{config.SISTEMAS_URL}{rota}", timeout=30, **kwargs)
    resposta.raise_for_status()
    return resposta.json()


def registro() -> list[dict]:
    return admin("GET", "/admin/registro")


def escritas() -> list[dict]:
    return [c for c in registro() if not c["operacao"].startswith("listar")]


def duplicados() -> list[dict]:
    return [c for c in registro() if c["efeito"] == "duplicado"]


def estado(email: str) -> dict:
    return admin("GET", "/admin/estado", params={"email": email})


def verificar(*argumentos: str) -> int:
    comando = [sys.executable, "-m", "nimbus.verificar", *argumentos, "--url", config.SISTEMAS_URL]
    return subprocess.run(comando, capture_output=True, text=True).returncode


def esperar_registro_estavel(segundos: float = 2.0) -> None:
    """Espera escritas que já estavam a caminho do servidor terminarem (cada uma leva ~800 ms)."""
    anterior = None
    while (atual := len(registro())) != anterior:
        anterior = atual
        time.sleep(segundos)


def escritas_sobrepostas_entre_sistemas() -> bool:
    """Há duas escritas de sistemas diferentes cujos intervalos se sobrepõem."""
    lista = escritas()
    return any(
        a["sistema"] != b["sistema"] and a["inicio"] < b["fim"] and b["inicio"] < a["fim"]
        for i, a in enumerate(lista)
        for b in lista[i + 1:]
    )
