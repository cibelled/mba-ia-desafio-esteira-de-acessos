import asyncio

import pytest
from apoio import diretorio_no_ar

from esteira import config, diretorio, trilha
from esteira.sistemas import FalhaTransitoria


def test_falha_de_conexao_vira_falha_transitoria_e_vai_para_a_trilha(monkeypatch):
    monkeypatch.setattr(config, "DIRETORIO_URL", "http://127.0.0.1:9/mcp")

    with pytest.raises(FalhaTransitoria):
        asyncio.run(diretorio.listar_cargos("p"))

    [registro] = trilha.listar("p")
    assert registro["etapa"] == "consulta_diretorio"
    assert registro["detalhe"]["ferramenta"] == "listar_cargos"
    assert registro["detalhe"]["resultado"]["erro"] == "erro_conexao"


@pytest.mark.skipif(not diretorio_no_ar(), reason="diretório fora do ar; suba com `uv run nimbus-diretorio`")
def test_consultas_vao_para_a_trilha():
    async def consultar():
        return (
            await diretorio.consultar_time("p", "Plataforma"),
            await diretorio.consultar_time("p", "Jurídico"),
            await diretorio.consultar_colaborador("p", "Marcos Vieira"),
        )

    plataforma, juridico, marcos = asyncio.run(consultar())

    assert plataforma["gestor"]["nome"] == "Sofia Arantes"
    assert juridico is None
    assert marcos["email"] == "marcos.vieira@nimbus.dev"
    detalhes = [r["detalhe"] for r in trilha.listar("p")]
    assert [d["argumentos"] for d in detalhes] == [
        {"nome_ou_id": "Plataforma"}, {"nome_ou_id": "Jurídico"}, {"nome_ou_email": "Marcos Vieira"},
    ]
    assert detalhes[1]["resultado"] == {"encontrado": False}
