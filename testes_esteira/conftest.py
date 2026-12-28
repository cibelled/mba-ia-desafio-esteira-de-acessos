import pytest

from esteira import config


@pytest.fixture(autouse=True)
def trilha_temporaria(tmp_path, monkeypatch):
    """Cada teste grava a trilha num banco próprio, longe de var/esteira.db."""
    caminho = tmp_path / "esteira.db"
    monkeypatch.setattr(config, "CAMINHO_TRILHA", caminho)
    return caminho
