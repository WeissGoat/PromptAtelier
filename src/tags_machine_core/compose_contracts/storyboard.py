import json
import os
from pathlib import Path
from urllib.parse import urlencode, urlsplit


def _storyboard_base(base: str) -> str:
    configured = os.environ.get("PROMPTATELIER_FRONTEND_URL")
    if configured:
        return configured.rstrip("/")
    base = base.rstrip("/")
    url = urlsplit(base)
    if url.hostname in {"localhost", "127.0.0.1"}:
        try:
            state = json.loads(Path("runtime/dev_web.json").read_text(encoding="utf-8"))
            if url.port == int(state["backend_port"]):
                return f"{url.scheme}://{url.hostname}:{int(state['frontend_port'])}"
        except (OSError, KeyError, ValueError, TypeError):
            pass
    return base


def storyboard_url(base: str, contract_id: str, frame: str) -> str:
    query = urlencode({"contract": contract_id, "view": "board", "frame": frame})
    return f"{_storyboard_base(base)}/#/agent?{query}"
