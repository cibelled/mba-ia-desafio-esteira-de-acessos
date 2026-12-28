"""Apoio aos testes de integração: rotas administrativas, registro e verificador."""

import subprocess
import sys

import httpx

from esteira import config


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


def escritas_sobrepostas_entre_sistemas() -> bool:
    """Há duas escritas de sistemas diferentes cujos intervalos se sobrepõem."""
    lista = escritas()
    return any(
        a["sistema"] != b["sistema"] and a["inicio"] < b["fim"] and b["inicio"] < a["fim"]
        for i, a in enumerate(lista)
        for b in lista[i + 1:]
    )
