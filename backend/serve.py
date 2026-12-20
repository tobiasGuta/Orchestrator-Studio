"""Launch Studio using the local server configuration."""

import uvicorn

from .main import app, cfg

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=cfg.server.port, proxy_headers=False)
