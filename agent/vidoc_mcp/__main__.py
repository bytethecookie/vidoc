import uvicorn

from .server import build_app

if __name__ == "__main__":
    uvicorn.run(build_app(), host="0.0.0.0", port=8002, log_level="warning")
