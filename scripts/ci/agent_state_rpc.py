"""One construction of an Agent State ``agent_api`` RPC request (URL, headers, profile), shared by the callers."""
from __future__ import annotations

import json
from typing import Mapping
import urllib.request


def rpc_request(url: str, key: str, function: str, params: Mapping[str, object], *, bearer: bool = False,
                sort_keys: bool = False) -> urllib.request.Request:
    """POST ``params`` to ``<url>/rest/v1/rpc/<function>`` in the ``agent_api`` profile with the secret key."""
    data = json.dumps(dict(params), sort_keys=sort_keys, separators=(",", ":")).encode("utf-8")
    headers = {"apikey": key, "Content-Type": "application/json",
               "Content-Profile": "agent_api", "Accept-Profile": "agent_api"}
    if bearer:
        headers["Authorization"] = "Bearer " + key
    return urllib.request.Request(url.rstrip("/") + "/rest/v1/rpc/" + function, data=data, method="POST", headers=headers)
