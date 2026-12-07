"""Conferência do pedido extraído no diretório (via MCP), em código.

O que o agente devolveu nunca é aceito de olhos fechados: time, cargo e nível
(na admissão) e a pessoa (no desligamento) são conferidos no diretório. Quando
falta um dado ou ele não existe, a saída é uma PERGUNTA ao RH (regra 5), montada
aqui, sem inventar valor e antes de qualquer acesso ser criado.
"""

import unicodedata
from typing import Any, Literal

from pydantic import BaseModel

from esteira import diretorio
from esteira.agente import PedidoExtraido
from esteira.identidade import NomeIncompleto, gerar_email


class Gestor(BaseModel):
    nome: str
    email: str


class PedidoValidado(BaseModel):
    """Pedido conferido no diretório, pronto para a política e os sistemas."""

    tipo: Literal["admissao", "desligamento"]
    pessoa: str
    email: str
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None
    gestor: Gestor | None = None

    def para_contrato(self) -> dict[str, Any]:
        """Formato do campo `pedido` no contrato da API."""
        dados: dict[str, Any] = {"tipo": self.tipo, "pessoa": self.pessoa}
        if self.tipo == "admissao":
            dados |= {"time": self.time, "cargo": self.cargo, "nivel": self.nivel}
        return dados


class ResultadoValidacao(BaseModel):
    pedido: PedidoValidado | None = None
    pergunta: str | None = None


def _normalizar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


async def validar(extraido: PedidoExtraido) -> ResultadoValidacao:
    if extraido.tipo is None:
        return ResultadoValidacao(pergunta="O pedido é de admissão ou de desligamento? Informe também o nome completo da pessoa.")
    if not extraido.pessoa:
        return ResultadoValidacao(pergunta="Qual é o nome completo da pessoa?")
    if extraido.tipo == "desligamento":
        return await _validar_desligamento(extraido)
    return await _validar_admissao(extraido)


async def _validar_desligamento(extraido: PedidoExtraido) -> ResultadoValidacao:
    colaborador = await diretorio.consultar_colaborador(extraido.pessoa or "")
    if colaborador is None or colaborador.get("situacao") != "ativo":
        return ResultadoValidacao(
            pergunta=(
                f"Não encontrei {extraido.pessoa} entre os colaboradores ativos do diretório. "
                "Qual é o nome completo ou o e-mail corporativo da pessoa a ser desligada?"
            )
        )
    return ResultadoValidacao(
        pedido=PedidoValidado(tipo="desligamento", pessoa=colaborador["nome"], email=colaborador["email"])
    )


async def _validar_admissao(extraido: PedidoExtraido) -> ResultadoValidacao:
    pessoa = extraido.pessoa or ""
    try:
        email = gerar_email(pessoa)
    except NomeIncompleto:
        return ResultadoValidacao(pergunta=f"Qual é o nome completo (nome e sobrenome) de {pessoa}?")

    problemas: list[str] = []

    time = None
    if not extraido.time:
        problemas.append(f"Qual é o time de {pessoa}?")
    else:
        time = await diretorio.consultar_time(extraido.time)
        if time is None:
            times = await diretorio.listar_times()
            nomes = ", ".join(t["nome"] for t in times)
            problemas.append(f"O time \"{extraido.time}\" não existe no diretório. Qual é o time de {pessoa}? Times válidos: {nomes}.")

    cargos, niveis = await diretorio.listar_cargos()
    cargo = None
    if not extraido.cargo:
        problemas.append(f"Qual é o cargo de {pessoa}?")
    else:
        procurado = _normalizar(extraido.cargo)
        cargo = next((c for c in cargos if procurado in (_normalizar(c["id"]), _normalizar(c["nome"]))), None)
        if cargo is None:
            nomes = ", ".join(c["nome"] for c in cargos)
            problemas.append(f"O cargo \"{extraido.cargo}\" não existe no diretório. Qual é o cargo de {pessoa}? Cargos válidos: {nomes}.")

    nivel = None
    if not extraido.nivel:
        problemas.append(f"Qual é o nível de {pessoa} ({', '.join(niveis)})?")
    else:
        nivel = next((n for n in niveis if _normalizar(n) == _normalizar(extraido.nivel)), None)
        if nivel is None:
            problemas.append(f"O nível \"{extraido.nivel}\" não existe. Qual é o nível de {pessoa} ({', '.join(niveis)})?")

    if problemas:
        return ResultadoValidacao(pergunta=" ".join(problemas))

    assert time is not None and cargo is not None and nivel is not None
    return ResultadoValidacao(
        pedido=PedidoValidado(
            tipo="admissao",
            pessoa=pessoa,
            email=email,
            time=time["id"],
            cargo=cargo["id"],
            nivel=nivel,
            gestor=Gestor(nome=time["gestor"]["nome"], email=time["gestor"]["email"]),
        )
    )
