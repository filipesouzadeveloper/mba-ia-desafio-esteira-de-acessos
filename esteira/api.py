"""API HTTP da esteira de acessos (contrato do enunciado). Implementada na F6."""

import uvicorn
from fastapi import FastAPI

from esteira import config

app = FastAPI(title="Esteira de acessos da Nimbus")


@app.get("/saude")
async def saude() -> dict[str, str]:
    return {"situacao": "ok"}


def main() -> None:
    uvicorn.run(app, host=config.API_HOST, port=config.API_PORTA)


if __name__ == "__main__":
    main()
