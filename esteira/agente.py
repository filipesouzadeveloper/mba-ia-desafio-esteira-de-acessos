"""Agente que lê o pedido do RH: o ÚNICO ponto não determinístico da esteira.

O `LlmAgent` transforma o texto livre em um `PedidoExtraido` (output schema).
Ele não decide acesso nenhum, não valida nada e não chama sistemas: só lê.
O catálogo válido de times, cargos e níveis vem do diretório (via MCP) e é
colocado na entrada do agente pelo nó `preparar` do workflow; o que o agente
devolve é conferido de novo no diretório, em código, pelo nó `validar`.
"""

from typing import Any, Literal

from google.adk.agents import LlmAgent
from pydantic import BaseModel, Field

from esteira import config


class PedidoExtraido(BaseModel):
    """Pedido estruturado extraído do texto do RH. Campos não ditos ficam nulos."""

    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None, description="admissao ou desligamento; null se o texto não deixa claro"
    )
    pessoa: str | None = Field(default=None, description="nome completo da pessoa, como escrito no texto")
    time: str | None = Field(
        default=None,
        description="id do time no catálogo; se o time citado não está no catálogo, o nome exatamente como escrito",
    )
    cargo: str | None = Field(
        default=None,
        description="id do cargo no catálogo; se o cargo citado não está no catálogo, o nome exatamente como escrito",
    )
    nivel: str | None = Field(default=None, description="junior, pleno ou senior; null se não foi dito")


INSTRUCAO = """Você lê pedidos do RH da Nimbus escritos em português e extrai um pedido estruturado.

Regras:
- tipo: "admissao" para contratação/entrada; "desligamento" para saída/demissão/último dia.
- pessoa: o nome completo da pessoa, exatamente como aparece (com acentos e maiúsculas).
- time, cargo e nivel só importam na admissão; no desligamento devolva null para os três.
- Use o CATÁLOGO da entrada para converter o que foi dito em ids: "time de Risco" -> "risco";
  "engenheira de software" -> "engenheiro-de-software" (ignore gênero e plural);
  "plena"/"pleno" -> "pleno"; "sênior" -> "senior"; "júnior" -> "junior".
- Se o texto citar um time ou cargo que NÃO está no catálogo, devolva o nome exatamente como
  escrito (por exemplo "Jurídico"). Nunca troque por um parecido do catálogo.
- Nunca invente: o que não foi dito fica null. Datas de início/fim não são campos.
- A entrada pode trazer perguntas já feitas ao RH e as respostas. As respostas completam ou
  corrigem o pedido original; a resposta mais recente prevalece.
"""


def criar_agente_extrator(nome: str = "extrair") -> LlmAgent:
    return LlmAgent(
        name=nome,
        model=config.GEMINI_MODEL,
        description="Extrai o pedido estruturado (tipo, pessoa, time, cargo, nível) do texto do RH.",
        instruction=INSTRUCAO,
        output_schema=PedidoExtraido,
        output_key="pedido_extraido",
    )


def montar_entrada(
    texto_original: str,
    historico: list[dict[str, str]],
    times: list[dict[str, Any]],
    cargos: list[dict[str, Any]],
    niveis: list[str],
) -> str:
    """Monta o texto que o agente recebe: catálogo do diretório + pedido + perguntas e respostas."""
    linhas = ["CATÁLOGO (consultado no diretório da Nimbus):"]
    linhas.append("Times: " + "; ".join(f"{t['id']} ({t['nome']})" for t in times))
    linhas.append("Cargos: " + "; ".join(f"{c['id']} ({c['nome']})" for c in cargos))
    linhas.append("Níveis: " + ", ".join(niveis))
    linhas += ["", "PEDIDO DO RH:", texto_original]
    for item in historico:
        linhas += ["", f"PERGUNTA AO RH: {item['pergunta']}", f"RESPOSTA DO RH: {item['resposta']}"]
    return "\n".join(linhas)
