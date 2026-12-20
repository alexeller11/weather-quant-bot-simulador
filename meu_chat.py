"""Mostra apenas o identificador de uma conversa privada iniciada pelo dono."""
from pathlib import Path

import requests
from dotenv import dotenv_values


def main():
    token = (dotenv_values(Path(__file__).with_name(".env")).get("TELEGRAM_TOKEN") or "").strip()
    if not token:
        raise SystemExit("Preencha TELEGRAM_TOKEN no seu .env local.")
    try:
        resp = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                            params={"timeout": 0}, timeout=12)
        body = resp.json()
        if resp.status_code != 200 or body.get("ok") is not True:
            raise SystemExit("Consulta recusada. Confira o token e pare outras cópias do bot.")
        messages = [event.get("message", {}) for event in body["result"]]
        chats = {m["chat"]["id"] for m in messages if m.get("chat", {}).get("type") == "private"
                 and m.get("text", "").strip() == "/start"}
    except (ValueError, KeyError, TypeError, requests.RequestException):
        raise SystemExit("Consulta indisponível. Confira sua rede e tente mais tarde.") from None
    if len(chats) != 1:
        raise SystemExit("É necessário um único chat privado com /start em um bot dedicado.")
    print("Confira se você iniciou a conversa. Mantenha este número privado.")
    print("CHAT_ID=" + str(chats.pop()))


if __name__ == "__main__":
    main()
