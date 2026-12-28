import pytest

from esteira.identidade import ErroIdentidade, gerar_email, normalizar


def test_normalizar():
    assert normalizar("  Conceição   ÁGUA\tdo Sul ") == "conceicao agua do sul"


@pytest.mark.parametrize(
    ("nome", "email"),
    [
        ("Ana Paula da Conceição", "ana.conceicao@nimbus.dev"),
        ("Carla Mendes", "carla.mendes@nimbus.dev"),
        ("  Rodrigo   Salles ", "rodrigo.salles@nimbus.dev"),
        ("Beatriz Nunes", "beatriz.nunes@nimbus.dev"),
        ("João D'Ávila", "joao.davila@nimbus.dev"),
    ],
)
def test_gerar_email(nome, email):
    assert gerar_email(nome) == email


@pytest.mark.parametrize("nome", ["Carla", "  ", ""])
def test_nome_sem_sobrenome_gera_erro(nome):
    with pytest.raises(ErroIdentidade):
        gerar_email(nome)
