"""Inicia uma cópia independente do simulador com configuração local opcional."""
import os
from pathlib import Path

from dotenv import load_dotenv


def main():
    here = Path(__file__).resolve().parent
    os.chdir(here)
    load_dotenv(here / ".env", override=False)
    os.environ["PAPER_EXECUTION_REQUIRED"] = "1"
    os.environ.setdefault("PERSISTENCE_MODE", "local")
    os.environ.setdefault("TRADING_ENABLED", "0")
    os.environ.setdefault("PORT", "10000")
    if os.environ["PERSISTENCE_MODE"] == "local":
        for key in ("DATABASE_URL", "GITHUB_TOKEN", "GITHUB_REPO"):
            os.environ.pop(key, None)
    from bot import run
    print("Somente simulação. Painel local em http://127.0.0.1:" + os.environ["PORT"])
    run()


if __name__ == "__main__":
    main()
