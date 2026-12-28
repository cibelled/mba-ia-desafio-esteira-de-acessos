"""Normalização de nomes e geração do e-mail corporativo."""

import re
import unicodedata

DOMINIO = "nimbus.dev"


class ErroIdentidade(ValueError):
    """Nome que não permite gerar o e-mail corporativo."""


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos e com os espaços colapsados."""
    decomposto = unicodedata.normalize("NFKD", texto)
    sem_acentos = "".join(c for c in decomposto if not unicodedata.combining(c))
    return " ".join(sem_acentos.lower().split())


def gerar_email(nome: str) -> str:
    """Primeiro nome e último sobrenome: 'Ana Paula da Conceição' -> ana.conceicao@nimbus.dev."""
    palavras = [re.sub(r"[^a-z0-9]", "", p) for p in normalizar(nome).split()]
    palavras = [p for p in palavras if p]
    if len(palavras) < 2:
        raise ErroIdentidade(f"o nome '{nome}' precisa ter nome e sobrenome para gerar o e-mail")
    return f"{palavras[0]}.{palavras[-1]}@{DOMINIO}"
