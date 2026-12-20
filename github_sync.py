"""
GITHUB SYNC - WEATHER QUANT

Reads GitHub credentials at call time so Railway-injected environment
variables are available after process start.
"""

# Deploy marker: sync guard active.

import logging
import os
import json
import base64
import requests
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

BANKROLL_FILE = "bankroll.json"
_API = "https://api.github.com"


_DEPLOY_BRANCHES = {"main", "master"}
_DATA_BRANCH_FALLBACK = "data-backup"
_BRANCH_WARNED = False


def _safe_branch(branch: str) -> str:
    global _BRANCH_WARNED
    branch = (branch or "").strip() or _DATA_BRANCH_FALLBACK
    if branch.lower() in _DEPLOY_BRANCHES:
        if not _BRANCH_WARNED:
            logger.error(
                "GITHUB_BRANCH=%s e uma branch de DEPLOY: cada backup do "
                "bankroll dispararia um redeploy e mataria o processo no meio "
                "do ciclo. Usando '%s'. Corrija a variavel no painel do Render.",
                branch, _DATA_BRANCH_FALLBACK,
            )
            _BRANCH_WARNED = True
        return _DATA_BRANCH_FALLBACK
    return branch


def _get_config():
    """Read config from the environment on each call."""
    return {
        "token": os.environ.get("GITHUB_TOKEN", "").strip(),
        "repo": os.environ.get("GITHUB_REPO", "").strip(),
        "branch": _safe_branch(os.environ.get("GITHUB_BRANCH", _DATA_BRANCH_FALLBACK)),
    }


def _headers(token):
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json",
    }


def _configurado():
    cfg = _get_config()
    return bool(cfg["token"] and cfg["repo"])


def _get_remote_file(token, repo, branch, path):
    url = f"{_API}/repos/{repo}/contents/{path}"
    try:
        r = requests.get(
            url,
            headers=_headers(token),
            params={"ref": branch},
            timeout=10,
        )
        if r.status_code == 200:
            payload = r.json()
            sha = payload.get("sha")
            if not sha:
                return None
            if payload.get("encoding") == "none":
                # Acima de 1 MB, Contents não devolve o corpo. Usar o blob
                # imutável deste SHA, mesmo se a branch mudar entre leituras.
                if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
                    return None
                blob = requests.get(
                    f"{_API}/repos/{repo}/git/blobs/{sha}",
                    headers={**_headers(token), "Accept": "application/vnd.github.raw+json"},
                    timeout=15,
                )
                blob.raise_for_status()
                content = blob.content.decode("utf-8")
            else:
                content = base64.b64decode(payload["content"]).decode("utf-8")
            return sha, content
    except Exception:
        pass
    return None


def _get_sha_atual(token, repo, branch):
    """Get the current bankroll.json blob SHA."""
    remote = _get_remote_file(token, repo, branch, BANKROLL_FILE)
    if remote:
        return remote[0]
    return None


def load_bankroll_backup():
    """Load bankroll.json from the configured GitHub backup branch."""
    cfg = _get_config()
    if not cfg["token"] or not cfg["repo"]:
        return None
    remote = _get_remote_file(cfg["token"], cfg["repo"], cfg["branch"], BANKROLL_FILE)
    if not remote:
        return None
    try:
        return json.loads(remote[1])
    except Exception as exc:
        logger.warning(f"[github] bankroll remoto ilegivel: {exc}")
        return None


def _seq(data):
    try:
        return int((data or {}).get("seq", 0))
    except Exception:
        return 0


def commit_bankroll(bankroll_data):
    """
    Commit bankroll.json to GitHub.
    Returns True if saved or already up to date, False on failure.
    """
    cfg = _get_config()
    if not cfg["token"] or not cfg["repo"]:
        return False

    token = cfg["token"]
    repo = cfg["repo"]
    branch = cfg["branch"]

    try:
        conteudo = json.dumps(bankroll_data, indent=4, ensure_ascii=False)
        conteudo_b64 = base64.b64encode(conteudo.encode()).decode()

        saldo = bankroll_data.get("balance", 0)
        abertos = len([
            t for t in bankroll_data.get("history", [])
            if t.get("result") == "OPEN"
        ])
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        payload = {
            "message": f"bankroll: ${saldo:.2f} | {abertos} abertos | {ts}",
            "content": conteudo_b64,
            "branch": branch,
        }

        for tentativa in range(2):
            remote = _get_remote_file(token, repo, branch, BANKROLL_FILE)
            if remote:
                sha, remote_content = remote
                remote_data = json.loads(remote_content)
                if not isinstance(remote_data, dict) or not isinstance(remote_data.get("history"), list):
                    logger.error("[github] versão remota inválida, escrita cancelada")
                    return False
                if remote_data == bankroll_data:
                    return True
                if _seq(remote_data) >= _seq(bankroll_data):
                    logger.error("[github] conflito de versão, escrita cancelada")
                    return False
                payload["sha"] = sha
            else:
                logger.error("[github] versão remota não confirmada, escrita cancelada")
                return False

            r = requests.put(
                f"{_API}/repos/{repo}/contents/{BANKROLL_FILE}",
                headers=_headers(token),
                json=payload,
                timeout=15,
            )

            if r.status_code in (200, 201):
                logger.info(f"[github] bankroll salvo: ${saldo:.2f} (branch={branch})")
                return True

            if r.status_code == 409 and tentativa == 0:
                logger.info("[github] conflito de SHA, tentando novamente...")
                continue

            logger.warning(f"[github] erro {r.status_code}: {r.text[:200]}")
            return False

    except Exception as e:
        logger.warning(f"[github] excecao: {e}")
        return False


def commit_validacao(validacao_data):
    """Commit validacao.json to GitHub."""
    cfg = _get_config()
    if not cfg["token"] or not cfg["repo"]:
        return False

    token = cfg["token"]
    repo = cfg["repo"]
    branch = cfg["branch"]

    try:
        conteudo = json.dumps(validacao_data, indent=2, ensure_ascii=False)
        conteudo_b64 = base64.b64encode(conteudo.encode()).decode()

        remote = _get_remote_file(token, repo, branch, "validacao.json")
        sha = remote[0] if remote else None
        n = len(validacao_data.get("previsoes", []))

        payload = {
            "message": f"validacao: {n} previsoes",
            "content": conteudo_b64,
            "branch": branch,
        }
        if sha:
            payload["sha"] = sha

        r2 = requests.put(
            f"{_API}/repos/{repo}/contents/validacao.json",
            headers=_headers(token),
            json=payload,
            timeout=15,
        )
        return r2.status_code in (200, 201)

    except Exception as e:
        logger.warning(f"[github] validacao erro: {e}")
        return False
