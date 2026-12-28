"""Conversão dos trechos copiados pelo modelo em ids do diretório.

O modelo só copia trechos do texto do RH. Este módulo, sem modelo nenhum,
decide se cada trecho corresponde a um time, cargo e nível do diretório, e se
foi mesmo o RH quem o escreveu (ancoragem). Trecho que não casa, que casa com
mais de uma opção ou que não está no texto do RH é tratado como ausente, e o
fluxo pergunta ao RH em vez de chutar.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from esteira.identidade import ErroIdentidade, gerar_email, normalizar

LIGACOES = {
    "a", "as", "o", "os", "de", "do", "da", "dos", "das", "no", "na", "nos", "nas",
    "em", "e", "um", "uma", "para", "pra", "com", "ao", "aos",
}
GENERICAS_TIME = {"time", "equipe", "squad", "area"}
ABREVIACOES_NIVEL = {"jr": "junior", "pl": "pleno", "sr": "senior"}
TIPOS = ("admissao", "desligamento")


class ConsultaDiretorio(Protocol):
    async def listar_times(self) -> list[dict[str, Any]]: ...
    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any] | None: ...
    async def listar_cargos(self) -> dict[str, Any]: ...
    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any] | None: ...


# Palavras e comparação


def palavras(texto: str | None) -> list[str]:
    """Palavras normalizadas, sem pontuação, incluindo as de ligação."""
    return re.sub(r"[^a-z0-9]+", " ", normalizar(texto or "")).split()


def tokens(texto: str | None) -> list[str]:
    """Palavras normalizadas sem as de ligação."""
    return [p for p in palavras(texto) if p not in LIGACOES]


def radical(palavra: str) -> str:
    """Tira o plural e depois o gênero: 'engenheiras' e 'engenheiro' viram 'engenheir'."""
    if len(palavra) > 3 and palavra.endswith("s"):
        palavra = palavra[:-1]
    if len(palavra) > 3 and palavra[-1] in "ao":
        palavra = palavra[:-1]
    return palavra


def casa(token: str, outro: str) -> bool:
    """Mesmo radical, ou token de 3+ letras que é prefixo do outro ('eng' casa 'engenheiro')."""
    return radical(token) == radical(outro) or (len(token) >= 3 and outro.startswith(token))


def ancorado(valor: str | None, textos_rh: list[str]) -> bool:
    """Toda palavra do valor casa com alguma palavra escrita pelo RH."""
    do_valor = tokens(valor)
    if not do_valor:
        return False
    escritas = [t for texto in textos_rh for t in tokens(texto)]
    return all(any(casa(v, t) or casa(t, v) for t in escritas) for v in do_valor)


# Resolução de nível, cargo e time


def _nivel_do_token(token: str, niveis: list[str]) -> set[str]:
    token = ABREVIACOES_NIVEL.get(token, token)
    return {nivel for nivel in niveis if casa(token, nivel)}


def resolver_nivel(trecho: str | None, niveis: list[str]) -> str | None:
    """O único nível citado no trecho, aceitando gênero e jr/pl/sr; senão None."""
    achados = {nivel for token in tokens(trecho) for nivel in _nivel_do_token(token, niveis)}
    return achados.pop() if len(achados) == 1 else None


def resolver_cargo(trecho: str | None, cargos: list[dict[str, str]], niveis: list[str]) -> str | None:
    """O único cargo com que todas as palavras do trecho (fora as de nível) casam; senão None."""
    procuradas = [t for t in tokens(trecho) if not _nivel_do_token(t, niveis)]
    if not procuradas:
        return None
    candidatos = []
    for cargo in cargos:
        do_cargo = set(tokens(cargo["id"].replace("-", " "))) | set(tokens(cargo.get("nome")))
        if all(any(casa(t, p) for p in do_cargo) for t in procuradas):
            candidatos.append(cargo["id"])
    return candidatos[0] if len(candidatos) == 1 else None


def limpar_time(trecho: str | None) -> str:
    """Tira do início as palavras genéricas ('time de Dados' -> 'dados')."""
    restantes = palavras(trecho)
    while restantes and (restantes[0] in GENERICAS_TIME or restantes[0] in LIGACOES):
        restantes.pop(0)
    return " ".join(restantes)


def _sem_trecho(texto: str, trecho: str | None) -> str:
    """O texto sem o trecho do cargo, para o time não ser ancorado dentro dele."""
    if not trecho:
        return texto
    return f" {' '.join(palavras(texto))} ".replace(f" {' '.join(palavras(trecho))} ", " ")


# Interpretação completa


@dataclass
class Interpretacao:
    tipo: str | None = None
    pessoa: str | None = None
    email: str | None = None
    time: dict[str, Any] | None = None
    cargo: str | None = None
    nivel: str | None = None
    faltas: list[str] = field(default_factory=list)

    @property
    def completo(self) -> bool:
        return not self.faltas

    @property
    def pergunta(self) -> str | None:
        if self.completo:
            return None
        quem = f" de {self.pessoa}" if self.pessoa else ""
        assunto = {"admissao": f"a admissão{quem}", "desligamento": f"o desligamento{quem}"}.get(
            self.tipo or "", "o pedido"
        )
        return f"Para seguir com {assunto}, preciso saber: " + "; ".join(self.faltas) + "."

    def pedido_estruturado(self) -> dict[str, Any]:
        return {
            "tipo": self.tipo,
            "pessoa": self.pessoa,
            "time": self.time["id"] if self.time else None,
            "cargo": self.cargo,
            "nivel": self.nivel,
        }


def _opcoes(itens: list[str]) -> str:
    return "opções: " + ", ".join(itens)


async def interpretar(
    extraido: dict[str, Any], textos_rh: list[str], diretorio: ConsultaDiretorio
) -> Interpretacao:
    """Resolve a extração do modelo contra o diretório e diz o que falta perguntar.

    `extraido` pode vir sem as chaves nulas, por isso só se usa .get().
    `textos_rh` são o pedido e as respostas do RH, sem as perguntas da esteira.
    """
    resultado = Interpretacao()
    tipo = extraido.get("tipo")
    resultado.tipo = tipo if tipo in TIPOS else None
    pessoa = extraido.get("pessoa")
    pessoa = pessoa.strip() if pessoa and ancorado(pessoa, textos_rh) else None
    resultado.pessoa = pessoa

    if resultado.tipo is None:
        resultado.faltas.append("se o pedido é de admissão ou de desligamento")
        if not pessoa:
            resultado.faltas.append("o nome completo da pessoa")
        return resultado

    if resultado.tipo == "desligamento":
        if not pessoa:
            resultado.faltas.append("o nome completo ou o e-mail de quem será desligado")
            return resultado
        colaborador = await diretorio.consultar_colaborador(pessoa)
        if colaborador is None:
            resultado.faltas.append(
                f"'{pessoa}' não foi encontrado no diretório; informe o nome completo ou o e-mail de quem será desligado"
            )
            return resultado
        resultado.pessoa = colaborador["nome"]
        resultado.email = colaborador["email"]
        return resultado

    # Admissão: pessoa com sobrenome, cargo, nível e time do diretório.
    if not pessoa:
        resultado.faltas.append("o nome completo da pessoa")
    else:
        try:
            resultado.email = gerar_email(pessoa)
        except ErroIdentidade:
            resultado.faltas.append(f"o sobrenome de '{pessoa}'")

    catalogo = await diretorio.listar_cargos()
    cargos, niveis = catalogo["cargos"], catalogo["niveis"]

    trecho_cargo = extraido.get("cargo")
    trecho_cargo = trecho_cargo if ancorado(trecho_cargo, textos_rh) else None
    resultado.cargo = resolver_cargo(trecho_cargo, cargos, niveis)
    nomes_cargos = [c.get("nome") or c["id"] for c in cargos]
    if not trecho_cargo:
        resultado.faltas.append(f"o cargo ({_opcoes(nomes_cargos)})")
    elif resultado.cargo is None:
        resultado.faltas.append(f"o cargo: '{trecho_cargo}' não corresponde a um único cargo ({_opcoes(nomes_cargos)})")

    trecho_nivel = extraido.get("nivel")
    trecho_nivel = trecho_nivel if ancorado(trecho_nivel, textos_rh) else None
    if trecho_nivel:
        resultado.nivel = resolver_nivel(trecho_nivel, niveis)
    elif trecho_cargo:
        # "engenheira de software plena": o nível veio dentro do trecho do cargo.
        resultado.nivel = resolver_nivel(trecho_cargo, niveis)
    if resultado.nivel is None:
        if trecho_nivel:
            resultado.faltas.append(f"o nível: '{trecho_nivel}' não é um nível válido ({_opcoes(niveis)})")
        else:
            resultado.faltas.append(f"o nível ({_opcoes(niveis)})")

    # O time precisa estar escrito fora do trecho do cargo: "engenheiro de dados"
    # não diz que a pessoa é do time de Dados.
    trecho_time = limpar_time(extraido.get("time"))
    fora_do_cargo = [_sem_trecho(texto, trecho_cargo) for texto in textos_rh]
    if trecho_time and ancorado(trecho_time, fora_do_cargo):
        resultado.time = await diretorio.consultar_time(trecho_time)
        if resultado.time is None:
            times = [t["nome"] for t in await diretorio.listar_times()]
            resultado.faltas.append(f"o time: '{extraido.get('time')}' não existe no diretório ({_opcoes(times)})")
    else:
        times = [t["nome"] for t in await diretorio.listar_times()]
        resultado.faltas.append(f"o time ({_opcoes(times)})")
    return resultado
