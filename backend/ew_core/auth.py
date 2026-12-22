"""Bearer-token authentication with two roles.

Configured entirely by environment: ``EW_OPERATOR_TOKEN`` grants the operator role (every
endpoint) and ``EW_VIEWER_TOKEN`` the viewer role (reads and the state stream only). With
neither set the service is open, as on a developer's machine, and ``/api/health`` says so.
Tokens travel as ``Authorization: Bearer <token>`` on HTTP and as ``?token=`` on the
WebSocket, which browsers cannot give headers. Comparison is constant-time.

This is access control for the console, not a substitute for network isolation of a
fielded node.
"""

from __future__ import annotations

import os
import secrets
from enum import StrEnum

from fastapi import HTTPException, Request, WebSocket

ROLE_HEADER = "X-EW-Role"


class Role(StrEnum):
    OPERATOR = "operator"
    VIEWER = "viewer"


class AuthConfig:
    def __init__(self, operator_token: str | None, viewer_token: str | None) -> None:
        self.operator_token = operator_token or None
        self.viewer_token = viewer_token or None
        if (
            self.operator_token
            and self.viewer_token
            and secrets.compare_digest(self.operator_token, self.viewer_token)
        ):
            raise ValueError("EW_OPERATOR_TOKEN and EW_VIEWER_TOKEN must differ")

    @classmethod
    def from_env(cls) -> AuthConfig:
        return cls(os.environ.get("EW_OPERATOR_TOKEN"), os.environ.get("EW_VIEWER_TOKEN"))

    @property
    def enabled(self) -> bool:
        return bool(self.operator_token or self.viewer_token)

    def role_for(self, token: str | None) -> Role | None:
        """The role a presented token earns; the open configuration makes everyone operator."""
        if not self.enabled:
            return Role.OPERATOR
        if token is None:
            return None
        if self.operator_token and secrets.compare_digest(token, self.operator_token):
            return Role.OPERATOR
        if self.viewer_token and secrets.compare_digest(token, self.viewer_token):
            return Role.VIEWER
        return None


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


def require_role(config: AuthConfig, request: Request, needed: Role) -> Role:
    role = config.role_for(_bearer(request))
    if role is None:
        raise HTTPException(
            status_code=401,
            detail="authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if needed == Role.OPERATOR and role != Role.OPERATOR:
        raise HTTPException(status_code=403, detail="operator role required")
    return role


def websocket_role(config: AuthConfig, ws: WebSocket) -> Role | None:
    token = ws.query_params.get("token")
    if token is None:
        header = ws.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip() or None
    return config.role_for(token)
