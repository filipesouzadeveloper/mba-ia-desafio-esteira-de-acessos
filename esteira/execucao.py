"""Execução personalizada do workflow: Runner + App do ADK, sessões persistentes.

Cada pedido é uma sessão do ADK (`pedido_id` = id da sessão), guardada em
SQLite pelo `DatabaseSessionService`. Abrir um pedido roda o workflow até ele
concluir ou pausar num `RequestInput`; responder uma pendência envia ao Runner
um `FunctionResponse` com o id da pausa (o `interrupt_id`), e o ADK retoma o
workflow a partir dos eventos salvos. Como tudo está no banco, a retomada
funciona mesmo depois de reiniciar a API (Garantia 2).
"""

import asyncio
import logging
import uuid
from typing import Any

from google.adk.apps import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService, Session
from google.genai import types

from esteira import auditoria, config, repositorio
from esteira.workflow import SISTEMAS, criar_workflow

logger = logging.getLogger("esteira.execucao")

NOME_APP = "esteira"
USUARIO = "rh"
NOME_PAUSA = "adk_request_input"


class PedidoNaoEncontrado(LookupError):
    pass


class PendenciaInexistente(LookupError):
    pass


class RespostaInvalida(ValueError):
    pass


class Esteira:
    def __init__(self, plugins: list[Any] | None = None) -> None:
        config.PASTA_VAR.mkdir(parents=True, exist_ok=True)
        repositorio.iniciar()
        auditoria.iniciar()
        self.sessoes = DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{config.CAMINHO_SESSOES.as_posix()}")
        self.app = App(
            name=NOME_APP,
            root_agent=criar_workflow(),
            plugins=plugins if plugins is not None else [auditoria.AuditoriaPlugin()],
            resumability_config=ResumabilityConfig(is_resumable=True),
        )
        self.runner = Runner(app=self.app, session_service=self.sessoes)
        # O avaliador abre um pedido por vez; a trava evita corrida entre duas respostas simultâneas.
        self._trava = asyncio.Lock()

    async def fechar(self) -> None:
        await self.runner.close()

    # -- operações da API ---------------------------------------------------

    async def abrir(self, texto: str) -> dict[str, Any]:
        pedido_id = uuid.uuid4().hex
        async with self._trava:
            await self.sessoes.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
            repositorio.criar(pedido_id, texto)
            auditoria.registrar(pedido_id, "pedido_recebido", {"texto": texto})
            mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
            await self._rodar(pedido_id, mensagem)
        return self.consultar(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
        async with self._trava:
            atual = repositorio.obter(pedido_id)
            if atual is None:
                raise PedidoNaoEncontrado(pedido_id)
            pendencia = atual["pendencia"]
            if pendencia is None or pendencia["id"] != pendencia_id:
                raise PendenciaInexistente(pendencia_id)
            valor = _validar_resposta(pendencia["tipo"], resposta)
            if not repositorio.fechar_pendencia(pedido_id, pendencia_id):
                raise PendenciaInexistente(pendencia_id)
            etapa = "resposta_gestor" if pendencia["tipo"] == "aprovacao" else "resposta_rh"
            auditoria.registrar(
                pedido_id, etapa, {"pendencia_id": pendencia_id, "pergunta": pendencia.get("mensagem"), "resposta": valor}
            )
            mensagem = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=pendencia_id, name=NOME_PAUSA, response={"result": valor}
                        )
                    )
                ],
            )
            await self._rodar(pedido_id, mensagem)
        return self.consultar(pedido_id)

    def consultar(self, pedido_id: str) -> dict[str, Any]:
        atual = repositorio.obter(pedido_id)
        if atual is None:
            raise PedidoNaoEncontrado(pedido_id)
        return atual

    # -- execução -----------------------------------------------------------

    async def _rodar(self, pedido_id: str, mensagem: types.Content) -> None:
        """Roda o workflow até concluir ou pausar e grava o retrato do pedido."""
        falhou = False
        try:
            async for evento in self.runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
                if evento.error_code:
                    logger.warning("pedido %s: evento de erro %s: %s", pedido_id, evento.error_code, evento.error_message)
        except Exception:
            logger.exception("pedido %s: o workflow falhou", pedido_id)
            falhou = True
        sessao = await self.sessoes.get_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        assert sessao is not None
        self._gravar_retrato(pedido_id, sessao, falhou)
        atual = repositorio.obter(pedido_id) or {}
        auditoria.registrar(
            pedido_id,
            "situacao",
            {"situacao": atual.get("situacao"), "pendencia": atual.get("pendencia"), "acessos": atual.get("acessos")},
        )

    def _gravar_retrato(self, pedido_id: str, sessao: Session, falhou: bool) -> None:
        estado = sessao.state
        pendencia = _pendencia_aberta(sessao)
        if estado.get("concluido"):
            situacao, pendencia = "concluido", None
        elif pendencia is not None and not falhou:
            situacao = "aguardando_resposta"
        else:
            situacao, pendencia = "falhou", None
        if estado.get("pedido"):
            pedido = _pedido_contrato(estado["pedido"])
        elif estado.get("pedido_extraido"):
            pedido = {k: v for k, v in estado["pedido_extraido"].items() if v is not None} or None
        else:
            pedido = None
        acessos = {
            "criados": [a for s in (*SISTEMAS, "sensiveis") for a in estado.get(f"criados_{s}", [])],
            "revogados": [a for s in SISTEMAS for a in estado.get(f"revogados_{s}", [])],
        }
        repositorio.atualizar(pedido_id, situacao=situacao, pendencia=pendencia, pedido=pedido, acessos=acessos)


def _pedido_contrato(pedido: dict[str, Any]) -> dict[str, Any]:
    dados = {"tipo": pedido["tipo"], "pessoa": pedido["pessoa"]}
    if pedido["tipo"] == "admissao":
        dados |= {"time": pedido["time"], "cargo": pedido["cargo"], "nivel": pedido["nivel"]}
    return dados


def _pendencia_aberta(sessao: Session) -> dict[str, Any] | None:
    """Acha, nos eventos da sessão, a pausa (`adk_request_input`) que ainda não foi respondida."""
    respondidas = {
        resposta.id
        for evento in sessao.events
        for resposta in evento.get_function_responses() or []
        if resposta.id
    }
    abertas: dict[str, dict[str, Any]] = {}
    for evento in sessao.events:
        for chamada in evento.get_function_calls() or []:
            if chamada.name == NOME_PAUSA and chamada.id and chamada.id not in respondidas:
                abertas[chamada.id] = chamada.args or {}
    if not abertas:
        return None
    interrupt_id, args = next(iter(abertas.items()))
    payload = dict(args.get("payload") or {})
    pendencia: dict[str, Any] = {
        "id": interrupt_id,
        "tipo": payload.pop("tipo", "dado_faltante"),
        "mensagem": payload.pop("mensagem", None) or args.get("message"),
    }
    pendencia |= payload  # na aprovação: gestor e acessos_sensiveis
    return pendencia


def _validar_resposta(tipo: str, resposta: dict[str, Any]) -> dict[str, Any]:
    if tipo == "aprovacao":
        if not isinstance(resposta.get("aprovado"), bool):
            raise RespostaInvalida('a resposta de aprovação deve ser {"aprovado": true} ou {"aprovado": false}')
        return {"aprovado": resposta["aprovado"]}
    texto = resposta.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise RespostaInvalida('a resposta deve ser {"texto": "..."}')
    return {"texto": texto.strip()}
