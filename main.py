from fastapi import FastAPI

from backend.api.ai import router

app = FastAPI(title="安全监管")
app.include_router(router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=18080)
