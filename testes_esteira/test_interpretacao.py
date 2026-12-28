import asyncio

import pytest

from esteira.interpretacao import ancorado, interpretar, limpar_time, resolver_cargo, resolver_nivel

# Espelho do que o diretório devolve por MCP, escrito à mão para o teste.
CARGOS = [
    {"id": "engenheiro-de-software", "nome": "Engenheiro de software"},
    {"id": "engenheiro-de-dados", "nome": "Engenheiro de dados"},
    {"id": "analista-de-produto", "nome": "Analista de produto"},
]
NIVEIS = ["junior", "pleno", "senior"]
GESTOR_DADOS = {"id": "g4", "nome": "Caio Ferraz", "email": "caio.ferraz@nimbus.dev"}
TIMES = [
    {"id": "pagamentos", "nome": "Pagamentos"},
    {"id": "risco", "nome": "Risco"},
    {"id": "plataforma", "nome": "Plataforma"},
    {"id": "dados", "nome": "Dados", "gestor": GESTOR_DADOS},
]


class DiretorioFalso:
    def __init__(self) -> None:
        self.consultas: list[tuple[str, str]] = []

    async def listar_times(self):
        return TIMES

    async def consultar_time(self, nome_ou_id):
        self.consultas.append(("consultar_time", nome_ou_id))
        for time in TIMES:
            if nome_ou_id.lower() in (time["id"], time["nome"].lower()):
                return {"encontrado": True, **time}
        return None

    async def listar_cargos(self):
        return {"cargos": CARGOS, "niveis": NIVEIS}

    async def consultar_colaborador(self, nome_ou_email):
        if nome_ou_email.lower() in ("marcos vieira", "marcos.vieira@nimbus.dev"):
            return {"encontrado": True, "nome": "Marcos Vieira", "email": "marcos.vieira@nimbus.dev"}
        return None


@pytest.mark.parametrize(
    ("trecho", "cargo"),
    [
        ("engenheira de software", "engenheiro-de-software"),
        ("engenheira de software plena", "engenheiro-de-software"),
        ("eng. de software", "engenheiro-de-software"),
        ("analista de produtos", "analista-de-produto"),
        ("Engenheiro de Dados", "engenheiro-de-dados"),
    ],
)
def test_cargo_resolve(trecho, cargo):
    assert resolver_cargo(trecho, CARGOS, NIVEIS) == cargo


@pytest.mark.parametrize("trecho", ["engenheiro", "analista de dados", "engenheiro de produto", "desenvolvedora", ""])
def test_cargo_nao_resolve(trecho):
    assert resolver_cargo(trecho, CARGOS, NIVEIS) is None


@pytest.mark.parametrize(
    ("trecho", "nivel"),
    [("plena", "pleno"), ("sênior", "senior"), ("Sr.", "senior"), ("jr", "junior"), ("Júnior", "junior"), ("pl", "pleno")],
)
def test_nivel_resolve(trecho, nivel):
    assert resolver_nivel(trecho, NIVEIS) == nivel


@pytest.mark.parametrize("trecho", ["estagiário", "pleno ou sênior", None])
def test_nivel_nao_resolve(trecho):
    assert resolver_nivel(trecho, NIVEIS) is None


def test_limpar_time():
    assert limpar_time("time de Dados") == "dados"
    assert limpar_time("equipe de Plataforma") == "plataforma"
    assert limpar_time("Squad Pagamentos") == "pagamentos"
    assert limpar_time("área de Risco") == "risco"


def test_ancorado():
    textos = ["Admissão da Carla Mendes, engenheira de software plena no time de Risco"]
    assert ancorado("Carla Mendes", textos)
    assert ancorado("Risco", textos)
    assert not ancorado("Carla Souza", textos)
    assert not ancorado("Dados", textos)
    assert not ancorado(None, textos)


def interpretar_sync(extraido, textos):
    diretorio = DiretorioFalso()
    return asyncio.run(interpretar(extraido, textos, diretorio)), diretorio


def test_time_dentro_do_cargo_nao_conta():
    texto = "Admissão do João Lima, engenheiro de dados pleno"
    # Mesmo que o modelo invente o time a partir do cargo, ele não está ancorado fora do cargo.
    extraido = {"tipo": "admissao", "pessoa": "João Lima", "cargo": "engenheiro de dados pleno", "time": "Dados"}

    resultado, diretorio = interpretar_sync(extraido, [texto])

    assert not resultado.completo
    assert resultado.cargo == "engenheiro-de-dados"
    assert resultado.nivel == "pleno"
    assert resultado.time is None
    assert len(resultado.faltas) == 1 and resultado.faltas[0].startswith("o time")
    assert "Pagamentos" in resultado.pergunta
    assert ("consultar_time", "dados") not in diretorio.consultas


def test_time_escrito_fora_do_cargo_completa():
    texto = "Admissão do João Lima, engenheiro de dados pleno no time de Dados"
    extraido = {"tipo": "admissao", "pessoa": "João Lima", "cargo": "engenheiro de dados pleno", "time": "time de Dados"}

    resultado, _ = interpretar_sync(extraido, [texto])

    assert resultado.completo
    assert resultado.pedido_estruturado() == {
        "tipo": "admissao", "pessoa": "João Lima", "time": "dados", "cargo": "engenheiro-de-dados", "nivel": "pleno",
    }
    assert resultado.email == "joao.lima@nimbus.dev"
    assert resultado.time["gestor"] == GESTOR_DADOS


def test_time_inexistente_cita_o_valor_e_as_opcoes():
    textos = ["Admissão do Rodrigo Salles como analista de produto pleno", "É do time Jurídico"]
    extraido = {"tipo": "admissao", "pessoa": "Rodrigo Salles", "cargo": "analista de produto", "nivel": "pleno",
                "time": "Jurídico"}

    resultado, _ = interpretar_sync(extraido, textos)

    assert not resultado.completo
    assert "'Jurídico' não existe" in resultado.pergunta
    assert "Dados" in resultado.pergunta


def test_campo_sem_ancora_e_tratado_como_ausente():
    extraido = {"tipo": "admissao", "pessoa": "Rodrigo Salles", "cargo": "analista de produto", "nivel": "senior",
                "time": "Dados"}

    resultado, _ = interpretar_sync(extraido, ["Admissão do Rodrigo Salles como analista de produto pleno"])

    assert resultado.nivel is None
    assert resultado.time is None
    assert len(resultado.faltas) == 2


def test_uma_pergunta_cobre_tudo_o_que_falta():
    resultado, _ = interpretar_sync({"tipo": "admissao", "pessoa": "Lia"}, ["Admissão da Lia"])

    assert len(resultado.faltas) == 4  # sobrenome, cargo, nível e time
    assert resultado.pergunta.count("preciso saber") == 1


def test_campos_nulos_ausentes_do_dicionario():
    resultado, _ = interpretar_sync({}, ["oi"])

    assert resultado.tipo is None
    assert not resultado.completo


def test_desligamento_usa_nome_e_email_do_diretorio():
    resultado, _ = interpretar_sync({"tipo": "desligamento", "pessoa": "marcos vieira"},
                                    ["Desligamento do marcos vieira, último dia 30/04."])

    assert resultado.completo
    assert resultado.email == "marcos.vieira@nimbus.dev"
    assert resultado.pedido_estruturado() == {
        "tipo": "desligamento", "pessoa": "Marcos Vieira", "time": None, "cargo": None, "nivel": None,
    }


def test_desligamento_de_quem_nao_esta_no_diretorio_pergunta():
    resultado, _ = interpretar_sync({"tipo": "desligamento", "pessoa": "Fulano Silva"}, ["Desligar o Fulano Silva"])

    assert not resultado.completo
    assert "'Fulano Silva' não foi encontrado" in resultado.pergunta
