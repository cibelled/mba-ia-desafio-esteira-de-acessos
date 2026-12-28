"""A API HTTP, com modelo falso e os serviços da Nimbus no ar.

Cada teste roda num único laço de eventos: o app sobe pelo lifespan e as
chamadas vão por httpx com ASGITransport, o que permite requisições simultâneas.
"""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from apoio import (
    ModeloFalso,
    ModeloQueFalha,
    admin,
    diretorio_no_ar,
    duplicados,
    escritas,
    esperar_registro_estavel,
    estado,
    extracao,
    servicos_no_ar,
    verificar,
)
from google.adk.workflow import RetryConfig

from esteira import agente, config, fluxo
from esteira.api import criar_app
from esteira.motor import NOME_APP, USUARIO, Motor
from esteira.politica import calcular_acessos
from esteira.sistemas import FalhaTransitoria

pytestmark = pytest.mark.skipif(
    not (servicos_no_ar() and diretorio_no_ar()),
    reason=(
        f"serviços da Nimbus fora do ar ({config.SISTEMAS_URL} e {config.DIRETORIO_URL}); "
        "suba com `uv run nimbus-sistemas` e `uv run nimbus-diretorio`"
    ),
)

CAMPOS = {"pedido_id", "situacao", "pendencia", "pedido", "acessos"}

CARLA = "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."
CARLA_EXTRAIDA = extracao(tipo="admissao", pessoa="Carla Mendes", time="time de Risco",
                          cargo="engenheira de software", nivel="plena")
RODRIGO = "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem."
RODRIGO_SEM_TIME = extracao(tipo="admissao", pessoa="Rodrigo Salles", cargo="analista de produto", nivel="pleno")
RODRIGO_DADOS = extracao(tipo="admissao", pessoa="Rodrigo Salles", cargo="analista de produto", nivel="pleno",
                         time="time de Dados")
BEATRIZ = "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04."
BEATRIZ_EXTRAIDA = extracao(tipo="admissao", pessoa="Beatriz Nunes", time="time de Plataforma",
                            cargo="engenheira de software", nivel="sênior")
TIAGO = "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."
TIAGO_EXTRAIDO = extracao(tipo="admissao", pessoa="Tiago Prado", time="time de Plataforma",
                          cargo="engenheiro de software", nivel="sênior")


@pytest.fixture(autouse=True)
def sistemas_limpos():
    admin("POST", "/admin/reset")
    yield
    admin("POST", "/admin/reset")


@pytest.fixture
def sessoes(tmp_path):
    return tmp_path / "sessoes.db"


@asynccontextmanager
async def api(motor: Motor):
    app = criar_app(motor)
    async with app.router.lifespan_context(app):
        transporte = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transporte, base_url="http://esteira", timeout=300) as cliente:
            yield cliente


def conferir_formato(corpo: dict) -> None:
    assert set(corpo) == CAMPOS
    assert corpo["situacao"] in ("aguardando_resposta", "concluido", "falhou")
    assert set(corpo["acessos"]) == {"criados", "revogados"}
    if corpo["situacao"] == "aguardando_resposta":
        assert {"id", "tipo", "mensagem"} <= set(corpo["pendencia"])
    else:
        assert corpo["pendencia"] is None


def test_formato_nas_tres_rotas_e_404(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[RODRIGO_SEM_TIME, RODRIGO_DADOS]), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            criado = await cliente.post("/pedidos", json={"texto": RODRIGO})
            assert criado.status_code == 201
            corpo = criado.json()
            conferir_formato(corpo)
            assert corpo["situacao"] == "aguardando_resposta"
            assert corpo["pendencia"]["tipo"] == "dado_faltante"
            # O que já foi resolvido aparece, com null no que falta.
            assert corpo["pedido"] == {"tipo": "admissao", "pessoa": "Rodrigo Salles", "time": None,
                                       "cargo": "analista-de-produto", "nivel": "pleno"}

            consultado = await cliente.get(f"/pedidos/{corpo['pedido_id']}")
            assert consultado.status_code == 200
            assert consultado.json() == corpo

            respondido = await cliente.post(
                f"/pedidos/{corpo['pedido_id']}/respostas",
                json={"pendencia_id": corpo["pendencia"]["id"], "resposta": {"texto": "É do time de Dados"}},
            )
            assert respondido.status_code == 200
            conferir_formato(respondido.json())
            assert respondido.json()["situacao"] == "concluido"

            trilha = await cliente.get(f"/pedidos/{corpo['pedido_id']}/trilha")
            assert trilha.status_code == 200
            assert all(set(item) == {"horario", "etapa", "detalhe"} for item in trilha.json())
            assert trilha.json()[0]["etapa"] == "pedido_recebido"

            assert (await cliente.get("/pedidos/nao-existe")).status_code == 404
            assert (await cliente.get("/pedidos/nao-existe/trilha")).status_code == 404
            resposta = await cliente.post("/pedidos/nao-existe/respostas",
                                          json={"pendencia_id": "x", "resposta": {"texto": "oi"}})
            assert resposta.status_code == 404

    asyncio.run(cenario())


def test_texto_vazio_nao_cria_pedido(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            assert (await cliente.post("/pedidos", json={"texto": "   "})).status_code == 422
            assert (await cliente.post("/pedidos", json={})).status_code == 422
            sessoes_criadas = await motor.sessoes.list_sessions(app_name=NOME_APP, user_id=USUARIO)
            assert sessoes_criadas.sessions == []

    asyncio.run(cenario())


def test_409_e_422_sem_consumir_a_pendencia(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[RODRIGO_SEM_TIME, RODRIGO_DADOS]), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            corpo = (await cliente.post("/pedidos", json={"texto": RODRIGO})).json()
            rota = f"/pedidos/{corpo['pedido_id']}/respostas"
            pendencia_id = corpo["pendencia"]["id"]

            errada = await cliente.post(rota, json={"pendencia_id": "outra", "resposta": {"texto": "Dados"}})
            assert errada.status_code == 409
            # 409 vem antes de 422: id errado com formato errado continua 409.
            assert (await cliente.post(rota, json={"pendencia_id": "outra", "resposta": 1})).status_code == 409
            for invalida in ({"texto": ""}, {"texto": "   "}, {"aprovado": True}, {"texto": 3}, "Dados", None):
                resposta = await cliente.post(rota, json={"pendencia_id": pendencia_id, "resposta": invalida})
                assert resposta.status_code == 422, invalida

            # A pendência continua aberta, com o mesmo id.
            assert (await cliente.get(f"/pedidos/{corpo['pedido_id']}")).json() == corpo
            certa = await cliente.post(rota, json={"pendencia_id": pendencia_id,
                                                   "resposta": {"texto": "É do time de Dados"}})
            assert certa.status_code == 200
            assert certa.json()["situacao"] == "concluido"
            repetida = await cliente.post(rota, json={"pendencia_id": pendencia_id,
                                                      "resposta": {"texto": "É do time de Dados"}})
            assert repetida.status_code == 409

    asyncio.run(cenario())
    assert verificar("--pessoa", "rodrigo.salles@nimbus.dev", "--time", "dados", "--cargo", "analista-de-produto",
                     "--nivel", "pleno") == 0
    assert duplicados() == []


def test_aprovacao_pendente_e_app_recriado(sessoes):
    comuns = {(a["sistema"], a["recurso"]) for a in calcular_acessos("plataforma", "senior")["comuns"]}

    async def abrir():
        motor = Motor(modelo=ModeloFalso(respostas=[BEATRIZ_EXTRAIDA]), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            corpo = (await cliente.post("/pedidos", json={"texto": BEATRIZ})).json()
            trilha = (await cliente.get(f"/pedidos/{corpo['pedido_id']}/trilha")).json()
            rota = f"/pedidos/{corpo['pedido_id']}/respostas"
            for invalida in ({"aprovado": "true"}, {"aprovado": 1}, {"aprovado": None}, {"texto": "sim"}):
                resposta = await cliente.post(rota, json={"pendencia_id": corpo["pendencia"]["id"],
                                                          "resposta": invalida})
                assert resposta.status_code == 422, invalida
            return corpo, trilha

    aberto, trilha_antes = asyncio.run(abrir())

    conferir_formato(aberto)
    pendencia = aberto["pendencia"]
    assert pendencia["tipo"] == "aprovacao"
    assert pendencia["gestor"]["nome"] == "Sofia Arantes"
    assert {(a["sistema"], a["recurso"]) for a in pendencia["acessos"]} == {
        ("github", "infraestrutura"), ("nuvem", "deploy-producao"),
    }
    assert {(a["sistema"], a["recurso"]) for a in aberto["acessos"]["criados"]} == comuns

    # App novo, Motor novo, mesmos arquivos: como a API reiniciada.
    async def retomar():
        motor = Motor(modelo=ModeloFalso(), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            consultado = (await cliente.get(f"/pedidos/{aberto['pedido_id']}")).json()
            assert consultado == aberto
            aprovado = await cliente.post(f"/pedidos/{aberto['pedido_id']}/respostas",
                                          json={"pendencia_id": pendencia["id"], "resposta": {"aprovado": True}})
            trilha = (await cliente.get(f"/pedidos/{aberto['pedido_id']}/trilha")).json()
            return aprovado, trilha

    aprovado, trilha_depois = asyncio.run(retomar())

    assert aprovado.status_code == 200
    assert aprovado.json()["situacao"] == "concluido"
    assert trilha_depois[: len(trilha_antes)] == trilha_antes
    assert any(item["etapa"] == "decisao_gestor" for item in trilha_depois[len(trilha_antes):])
    assert verificar("--pessoa", "beatriz.nunes@nimbus.dev", "--time", "plataforma", "--cargo",
                     "engenheiro-de-software", "--nivel", "senior") == 0
    assert duplicados() == []


def test_respostas_simultaneas_a_mesma_pendencia(sessoes):
    async def cenario():
        motor = Motor(modelo=ModeloFalso(respostas=[TIAGO_EXTRAIDO]), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            corpo = (await cliente.post("/pedidos", json={"texto": TIAGO})).json()
            rota = f"/pedidos/{corpo['pedido_id']}/respostas"
            envio = {"pendencia_id": corpo["pendencia"]["id"], "resposta": {"aprovado": True}}
            return await asyncio.gather(cliente.post(rota, json=envio), cliente.post(rota, json=envio))

    respostas = asyncio.run(cenario())

    assert sorted(r.status_code for r in respostas) == [200, 409]
    assert verificar("--pessoa", "tiago.prado@nimbus.dev", "--time", "plataforma", "--cargo",
                     "engenheiro-de-software", "--nivel", "senior") == 0
    assert duplicados() == []


def test_tentativas_esgotadas_viram_falhou(sessoes, monkeypatch):
    monkeypatch.setattr(fluxo, "RETRY_SISTEMAS", RetryConfig(
        max_attempts=2, initial_delay=0.05, max_delay=0.1, exceptions=[FalhaTransitoria]))
    admin("POST", "/admin/falhas", json={"chat": {"modo": "indisponivel", "vezes": 50}})

    async def abrir():
        motor = Motor(modelo=ModeloFalso(respostas=[CARLA_EXTRAIDA]), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            criado = await cliente.post("/pedidos", json={"texto": CARLA})
            consultado = (await cliente.get(f"/pedidos/{criado.json()['pedido_id']}")).json()
            trilha = (await cliente.get(f"/pedidos/{criado.json()['pedido_id']}/trilha")).json()
            return criado, consultado, trilha

    criado, consultado, trilha = asyncio.run(abrir())
    # Quando o chat esgota as tentativas, o ADK cancela os ramos irmãos, mas uma
    # escrita já enviada termina no servidor; espera para não vazar para o próximo teste.
    esperar_registro_estavel()

    assert criado.status_code == 201
    conferir_formato(criado.json())
    assert criado.json()["situacao"] == "falhou"
    assert consultado == criado.json()
    [erro] = [item for item in trilha if item["etapa"] == "erro_execucao"]
    assert erro["detalhe"]["erro"] == "FalhaTransitoria"
    # O que deu certo nos outros sistemas aparece em criados.
    assert {"sistema": "email", "recurso": "conta"} in criado.json()["acessos"]["criados"]

    async def depois_de_reiniciar():
        motor = Motor(modelo=ModeloFalso(), caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            return (await cliente.get(f"/pedidos/{criado.json()['pedido_id']}")).json()

    assert asyncio.run(depois_de_reiniciar())["situacao"] == "falhou"
    assert duplicados() == []


def test_modelo_que_sempre_falha_vira_falhou_sem_criar_nada(sessoes, monkeypatch):
    monkeypatch.setattr(agente, "RETRY_MODELO", RetryConfig(max_attempts=2, initial_delay=0.05, max_delay=0.1))
    modelo = ModeloQueFalha()

    async def cenario():
        motor = Motor(modelo=modelo, caminho_sessoes=sessoes)
        async with api(motor) as cliente:
            criado = await cliente.post("/pedidos", json={"texto": CARLA})
            trilha = (await cliente.get(f"/pedidos/{criado.json()['pedido_id']}/trilha")).json()
            return criado, trilha

    criado, trilha = asyncio.run(cenario())

    assert criado.status_code == 201
    conferir_formato(criado.json())
    assert criado.json()["situacao"] == "falhou"
    assert criado.json()["pedido"] is None
    assert criado.json()["acessos"] == {"criados": [], "revogados": []}
    assert modelo.chamadas == 2
    assert [item["etapa"] for item in trilha].count("erro_modelo") == 2
    assert any(item["etapa"] == "erro_execucao" for item in trilha)
    assert escritas() == []
    assert estado("carla.mendes@nimbus.dev")["email"] is False
