"""Integração com os sistemas da Nimbus no ar (uv run nimbus-sistemas).

A repetição diante de FalhaTransitoria fica num laço do próprio teste, no papel
que a política de retentativa do workflow terá na Etapa 2.
"""

import asyncio
import json
import subprocess
import sys
import uuid

import httpx
import pytest

from esteira import config, trilha
from esteira.politica import calcular_acessos
from esteira.sistemas import CONCEDER, REVOGAR, FalhaTransitoria


def _servicos_no_ar() -> bool:
    try:
        return httpx.get(f"{config.SISTEMAS_URL}/admin/falhas", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(
    not _servicos_no_ar(),
    reason=f"sistemas da Nimbus fora do ar em {config.SISTEMAS_URL}; suba com `uv run nimbus-sistemas`",
)

MARCOS = "marcos.vieira@nimbus.dev"
PRISCILA = "priscila.alencar@nimbus.dev"


def admin(metodo: str, rota: str, **kwargs):
    resposta = httpx.request(metodo, f"{config.SISTEMAS_URL}{rota}", timeout=30, **kwargs)
    resposta.raise_for_status()
    return resposta.json()


@pytest.fixture(autouse=True)
def sistemas_limpos():
    admin("POST", "/admin/reset")
    yield
    admin("POST", "/admin/reset")


def registro() -> list[dict]:
    return admin("GET", "/admin/registro")


def escritas() -> list[dict]:
    return [c for c in registro() if not c["operacao"].startswith("listar")]


def duplicados() -> list[dict]:
    return [c for c in registro() if c["efeito"] == "duplicado"]


def verificar(*argumentos: str) -> int:
    comando = [sys.executable, "-m", "nimbus.verificar", *argumentos, "--url", config.SISTEMAS_URL]
    return subprocess.run(comando, capture_output=True, text=True).returncode


async def insistir(funcao, *argumentos, tentativas: int = 20):
    for _ in range(tentativas):
        try:
            return await funcao(*argumentos)
        except FalhaTransitoria:
            continue
    raise AssertionError(f"{funcao.__name__} não concluiu em {tentativas} tentativas")


def por_sistema(acessos: list[dict]) -> dict[str, list[str]]:
    grupos: dict[str, list[str]] = {}
    for acesso in acessos:
        grupos.setdefault(acesso["sistema"], []).append(acesso["recurso"])
    return grupos


def todos_os_acessos(time: str, nivel: str) -> list[dict]:
    acessos = calcular_acessos(time, nivel)
    return acessos["comuns"] + acessos["sensiveis"]


def conceder_tudo(pedido_id: str, email: str, acessos: list[dict]) -> list[dict]:
    async def principal():
        grupos = por_sistema(acessos)
        return await asyncio.gather(*(insistir(CONCEDER[s], pedido_id, email, r) for s, r in grupos.items()))

    return [r for lista in asyncio.run(principal()) for r in lista]


def revogar_tudo(pedido_id: str, email: str) -> list[dict]:
    async def principal():
        return await asyncio.gather(
            insistir(REVOGAR["email"], pedido_id, email, ["conta"]),
            insistir(REVOGAR["github"], pedido_id, email),
            insistir(REVOGAR["chat"], pedido_id, email),
            insistir(REVOGAR["nuvem"], pedido_id, email),
        )

    return [r for lista in asyncio.run(principal()) for r in lista]


def novo_pedido() -> str:
    return str(uuid.uuid4())


def test_a_admissao_completa_passa_no_verificador():
    email = "carla.mendes@nimbus.dev"
    acessos = todos_os_acessos("risco", "pleno")

    resultados = conceder_tudo(novo_pedido(), email, acessos)

    assert {r["resultado"] for r in resultados} == {"criado"}
    assert len(resultados) == len(acessos)
    assert verificar("--pessoa", email, "--time", "risco", "--cargo", "engenheiro-de-software", "--nivel", "pleno") == 0
    assert duplicados() == []


def test_b_chat_indisponivel_e_nuvem_grava_e_falha():
    email = "renata.duarte@nimbus.dev"
    pedido_id = novo_pedido()
    admin("POST", "/admin/falhas", json={"chat": {"modo": "indisponivel", "vezes": 3},
                                         "nuvem": {"modo": "grava_e_falha", "vezes": 1}})

    resultados = conceder_tudo(pedido_id, email, todos_os_acessos("pagamentos", "junior"))

    print(f"\nTrilha do pedido {pedido_id}:")
    for item in trilha.listar(pedido_id):
        print(item["horario"], item["etapa"], json.dumps(item["detalhe"], ensure_ascii=False))

    assert {r["resultado"] for r in resultados} == {"criado"}
    assert verificar("--pessoa", email, "--time", "pagamentos", "--cargo", "analista-de-produto",
                     "--nivel", "junior") == 0
    estado = admin("GET", "/admin/estado", params={"email": email})
    assert all(c["registros"] == 1 for c in estado["canais"])
    assert all(p["atribuicoes"] == 1 for p in estado["papeis_nuvem"])
    assert [c["status"] for c in registro() if c["sistema"] == "chat"].count(503) == 3
    assert any(c["status"] == 504 and c["sistema"] == "nuvem" for c in registro())
    assert duplicados() == []


@pytest.mark.parametrize("sistema", ["email", "github", "chat", "nuvem"])
def test_c_grava_e_falha_na_concessao_e_na_revogacao(sistema):
    email = "beatriz.nunes@nimbus.dev"
    acessos = todos_os_acessos("plataforma", "senior")
    recursos = por_sistema(acessos)[sistema]

    admin("POST", "/admin/falhas", json={sistema: {"modo": "grava_e_falha", "vezes": 1}})
    concedidos = conceder_tudo(novo_pedido(), email, acessos)

    assert [r["resultado"] for r in concedidos if r["sistema"] == sistema] == ["criado"] * len(recursos)
    assert verificar("--pessoa", email, "--time", "plataforma", "--cargo", "engenheiro-de-software",
                     "--nivel", "senior") == 0

    admin("POST", "/admin/falhas", json={sistema: {"modo": "grava_e_falha", "vezes": 1}})
    revogados = revogar_tudo(novo_pedido(), email)

    assert sorted(r["recurso"] for r in revogados if r["sistema"] == sistema and r["resultado"] == "revogado") == \
        sorted(recursos)
    assert verificar("--pessoa", email, "--desligado") == 0
    assert [c["status"] for c in registro() if c["sistema"] == sistema].count(504) == 2
    assert duplicados() == []


def test_d_repetir_a_concessao_nao_escreve_de_novo():
    email = "rodrigo.salles@nimbus.dev"
    acessos = todos_os_acessos("dados", "pleno")
    pedido_id = novo_pedido()
    conceder_tudo(pedido_id, email, acessos)
    escritas_antes = len(escritas())

    mesmo_pedido = conceder_tudo(pedido_id, email, acessos)
    outro_pedido = conceder_tudo(novo_pedido(), email, acessos)

    assert len(escritas()) == escritas_antes
    assert {r["resultado"] for r in mesmo_pedido} == {"criado"}
    assert {r["resultado"] for r in outro_pedido} == {"ja_existia"}
    assert duplicados() == []


def test_e_desligamento_nao_toca_em_mais_ninguem():
    priscila_antes = admin("GET", "/admin/estado", params={"email": PRISCILA})

    resultados = revogar_tudo(novo_pedido(), MARCOS)

    assert verificar("--pessoa", MARCOS, "--desligado") == 0
    assert admin("GET", "/admin/estado", params={"email": PRISCILA}) == priscila_antes
    revogados = {(r["sistema"], r["recurso"]) for r in resultados if r["resultado"] == "revogado"}
    assert revogados == {
        ("email", "conta"),
        ("github", "pagamentos"),
        ("chat", "geral"),
        ("chat", "avisos"),
        ("chat", "pagamentos"),
        ("nuvem", "leitura-basica"),
        ("nuvem", "pagamentos-leitura"),
        ("nuvem", "deploy-homolog"),
        ("nuvem", "deploy-producao"),
    }
    assert all(c["operacao"] != "remover_atribuicao" or c["status"] == 204 for c in registro())
