import pytest

from esteira.politica import ErroPolitica, calcular_acessos, times_e_canais_conhecidos

# Tabela escrita à mão a partir de dados/politica.json, para conferir o cálculo.
TODOS = [("email", "conta"), ("chat", "geral"), ("chat", "avisos"), ("nuvem", "leitura-basica")]
POR_TIME = {
    "pagamentos": [("github", "pagamentos"), ("chat", "pagamentos"), ("nuvem", "pagamentos-leitura")],
    "risco": [("github", "risco"), ("chat", "risco"), ("nuvem", "risco-leitura")],
    "plataforma": [
        ("github", "plataforma"),
        ("github", "infraestrutura"),
        ("chat", "plataforma"),
        ("nuvem", "infra-leitura"),
    ],
    "dados": [("github", "dados"), ("chat", "dados"), ("nuvem", "dados-leitura")],
}
POR_NIVEL = {
    "junior": [],
    "pleno": [("nuvem", "deploy-homolog")],
    "senior": [("nuvem", "deploy-homolog"), ("nuvem", "deploy-producao")],
}
SENSIVEIS = {("github", "infraestrutura"), ("nuvem", "deploy-producao")}


def pares(acessos):
    return [(a["sistema"], a["recurso"]) for a in acessos]


@pytest.mark.parametrize("nivel", list(POR_NIVEL))
@pytest.mark.parametrize("time", list(POR_TIME))
def test_soma_dos_tres_blocos_com_sensiveis_separados(time, nivel):
    esperado = TODOS + POR_TIME[time] + POR_NIVEL[nivel]

    acessos = calcular_acessos(time, nivel)

    assert pares(acessos["comuns"]) == [a for a in esperado if a not in SENSIVEIS]
    assert pares(acessos["sensiveis"]) == [a for a in esperado if a in SENSIVEIS]


def test_plataforma_senior_tem_os_dois_sensiveis():
    acessos = calcular_acessos("plataforma", "senior")

    assert pares(acessos["sensiveis"]) == [("github", "infraestrutura"), ("nuvem", "deploy-producao")]


def test_nao_repete_acesso_presente_em_mais_de_um_bloco():
    politica = {
        "todos": {"email": True, "canais": ["geral"]},
        "por_time": {"t": {"canais": ["geral", "t"]}},
        "por_nivel": {"n": {"canais": ["t"]}},
    }

    acessos = calcular_acessos("t", "n", politica)

    assert pares(acessos["comuns"]) == [("email", "conta"), ("chat", "geral"), ("chat", "t")]
    assert acessos["sensiveis"] == []


def test_time_ausente_gera_erro():
    with pytest.raises(ErroPolitica, match="juridico"):
        calcular_acessos("juridico", "pleno")


def test_nivel_ausente_gera_erro():
    with pytest.raises(ErroPolitica, match="estagiario"):
        calcular_acessos("risco", "estagiario")


def test_times_e_canais_conhecidos():
    conhecidos = times_e_canais_conhecidos()

    assert conhecidos["github"] == ["pagamentos", "risco", "plataforma", "infraestrutura", "dados"]
    assert conhecidos["chat"] == ["geral", "avisos", "pagamentos", "risco", "plataforma", "dados"]
