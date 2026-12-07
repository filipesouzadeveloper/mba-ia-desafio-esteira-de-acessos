"""Garantia 1: quem decide acesso é a política.

A lista de acessos de cada pessoa sai de `dados/politica.json`, aplicada aqui em
código a partir do time e do nível. O modelo de linguagem nunca participa desta
etapa: ele só extrai time e nível do texto, e este módulo decide o resto.

A soma é a dos três blocos (`todos` + `por_time[time]` + `por_nivel[nivel]`), sem
repetição, e o bloco `sensiveis` marca o que exige aprovação do gestor.
"""

import json
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel

from esteira import config

Sistema = Literal["email", "github", "chat", "nuvem"]

# Chave da política -> sistema que atende aquele tipo de acesso.
CHAVES_POR_SISTEMA: dict[str, Sistema] = {
    "times_github": "github",
    "canais": "chat",
    "papeis_nuvem": "nuvem",
}


class Acesso(BaseModel):
    """Um acesso concreto: o sistema, o recurso nele e se é sensível."""

    sistema: Sistema
    recurso: str
    sensivel: bool = False

    @property
    def chave(self) -> str:
        return f"{self.sistema}:{self.recurso}"


class PoliticaInvalida(ValueError):
    """Time ou nível sem bloco correspondente na política."""


@cache
def carregar_politica() -> dict[str, Any]:
    with config.CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular_acessos(time: str, nivel: str, email: str) -> list[Acesso]:
    """Aplica a política ao time e ao nível e devolve todos os acessos da pessoa.

    Os sensíveis vêm marcados com `sensivel=True`; quem chama decide quando
    criá-los (só depois da aprovação do gestor).
    """
    politica = carregar_politica()
    if time not in politica.get("por_time", {}):
        raise PoliticaInvalida(f"o time {time!r} não tem bloco na política")
    if nivel not in politica.get("por_nivel", {}):
        raise PoliticaInvalida(f"o nível {nivel!r} não tem bloco na política")

    camadas = (politica.get("todos", {}), politica["por_time"][time], politica["por_nivel"][nivel])
    sensiveis = politica.get("sensiveis", {})

    acessos: list[Acesso] = []
    if any(camada.get("email", False) for camada in camadas):
        acessos.append(Acesso(sistema="email", recurso=email))
    for chave, sistema in CHAVES_POR_SISTEMA.items():
        recursos = _sem_repetir([r for camada in camadas for r in camada.get(chave, [])])
        for recurso in recursos:
            acessos.append(Acesso(sistema=sistema, recurso=recurso, sensivel=recurso in sensiveis.get(chave, [])))
    return acessos


def universo_revogacao() -> dict[Sistema, list[str]]:
    """Todos os times do GitHub e canais do chat citados em qualquer bloco da política.

    Usado no desligamento (Garantia 5): a revogação varre cada um deles, além da
    conta de e-mail e de todas as atribuições de nuvem da pessoa.
    """
    politica = carregar_politica()
    blocos = [politica.get("todos", {})]
    blocos += list(politica.get("por_time", {}).values())
    blocos += list(politica.get("por_nivel", {}).values())
    blocos.append(politica.get("sensiveis", {}))
    return {
        sistema: _sem_repetir([r for bloco in blocos for r in bloco.get(chave, [])])
        for chave, sistema in CHAVES_POR_SISTEMA.items()
    }
