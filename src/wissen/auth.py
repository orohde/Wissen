"""Who the app is and who is asking. The work itself is done in the shared package ``fundament``."""

from __future__ import annotations

from fundament.auth import Auth, User
from fundament.identity import App

APP = App(name="Wissen!", slug="wissen", key_prefix="wis_")

auth = Auth(APP, read_areas=lambda request: [a["name"] for a in request.app.state.index.areas()],
            # POST routes that only read: the MCP endpoint (it keeps reading keys from its writing tools itself)
            # and questions to the archive (a voice assistant asks with a reading key)
            reading_posts=("/api/mcp", "/api/ask"))
current_user, require_admin = auth.current_user, auth.require_admin

__all__ = ["APP", "User", "auth", "current_user", "require_admin"]
