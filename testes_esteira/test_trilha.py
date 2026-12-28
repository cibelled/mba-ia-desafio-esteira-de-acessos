import asyncio
from datetime import datetime

from esteira import config, trilha


def test_lista_em_ordem_de_insercao_e_so_do_pedido():
    trilha.registrar("p1", "pedido", {"tipo": "admissao"})
    trilha.registrar("p2", "pedido", {"tipo": "desligamento"})
    trilha.registrar("p1", "chamada_sistema", {"sistema": "email", "status": 201})

    registros = trilha.listar("p1")

    assert [r["etapa"] for r in registros] == ["pedido", "chamada_sistema"]
    assert registros[1]["detalhe"] == {"sistema": "email", "status": 201}
    assert datetime.fromisoformat(registros[0]["horario"]).tzinfo is not None


def test_pedido_sem_registros():
    assert trilha.listar("inexistente") == []


def test_aguenta_tarefas_assincronas_simultaneas():
    async def gravar(i: int) -> None:
        await asyncio.to_thread(trilha.registrar, "p", "chamada_sistema", {"i": i})

    async def principal() -> None:
        await asyncio.gather(*(gravar(i) for i in range(100)))

    asyncio.run(principal())

    registros = trilha.listar("p")
    assert sorted(r["detalhe"]["i"] for r in registros) == list(range(100))


def test_cria_a_pasta_que_nao_existe(tmp_path, monkeypatch):
    caminho = tmp_path / "var" / "aninhada" / "esteira.db"
    monkeypatch.setattr(config, "CAMINHO_TRILHA", caminho)

    trilha.registrar("p", "pedido", {})

    assert caminho.exists()
    assert len(trilha.listar("p")) == 1


def test_sobrevive_a_reinicio(trilha_temporaria):
    trilha.registrar("p", "pedido", {"pessoa": "Carla Mendes"})

    # Simula um processo novo: esquece as conexões já inicializadas.
    trilha._inicializados.clear()

    assert trilha_temporaria.exists()
    assert trilha.listar("p")[0]["detalhe"] == {"pessoa": "Carla Mendes"}
