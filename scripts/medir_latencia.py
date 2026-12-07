"""Mede a latência e a qualidade de extração de modelos Gemini.

Uso: uv run python scripts/medir_latencia.py gemini-2.5-flash gemini-2.5-flash-lite ...
Cada modelo recebe as frases do fluxo do avaliador e devolve JSON estruturado.
"""

import sys
import time

from google import genai
from google.genai import types
from pydantic import BaseModel

import esteira.config  # noqa: F401  (carrega o .env)


class Extracao(BaseModel):
    tipo: str | None
    pessoa: str | None
    time: str | None
    cargo: str | None
    nivel: str | None


FRASES = [
    "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03.",
    "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem.",
    "Desligamento do Marcos Vieira, último dia 30/04.",
]

INSTRUCAO = (
    "Extraia do pedido do RH: tipo (admissao ou desligamento), pessoa (nome completo), "
    "time (pagamentos, risco, plataforma, dados), cargo (engenheiro-de-software, "
    "engenheiro-de-dados, analista-de-produto) e nivel (junior, pleno, senior). "
    "Use null para o que não foi dito."
)


def main() -> None:
    modelos = sys.argv[1:] or ["gemini-2.5-flash"]
    cliente = genai.Client()
    for modelo in modelos:
        print(f"== {modelo}")
        for frase in FRASES:
            inicio = time.perf_counter()
            try:
                resposta = cliente.models.generate_content(
                    model=modelo,
                    contents=frase,
                    config=types.GenerateContentConfig(
                        system_instruction=INSTRUCAO,
                        response_mime_type="application/json",
                        response_schema=Extracao,
                    ),
                )
                saida = resposta.text
            except Exception as erro:  # noqa: BLE001 - script de diagnóstico
                saida = f"ERRO: {erro}"
            print(f"  {time.perf_counter() - inicio:5.1f}s  {saida}")


if __name__ == "__main__":
    main()
