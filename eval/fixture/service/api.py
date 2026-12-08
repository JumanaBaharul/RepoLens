from fastapi import FastAPI

from .shipping import calculate_quote

app = FastAPI()


@app.get("/quote")
def quote(weight: int):
    return {"amount": calculate_quote(weight)}
