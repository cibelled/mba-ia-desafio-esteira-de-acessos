"""O workflow inteiro, com um modelo falso (sem gastar cota) e os serviços da Nimbus no ar.

Suba antes `uv run nimbus-sistemas` e `uv run nimbus-diretorio`.
"""

import asyncio
import json
from collections.abc import AsyncGenerator

import pytest
from apoio import (
    admin,
    diretorio_no_ar,
    duplicados,
    escritas,
    escritas_sobrepostas_entre_sistemas,
    estado,
    servicos_no_ar,
    verificar,
)
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from esteira import config, trilha
from esteira.motor import Motor, PendenciaInexistente

pytestmark = pytest.mark.skipif(
    not (servicos_no_ar() and diretorio_no_ar()),
    reason=(
        f"serviços da Nimbus fora do ar ({config.SISTEMAS_URL} e {config.DIRETORIO_URL}); "
        "suba com `uv run nimbus-sistemas` e `uv run nimbus-diretorio`"
    ),
)

MARCOS = "marcos.vieira@nimbus.dev"
PRISCILA = "priscila.alencar@nimbus.dev"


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


def extracao(**campos) -> str:
    return json.dumps({c: campos.get(c) for c in ("tipo", "pessoa", "time", "cargo", "nivel")}, ensure_ascii=False)


@pytest.fixture(autouse=True)
def sistemas_limpos():
    admin("POST", "/admin/reset")
    yield
    admin("POST", "/admin/reset")


@pytest.fixture
def sessoes(tmp_path):
    return tmp_path / "sessoes.db"


def etapas(pedido_id: str) -> list[str]:
    return [r["etapa"] for r in trilha.listar(pedido_id)]


CARLA = "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."
CARLA_EXTRAIDA = extracao(tipo="admissao", pessoa="Carla Mendes", time="time de Risco",
                          cargo="engenheira de software", nivel="plena")


def test_admissao_simples(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[CARLA_EXTRAIDA]), caminho_sessoes=sessoes)
        try:
            return await motor.iniciar(CARLA)
        finally:
            await motor.fechar()

    pedido_id, resultado = asyncio.run(cenario())

    assert resultado["situacao"] == "concluido"
    assert resultado["pendencia"] is None
    assert resultado["pedido"] == {"tipo": "admissao", "pessoa": "Carla Mendes", "time": "risco",
                                   "cargo": "engenheiro-de-software", "nivel": "pleno"}
    assert {"sistema": "nuvem", "recurso": "deploy-homolog"} in resultado["acessos"]["criados"]
    assert verificar("--pessoa", "carla.mendes@nimbus.dev", "--time", "risco", "--cargo", "engenheiro-de-software",
                     "--nivel", "pleno") == 0
    assert duplicados() == []
    assert escritas_sobrepostas_entre_sistemas()
    assert {"pedido_recebido", "extracao", "pedido_estruturado", "politica_aplicada", "chamada_sistema",
            "consulta_diretorio", "no_concluido"} <= set(etapas(pedido_id))


def test_time_faltando_juridico_e_depois_dados(sessoes):
    modelo = ModeloFalso(respostas=[
        extracao(tipo="admissao", pessoa="Rodrigo Salles", cargo="analista de produto", nivel="pleno"),
        extracao(tipo="admissao", pessoa="Rodrigo Salles", cargo="analista de produto", nivel="pleno",
                 time="time Jurídico"),
        extracao(tipo="admissao", pessoa="Rodrigo Salles", cargo="analista de produto", nivel="pleno",
                 time="time de Dados"),
    ])
    vazio = {"email": False, "times_github": [], "canais": [], "papeis_nuvem": []}

    async def cenario():
        motor = Motor(modelo=modelo, caminho_sessoes=sessoes)
        try:
            pedido_id, primeiro = await motor.iniciar(
                "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem.")
            assert primeiro["situacao"] == "aguardando_resposta"
            assert primeiro["pendencia"]["tipo"] == "dado_faltante"
            assert estado("rodrigo.salles@nimbus.dev") == vazio

            segundo = await motor.responder(pedido_id, primeiro["pendencia"]["id"], {"texto": "É do time Jurídico"})
            assert segundo["situacao"] == "aguardando_resposta"
            assert segundo["pendencia"]["id"] != primeiro["pendencia"]["id"]
            assert "Jurídico" in segundo["pendencia"]["mensagem"]
            assert estado("rodrigo.salles@nimbus.dev") == vazio
            assert escritas() == []

            terceiro = await motor.responder(pedido_id, segundo["pendencia"]["id"], {"texto": "É do time de Dados"})
            return pedido_id, terceiro
        finally:
            await motor.fechar()

    pedido_id, resultado = asyncio.run(cenario())

    assert resultado["situacao"] == "concluido"
    assert resultado["pedido"]["time"] == "dados"
    assert verificar("--pessoa", "rodrigo.salles@nimbus.dev", "--time", "dados", "--cargo", "analista-de-produto",
                     "--nivel", "pleno") == 0
    assert duplicados() == []
    # A terceira leitura viu o pedido, as duas perguntas e as duas respostas.
    assert "É do time Jurídico" in modelo.entradas[2] and "É do time de Dados" in modelo.entradas[2]
    assert etapas(pedido_id).count("pergunta") == 2
    assert etapas(pedido_id).count("resposta_rh") == 2


BEATRIZ = "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."
BEATRIZ_EXTRAIDA = extracao(tipo="admissao", pessoa="Beatriz Nunes", time="time de Plataforma",
                            cargo="engenheira de software", nivel="sênior")


def test_aprovacao_recusada(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[BEATRIZ_EXTRAIDA]), caminho_sessoes=sessoes)
        try:
            pedido_id, aberto = await motor.iniciar(BEATRIZ)
            pendencia = aberto["pendencia"]
            assert aberto["situacao"] == "aguardando_resposta"
            assert pendencia["tipo"] == "aprovacao"
            assert pendencia["gestor"]["nome"] == "Sofia Arantes"
            assert {"sistema": "github", "recurso": "infraestrutura"} in pendencia["acessos"]
            assert {"sistema": "nuvem", "recurso": "deploy-producao"} in pendencia["acessos"]
            consolidado = estado("beatriz.nunes@nimbus.dev")
            assert consolidado["email"] is True
            assert consolidado["times_github"] == ["plataforma"]
            assert "deploy-producao" not in [p["papel"] for p in consolidado["papeis_nuvem"]]
            assert "deploy-homolog" in [p["papel"] for p in consolidado["papeis_nuvem"]]
            return pedido_id, await motor.responder(pedido_id, pendencia["id"], {"aprovado": False})
        finally:
            await motor.fechar()

    pedido_id, resultado = asyncio.run(cenario())

    assert resultado["situacao"] == "concluido"
    assert resultado["pendencia"] is None
    assert verificar("--pessoa", "beatriz.nunes@nimbus.dev", "--time", "plataforma", "--cargo",
                     "engenheiro-de-software", "--nivel", "senior", "--sem-sensiveis") == 0
    assert duplicados() == []
    [decisao] = [r["detalhe"] for r in trilha.listar(pedido_id) if r["etapa"] == "decisao_gestor"]
    assert decisao["aprovado"] is False
    assert decisao["gestor"]["nome"] == "Sofia Arantes"


def test_aprovacao_retomada_com_runner_novo(sessoes):
    tiago = "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."
    tiago_extraido = extracao(tipo="admissao", pessoa="Tiago Prado", time="time de Plataforma",
                              cargo="engenheiro de software", nivel="sênior")

    async def abrir():
        motor = Motor(modelo=ModeloFalso(respostas=[tiago_extraido]), caminho_sessoes=sessoes)
        try:
            return await motor.iniciar(tiago)
        finally:
            await motor.fechar()

    pedido_id, aberto = asyncio.run(abrir())
    assert aberto["pendencia"]["tipo"] == "aprovacao"

    # Outro laço de eventos, outro Runner, outro serviço de sessões: como uma API reiniciada.
    async def retomar():
        motor = Motor(modelo=ModeloFalso(), caminho_sessoes=sessoes)
        try:
            consultado = await motor.consultar(pedido_id)
            assert consultado["pendencia"]["id"] == aberto["pendencia"]["id"]
            resultado = await motor.responder(pedido_id, aberto["pendencia"]["id"], {"aprovado": True})
            escritas_antes = len(escritas())
            with pytest.raises(PendenciaInexistente):
                await motor.responder(pedido_id, aberto["pendencia"]["id"], {"aprovado": True})
            assert len(escritas()) == escritas_antes
            return resultado
        finally:
            await motor.fechar()

    resultado = asyncio.run(retomar())

    assert resultado["situacao"] == "concluido"
    assert {"sistema": "github", "recurso": "infraestrutura"} in resultado["acessos"]["criados"]
    assert verificar("--pessoa", "tiago.prado@nimbus.dev", "--time", "plataforma", "--cargo",
                     "engenheiro-de-software", "--nivel", "senior") == 0
    assert duplicados() == []

    print(f"\nTrilha do pedido {pedido_id}:")
    for item in trilha.listar(pedido_id):
        print(item["horario"], item["etapa"], json.dumps(item["detalhe"], ensure_ascii=False))


def test_chat_indisponivel_e_nuvem_grava_e_falha(sessoes):
    admin("POST", "/admin/falhas", json={"chat": {"modo": "indisponivel", "vezes": 3},
                                         "nuvem": {"modo": "grava_e_falha", "vezes": 1}})
    renata = extracao(tipo="admissao", pessoa="Renata Duarte", time="time de Pagamentos",
                      cargo="analista de produto", nivel="júnior")

    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[renata]), caminho_sessoes=sessoes)
        try:
            return await motor.iniciar("Admissão da Renata Duarte, analista de produto júnior no time de Pagamentos.")
        finally:
            await motor.fechar()

    _, resultado = asyncio.run(cenario())

    assert resultado["situacao"] == "concluido"
    assert verificar("--pessoa", "renata.duarte@nimbus.dev", "--time", "pagamentos", "--cargo",
                     "analista-de-produto", "--nivel", "junior") == 0
    consolidado = estado("renata.duarte@nimbus.dev")
    assert all(c["registros"] == 1 for c in consolidado["canais"])
    assert all(p["atribuicoes"] == 1 for p in consolidado["papeis_nuvem"])
    assert duplicados() == []


def desligar(sessoes, texto: str, pessoa: str):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[extracao(tipo="desligamento", pessoa=pessoa)]),
                      caminho_sessoes=sessoes)
        try:
            return await motor.iniciar(texto)
        finally:
            await motor.fechar()

    return asyncio.run(cenario())


def test_desligamento_do_marcos_nao_toca_a_priscila(sessoes):
    priscila_antes = estado(PRISCILA)

    _, resultado = desligar(sessoes, "Desligamento do Marcos Vieira, último dia 30/04.", "Marcos Vieira")

    assert resultado["situacao"] == "concluido"
    assert resultado["pedido"] == {"tipo": "desligamento", "pessoa": "Marcos Vieira", "time": None, "cargo": None,
                                   "nivel": None}
    assert {"sistema": "nuvem", "recurso": "deploy-producao"} in resultado["acessos"]["revogados"]
    assert verificar("--pessoa", MARCOS, "--desligado") == 0
    assert estado(PRISCILA) == priscila_antes
    assert duplicados() == []


def test_desligamento_com_email_fora_do_ar(sessoes):
    admin("POST", "/admin/falhas", json={"email": {"modo": "indisponivel", "vezes": 2}})

    _, resultado = desligar(sessoes, "Desligamento da Priscila Alencar.", "Priscila Alencar")

    assert resultado["situacao"] == "concluido"
    assert verificar("--pessoa", PRISCILA, "--desligado") == 0
    assert [c["status"] for c in escritas() if c["sistema"] == "email"].count(503) == 2
    assert duplicados() == []


def test_modelo_vazio_na_primeira_chamada(sessoes):
    modelo = ModeloFalso(respostas=["", CARLA_EXTRAIDA])

    async def cenario():
        motor = Motor(modelo=modelo, caminho_sessoes=sessoes)
        try:
            return await motor.iniciar(CARLA)
        finally:
            await motor.fechar()

    pedido_id, resultado = asyncio.run(cenario())

    assert resultado["situacao"] == "concluido"
    assert len(modelo.entradas) == 2
    assert "erro_modelo" in etapas(pedido_id)
    assert verificar("--pessoa", "carla.mendes@nimbus.dev", "--time", "risco", "--cargo", "engenheiro-de-software",
                     "--nivel", "pleno") == 0
    assert duplicados() == []
