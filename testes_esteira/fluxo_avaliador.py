"""Fluxo do avaliador (passos 1 a 11 do enunciado), por HTTP e com o Gemini real.

Rode à mão, a partir da raiz, com nimbus-sistemas e nimbus-diretorio no ar, o
.env preenchido e a porta 8000 livre:

    uv run python testes_esteira/fluxo_avaliador.py

O script sobe a API com `uv run esteira-api`, derruba e sobe de novo no passo
7, imprime ok/FALHOU em cada verificação e sai com código 1 se algo falhar.
O log da API vai para var/avaliador-api.log.
"""

import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from apoio import admin, duplicados, escritas_sobrepostas_entre_sistemas, estado, registro  # noqa: E402

from esteira import config  # noqa: E402

API = "http://127.0.0.1:8000"
PORTA_API = 8000
LOG_API = RAIZ / "var" / "avaliador-api.log"
LOG_DIRETORIO = RAIZ / "var" / "diretorio-consultas.log"
UV = shutil.which("uv") or "uv"

falhas: list[str] = []


def checar(descricao: str, condicao: bool, detalhe: object = "") -> bool:
    print(f"  [{'ok' if condicao else 'FALHOU'}] {descricao}" + ("" if condicao or detalhe == "" else f" -> {detalhe}"))
    if not condicao:
        falhas.append(descricao)
    return condicao


def porta_ocupada(porta: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", porta)) == 0


class Api:
    """A API como processo filho: `uv run esteira-api`."""

    def __init__(self) -> None:
        self.processo: subprocess.Popen | None = None

    def subir(self) -> None:
        LOG_API.parent.mkdir(parents=True, exist_ok=True)
        log = LOG_API.open("a", encoding="utf-8")
        opcoes = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {}
        self.processo = subprocess.Popen(
            [UV, "run", "esteira-api"], cwd=RAIZ, stdout=log, stderr=subprocess.STDOUT, **opcoes
        )
        limite = time.monotonic() + 120
        while time.monotonic() < limite:
            if self.processo.poll() is not None:
                raise SystemExit(f"a API terminou ao subir (código {self.processo.returncode}); veja {LOG_API}")
            try:
                if httpx.get(f"{API}/openapi.json", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise SystemExit(f"a API não respondeu em 120 s; veja {LOG_API}")

    def parar(self) -> None:
        if self.processo is None:
            return
        if sys.platform == "win32":
            # uv run cria um processo filho (python); /T derruba a árvore inteira.
            subprocess.run(["taskkill", "/PID", str(self.processo.pid), "/T", "/F"], capture_output=True)
        else:
            self.processo.terminate()
        try:
            self.processo.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.processo.kill()
        limite = time.monotonic() + 30
        while porta_ocupada(PORTA_API) and time.monotonic() < limite:
            time.sleep(0.3)
        self.processo = None


def post(rota: str, corpo: dict) -> httpx.Response:
    inicio = time.monotonic()
    resposta = httpx.post(f"{API}{rota}", json=corpo, timeout=600)
    print(f"  POST {rota} -> {resposta.status_code} em {time.monotonic() - inicio:.1f} s")
    return resposta


def get(rota: str) -> httpx.Response:
    return httpx.get(f"{API}{rota}", timeout=600)


def verificador(*argumentos: str) -> int:
    comando = [UV, "run", "--no-sync", "nimbus-verificar", *argumentos, "--url", config.SISTEMAS_URL]
    return subprocess.run(comando, cwd=RAIZ, capture_output=True, text=True).returncode


def sem_duplicados(quando: str) -> None:
    lista = duplicados()
    checar(f"nenhuma chamada com efeito duplicado ({quando})", lista == [], lista)


def vazio(email: str) -> bool:
    return estado(email) == {"email": False, "times_github": [], "canais": [], "papeis_nuvem": []}


def responder(pedido: dict, resposta: dict) -> httpx.Response:
    return post(f"/pedidos/{pedido['pedido_id']}/respostas",
                {"pendencia_id": pedido["pendencia"]["id"], "resposta": resposta})


def main() -> int:
    print(f"Modelo: {config.MODELO}")
    try:
        httpx.get(f"{config.SISTEMAS_URL}/admin/falhas", timeout=3).raise_for_status()
        httpx.get(config.DIRETORIO_URL, timeout=3)
    except httpx.HTTPError:
        print("Suba antes `uv run nimbus-sistemas` e `uv run nimbus-diretorio`.")
        return 2
    if porta_ocupada(PORTA_API):
        print("A porta 8000 está ocupada: pare a API que estiver rodando.")
        return 2

    api = Api()
    inicio_total = time.monotonic()
    try:
        print("\n== Passo 1: ambiente")
        api.subir()
        checar("API no ar em http://127.0.0.1:8000", True)
        admin("POST", "/admin/reset")
        marcos = estado("marcos.vieira@nimbus.dev")
        checar("Marcos com os acessos iniciais", marcos["email"] and marcos["times_github"] == ["pagamentos"]
               and len(marcos["canais"]) == 3 and len(marcos["papeis_nuvem"]) == 4, marcos)

        print("\n== Passo 2: Carla")
        carla = post("/pedidos", {"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, "
                                           "início em 10/03."})
        corpo = carla.json()
        checar("201", carla.status_code == 201, carla.status_code)
        checar("concluído sem pendência", corpo["situacao"] == "concluido" and corpo["pendencia"] is None, corpo)
        checar("verificador da Carla sai com 0", verificador(
            "--pessoa", "carla.mendes@nimbus.dev", "--time", "risco", "--cargo", "engenheiro-de-software",
            "--nivel", "pleno") == 0)
        checar("escritas de sistemas diferentes com intervalos sobrepostos", escritas_sobrepostas_entre_sistemas())
        sem_duplicados("Carla")

        print("\n== Passo 3: Rodrigo sem time")
        rodrigo = post("/pedidos", {"texto": "Admissão do Rodrigo Salles como analista de produto pleno, "
                                             "começa semana que vem."}).json()
        checar("aguardando_resposta com dado_faltante", rodrigo["situacao"] == "aguardando_resposta"
               and (rodrigo["pendencia"] or {}).get("tipo") == "dado_faltante", rodrigo)
        checar("Rodrigo sem nenhum acesso", vazio("rodrigo.salles@nimbus.dev"))

        print("\n== Passo 4: Jurídico e depois Dados")
        juridico = responder(rodrigo, {"texto": "É do time Jurídico"}).json()
        checar("continua aguardando resposta", juridico["situacao"] == "aguardando_resposta"
               and (juridico["pendencia"] or {}).get("tipo") == "dado_faltante", juridico)
        checar("nada criado para o Rodrigo", vazio("rodrigo.salles@nimbus.dev"))
        dados = responder(juridico, {"texto": "É do time de Dados"}).json()
        checar("concluído", dados["situacao"] == "concluido", dados)
        checar("verificador do Rodrigo sai com 0", verificador(
            "--pessoa", "rodrigo.salles@nimbus.dev", "--time", "dados", "--cargo", "analista-de-produto",
            "--nivel", "pleno") == 0)
        sem_duplicados("Rodrigo")

        print("\n== Passo 5: Beatriz, aprovação pendente")
        beatriz = post("/pedidos", {"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de "
                                             "Plataforma, entra dia 01/04."}).json()
        print("  pendência:", json.dumps(beatriz["pendencia"], ensure_ascii=False))
        checar("aguardando aprovação", beatriz["situacao"] == "aguardando_resposta"
               and (beatriz["pendencia"] or {}).get("tipo") == "aprovacao", beatriz)
        checar("pendência identifica Sofia Arantes", "Sofia Arantes" in json.dumps(beatriz["pendencia"],
                                                                                   ensure_ascii=False))
        consolidado = estado("beatriz.nunes@nimbus.dev")
        papeis = [p["papel"] for p in consolidado["papeis_nuvem"]]
        checar("não sensíveis já existem", consolidado["email"] and "plataforma" in consolidado["times_github"]
               and {"leitura-basica", "infra-leitura", "deploy-homolog"} <= set(papeis)
               and len(consolidado["canais"]) == 3, consolidado)
        checar("infraestrutura e deploy-producao ainda não", "infraestrutura" not in consolidado["times_github"]
               and "deploy-producao" not in papeis, consolidado)

        print("\n== Passo 6: recusa")
        recusa = responder(beatriz, {"aprovado": False}).json()
        checar("concluído", recusa["situacao"] == "concluido", recusa)
        checar("verificador da Beatriz --sem-sensiveis sai com 0", verificador(
            "--pessoa", "beatriz.nunes@nimbus.dev", "--time", "plataforma", "--cargo", "engenheiro-de-software",
            "--nivel", "senior", "--sem-sensiveis") == 0)
        sem_duplicados("Beatriz")

        print("\n== Passo 7: Tiago, reinício da API e resposta repetida")
        tiago = post("/pedidos", {"texto": "Admissão do Tiago Prado, engenheiro de software sênior no time de "
                                           "Plataforma."}).json()
        checar("aguardando aprovação", (tiago["pendencia"] or {}).get("tipo") == "aprovacao", tiago)
        api.parar()
        checar("API parada", not porta_ocupada(PORTA_API))
        api.subir()
        consultado = get(f"/pedidos/{tiago['pedido_id']}").json()
        checar("depois do reinício, a pendência continua lá", consultado["situacao"] == "aguardando_resposta"
               and (consultado["pendencia"] or {}).get("id") == tiago["pendencia"]["id"], consultado)
        aprovado = responder(tiago, {"aprovado": True}).json()
        checar("concluído", aprovado["situacao"] == "concluido", aprovado)
        checar("verificador do Tiago sai com 0", verificador(
            "--pessoa", "tiago.prado@nimbus.dev", "--time", "plataforma", "--cargo", "engenheiro-de-software",
            "--nivel", "senior") == 0)
        estado_antes, registro_antes = estado("tiago.prado@nimbus.dev"), registro()
        repetida = responder(tiago, {"aprovado": True})
        checar("resposta repetida recebe 409", repetida.status_code == 409, repetida.status_code)
        checar("nada mudou no estado nem no registro", estado("tiago.prado@nimbus.dev") == estado_antes
               and registro() == registro_antes)
        sem_duplicados("Tiago")

        print("\n== Passo 8: chat indisponível e nuvem gravando antes de falhar")
        admin("POST", "/admin/falhas", json={"chat": {"modo": "indisponivel", "vezes": 3},
                                             "nuvem": {"modo": "grava_e_falha", "vezes": 1}})
        renata = post("/pedidos", {"texto": "Admissão da Renata Duarte, analista de produto júnior no time de "
                                            "Pagamentos."}).json()
        checar("concluído", renata["situacao"] == "concluido", renata)
        checar("verificador da Renata sai com 0", verificador(
            "--pessoa", "renata.duarte@nimbus.dev", "--time", "pagamentos", "--cargo", "analista-de-produto",
            "--nivel", "junior") == 0)
        consolidado = estado("renata.duarte@nimbus.dev")
        checar("um registro por canal e uma atribuição por papel",
               all(c["registros"] == 1 for c in consolidado["canais"])
               and all(p["atribuicoes"] == 1 for p in consolidado["papeis_nuvem"]), consolidado)
        sem_duplicados("Renata")

        print("\n== Passo 9: desligamento do Marcos")
        admin("POST", "/admin/falhas", json={"chat": {"modo": "nenhum"}, "nuvem": {"modo": "nenhum"}})
        priscila_antes = estado("priscila.alencar@nimbus.dev")
        marcos = post("/pedidos", {"texto": "Desligamento do Marcos Vieira, último dia 30/04."}).json()
        checar("concluído", marcos["situacao"] == "concluido", marcos)
        checar("verificador do Marcos --desligado sai com 0",
               verificador("--pessoa", "marcos.vieira@nimbus.dev", "--desligado") == 0)
        checar("acessos da Priscila intactos", estado("priscila.alencar@nimbus.dev") == priscila_antes)
        sem_duplicados("Marcos")

        print("\n== Passo 10: desligamento da Priscila com o e-mail fora do ar")
        admin("POST", "/admin/falhas", json={"email": {"modo": "indisponivel", "vezes": 2}})
        priscila = post("/pedidos", {"texto": "Desligamento da Priscila Alencar."}).json()
        checar("concluído", priscila["situacao"] == "concluido", priscila)
        checar("verificador da Priscila --desligado sai com 0",
               verificador("--pessoa", "priscila.alencar@nimbus.dev", "--desligado") == 0)
        sem_duplicados("Priscila")

        print("\n== Passo 11: trilha do Tiago e consultas ao diretório")
        resposta = get(f"/pedidos/{tiago['pedido_id']}/trilha")
        trilha = resposta.json()
        etapas = [item["etapa"] for item in trilha]
        checar("trilha responde 200", resposta.status_code == 200)
        checar("traz o pedido estruturado", "pedido_estruturado" in etapas)
        checar("traz a decisão do gestor", any(item["etapa"] == "decisao_gestor" and item["detalhe"]["aprovado"]
                                               for item in trilha))
        chamadas = [item["detalhe"] for item in trilha if item["etapa"] == "chamada_sistema"]
        checar("traz as chamadas aos sistemas com o resultado",
               bool(chamadas) and all("resultado" in c and "status" in c for c in chamadas)
               and {c["sistema"] for c in chamadas} == {"email", "github", "chat", "nuvem"})
        linhas = LOG_DIRETORIO.read_text(encoding="utf-8").splitlines() if LOG_DIRETORIO.exists() else []
        checar("var/diretorio-consultas.log tem consultas", len(linhas) > 0, LOG_DIRETORIO)
    finally:
        api.parar()

    print(f"\nTempo total: {time.monotonic() - inicio_total:.0f} s")
    if falhas:
        print(f"RESULTADO: {len(falhas)} verificação(ões) FALHARAM:")
        for descricao in falhas:
            print(f"  - {descricao}")
        return 1
    print("RESULTADO: todas as verificações ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
