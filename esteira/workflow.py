"""Grafo do workflow da esteira (Google ADK 2 `Workflow`).

    START → preparar → extrair (LlmAgent) → validar ─┬─ faltante    → perguntar_rh → (volta a) preparar
                                                     ├─ admissao    → calcular_acessos ─┬→ prov_email  ─┐
                                                     │                                 ├→ prov_github ─┼→ juntar_admissao → concluir_admissao
                                                     │                                 ├→ prov_chat   ─┤
                                                     │                                 ├→ prov_nuvem  ─┤
                                                     │                                 └→ aprovacao_gestor → prov_sensiveis ─┘
                                                     └─ desligamento → planejar_revogacao ─┬→ rev_email/rev_github/rev_chat/rev_nuvem
                                                                                          └→ juntar_desligamento → concluir_desligamento

Só `extrair` usa o modelo. Todos os outros nós são código: o roteamento, a
conferência no diretório (MCP), a política (Garantia 1), as chamadas
idempotentes aos sistemas (Garantia 3) e a junção dos ramos paralelos (Garantias 4 e 5).
"""

import asyncio
import logging
from typing import Any

from google.adk import Context, Event
from google.adk.events import RequestInput
from google.adk.workflow import START, JoinNode, RetryConfig, Workflow, node
from google.genai import types

from esteira import auditoria, diretorio
from esteira.agente import PedidoExtraido, criar_agente_extrator, montar_entrada
from esteira.politica import Acesso, calcular_acessos
from esteira.sistemas import operacoes
from esteira.sistemas.base import ClienteNimbus, Resultado
from esteira.validacao import PedidoValidado, validar

logger = logging.getLogger("esteira.workflow")

SISTEMAS = ("email", "github", "chat", "nuvem")

# Segunda camada de retentativa, por cima da retentativa de cada chamada HTTP.
# Repetir um nó inteiro é seguro porque toda operação nos sistemas é idempotente.
RETENTATIVA_NO = RetryConfig(max_attempts=3, initial_delay=1.0, max_delay=5.0, jitter=0.0)


def _chave(resultado: Resultado) -> str:
    """Identificação do acesso no contrato da API: "sistema:recurso"."""
    return f"{resultado.sistema}:{resultado.recurso}"


def _texto_de(valor: Any) -> str:
    """Extrai texto da mensagem inicial (Content) ou de uma resposta do RH ({"texto": ...})."""
    if isinstance(valor, types.Content):
        return "".join(p.text or "" for p in valor.parts or [])
    if isinstance(valor, dict):
        if "parts" in valor:
            return "".join(p.get("text") or "" for p in valor.get("parts") or [])
        return str(valor.get("texto", ""))
    return str(valor or "")


# ---------------------------------------------------------------------------
# Leitura do pedido e perguntas ao RH
# ---------------------------------------------------------------------------


@node
async def preparar(ctx: Context, node_input: Any) -> str:
    """Guarda o texto do RH (e cada resposta a uma pergunta) e monta a entrada do agente.

    O catálogo de times, cargos e níveis vem do diretório, pelo MCP.
    """
    if "texto_original" not in ctx.state:
        ctx.state["texto_original"] = _texto_de(node_input)
        ctx.state["historico"] = []
    else:
        historico = list(ctx.state.get("historico", []))
        historico.append({"pergunta": ctx.state.get("pergunta_pendente", ""), "resposta": _texto_de(node_input)})
        ctx.state["historico"] = historico
        ctx.state["pergunta_pendente"] = None

    times = await diretorio.listar_times()
    cargos, niveis = await diretorio.listar_cargos()
    return montar_entrada(ctx.state["texto_original"], ctx.state["historico"], times, cargos, niveis)


@node
async def validar_pedido(ctx: Context, node_input: dict) -> Event:
    """Confere o pedido extraído no diretório (MCP) e escolhe a rota."""
    extraido = PedidoExtraido.model_validate(node_input)
    ctx.state["pedido_extraido"] = extraido.model_dump()
    resultado = await validar(extraido)
    # Registro explícito: a saída do agente não chega ao plugin como saída de nó.
    auditoria.registrar(
        ctx.session.id,
        "pedido_estruturado",
        {
            "extraido_pelo_agente": extraido.model_dump(),
            "validado_no_diretorio": resultado.pedido.model_dump() if resultado.pedido else None,
            "pergunta_ao_rh": resultado.pergunta,
        },
    )
    if resultado.pedido is None:
        ctx.state["pergunta_pendente"] = resultado.pergunta
        return Event(output={"pergunta": resultado.pergunta}, route="faltante")
    ctx.state["pedido"] = resultado.pedido.model_dump()
    return Event(output=resultado.pedido.model_dump(), route=resultado.pedido.tipo)


@node
async def perguntar_rh(node_input: dict):
    """Pausa o fluxo e pergunta ao RH. A resposta vira a saída deste nó e volta a `preparar`."""
    yield RequestInput(
        message=node_input["pergunta"],
        payload={"tipo": "dado_faltante", "mensagem": node_input["pergunta"]},
    )


# ---------------------------------------------------------------------------
# Admissão: política em código e provisionamento paralelo
# ---------------------------------------------------------------------------


@node
def calcular_acessos_pedido(node_input: dict) -> dict:
    """Garantia 1: a lista de acessos sai da política, em código, a partir do time e do nível."""
    pedido = PedidoValidado.model_validate(node_input)
    assert pedido.time and pedido.nivel
    acessos = calcular_acessos(pedido.time, pedido.nivel, pedido.email)
    return {"pedido": pedido.model_dump(), "acessos": [a.model_dump() for a in acessos]}


def _no_provisionar(sistema: str):
    async def provisionar(ctx: Context, node_input: dict) -> dict:
        pedido = PedidoValidado.model_validate(node_input["pedido"])
        acessos = [Acesso.model_validate(a) for a in node_input["acessos"]]
        nao_sensiveis = [a for a in acessos if not a.sensivel]
        async with ClienteNimbus(observador=auditoria.observador_de(ctx.session.id)) as cliente:
            resultados = await operacoes.provisionar(cliente, sistema, nao_sensiveis, pedido.email, ctx.session.id)
        # Chave própria por ramo: ramos paralelos não disputam a mesma chave de estado.
        ctx.state[f"criados_{sistema}"] = [_chave(r) for r in resultados]
        return {"sistema": sistema, "resultados": [r.model_dump() for r in resultados]}

    return node(provisionar, name=f"prov_{sistema}", retry_config=RETENTATIVA_NO)


@node
async def aprovacao_gestor(node_input: dict):
    """Garantia 2: ramo paralelo que espera o gestor do time para os acessos sensíveis.

    Roda ao lado dos quatro ramos de provisionamento. O `RequestInput` pausa só
    este ramo: os não sensíveis continuam sendo criados enquanto a decisão não
    chega. A pendência identifica o gestor (vindo do diretório) e lista os
    sensíveis (vindos da política). Sem sensíveis, o ramo segue direto.
    """
    pedido = PedidoValidado.model_validate(node_input["pedido"])
    sensiveis = [Acesso.model_validate(a) for a in node_input["acessos"] if a["sensivel"]]
    if not sensiveis:
        yield {"aprovado": None}
        return
    assert pedido.gestor is not None
    acessos_txt = ", ".join(f"{a.recurso} ({a.sistema})" for a in sensiveis)
    mensagem = f"{pedido.gestor.nome}, gestor(a) do time {pedido.time}, aprova os acessos sensíveis de {pedido.pessoa}: {acessos_txt}?"
    yield RequestInput(
        message=mensagem,
        payload={
            "tipo": "aprovacao",
            "mensagem": mensagem,
            "gestor": pedido.gestor.model_dump(),
            "acessos_sensiveis": [a.chave for a in sensiveis],
        },
    )


@node(retry_config=RETENTATIVA_NO)
async def prov_sensiveis(ctx: Context, node_input: Any) -> dict:
    """Cria os sensíveis SÓ se o gestor aprovou; recusa termina o ramo sem eles e sem erro.

    A lista vem de novo da política (não da resposta), e os clientes são os
    mesmos idempotentes dos outros ramos.
    """
    aprovado = node_input.get("aprovado") if isinstance(node_input, dict) else None
    if aprovado is None:
        return {"sistema": "sensiveis", "decisao": None, "resultados": []}
    ctx.state["decisao_gestor"] = "aprovado" if aprovado is True else "recusado"
    pedido_gestor = ctx.state["pedido"].get("gestor")
    auditoria.registrar(
        ctx.session.id,
        "decisao_gestor",
        {"decisao": ctx.state["decisao_gestor"], "gestor": pedido_gestor},
        chave="decisao_gestor",
    )
    if aprovado is not True:
        return {"sistema": "sensiveis", "decisao": "recusado", "resultados": []}

    pedido = PedidoValidado.model_validate(ctx.state["pedido"])
    assert pedido.time and pedido.nivel
    sensiveis = [a for a in calcular_acessos(pedido.time, pedido.nivel, pedido.email) if a.sensivel]
    resultados = []
    async with ClienteNimbus(observador=auditoria.observador_de(ctx.session.id)) as cliente:
        grupos = [operacoes.provisionar(cliente, s, sensiveis, pedido.email, ctx.session.id) for s in SISTEMAS]
        for lista in await asyncio.gather(*grupos):
            resultados.extend(lista)
    ctx.state["criados_sensiveis"] = [_chave(r) for r in resultados]
    return {"sistema": "sensiveis", "decisao": "aprovado", "resultados": [r.model_dump() for r in resultados]}


@node
def concluir_admissao(ctx: Context, node_input: dict) -> dict:
    criados = [
        f"{r['sistema']}:{r['recurso']}"
        for saida in node_input.values()
        if isinstance(saida, dict)
        for r in saida.get("resultados", [])
    ]
    ctx.state["concluido"] = True
    return {
        "pedido": ctx.state["pedido"],
        "decisao_gestor": ctx.state.get("decisao_gestor"),
        "criados": criados,
        "revogados": [],
    }


# ---------------------------------------------------------------------------
# Desligamento: revogação paralela nos quatro sistemas
# ---------------------------------------------------------------------------


@node
def planejar_revogacao(node_input: dict) -> dict:
    return {"pedido": node_input}


def _no_revogar(sistema: str):
    async def revogar(ctx: Context, node_input: dict) -> dict:
        pedido = PedidoValidado.model_validate(node_input["pedido"])
        async with ClienteNimbus(observador=auditoria.observador_de(ctx.session.id)) as cliente:
            resultados = await operacoes.revogar(cliente, sistema, pedido.email)
        ctx.state[f"revogados_{sistema}"] = [_chave(r) for r in resultados]
        return {"sistema": sistema, "resultados": [r.model_dump() for r in resultados]}

    return node(revogar, name=f"rev_{sistema}", retry_config=RETENTATIVA_NO)


@node
def concluir_desligamento(ctx: Context, node_input: dict) -> dict:
    revogados = [
        f"{r['sistema']}:{r['recurso']}"
        for saida in node_input.values()
        if isinstance(saida, dict)
        for r in saida.get("resultados", [])
    ]
    ctx.state["concluido"] = True
    return {"pedido": ctx.state["pedido"], "criados": [], "revogados": revogados}


# ---------------------------------------------------------------------------
# Montagem do grafo
# ---------------------------------------------------------------------------


def criar_workflow() -> Workflow:
    extrair = criar_agente_extrator("extrair")
    provisionamentos = tuple(_no_provisionar(s) for s in SISTEMAS)
    revogacoes = tuple(_no_revogar(s) for s in SISTEMAS)
    juntar_admissao = JoinNode(name="juntar_admissao")
    return Workflow(
        name="esteira_de_acessos",
        edges=[
            (START, preparar, extrair, validar_pedido),
            (
                validar_pedido,
                {
                    "faltante": perguntar_rh,
                    "admissao": calcular_acessos_pedido,
                    "desligamento": planejar_revogacao,
                },
            ),
            (perguntar_rh, preparar),
            # Cinco ramos paralelos: quatro sistemas (não sensíveis) + aprovação do gestor.
            (calcular_acessos_pedido, provisionamentos, juntar_admissao),
            (calcular_acessos_pedido, aprovacao_gestor, prov_sensiveis, juntar_admissao),
            (juntar_admissao, concluir_admissao),
            (planejar_revogacao, revogacoes, JoinNode(name="juntar_desligamento"), concluir_desligamento),
        ],
    )
