"""FastAPI entrypoint for the first Petite Browser v1 endpoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .browser import Viewport
from .sessions import SessionService


class ViewportInput(BaseModel):
    width: int = 1440
    height: int = 900


class CreateSessionInput(BaseModel):
    url: str = Field(min_length=1)
    mode: str = "outline"
    viewport: ViewportInput | None = None


def create_app(service: SessionService | None = None) -> FastAPI:
    service = service or SessionService()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.session_service = service
        yield
        await service.close_all()

    app = FastAPI(title="Petite Browser", version="0.1.0", lifespan=lifespan)

    @app.post("/v1/sessions", status_code=201)
    async def create_session(payload: CreateSessionInput, request: Request):
        if payload.mode not in {"outline", "full"}:
            raise HTTPException(status_code=422, detail="mode must be outline or full")
        try:
            viewport = Viewport(**payload.viewport.model_dump()) if payload.viewport else None
            result = await request.app.state.session_service.create(url=payload.url, viewport=viewport)
            if "application/json" in request.headers.get("accept", ""):
                return result
            if payload.mode == "full":
                return PlainTextResponse(result["markdown"], media_type="text/markdown", status_code=201, headers={"X-Session-Id": result["session_id"], "X-Page-Id": result["page_id"], "X-Session-Expires-At": result["expires_at"]})
            lines = [f"# {result['title']}"]
            for section in result["sections"]:
                lines.extend(("", f"## {section['label']}"))
                if section.get("summary"):
                    lines.append(section["summary"])
            if result["actions"]:
                lines.extend(("", "## Actions"))
                lines.extend(f"- {action['label']} [{action['id']}]" for action in result["actions"])
            return PlainTextResponse("\n".join(lines) + "\n", media_type="text/markdown", status_code=201, headers={"X-Session-Id": result["session_id"], "X-Page-Id": result["page_id"], "X-Session-Expires-At": result["expires_at"]})
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail={"error": {"code": "UPSTREAM_UNAVAILABLE", "message": str(error), "retryable": True}},
            ) from error

    @app.get("/v1/pages/{page_id}/ocr", response_class=PlainTextResponse)
    async def page_ocr(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            first, second = await request.app.state.session_service.ocr_samples(x_session_id, page_id)
            return "--- viewport 1 ---\n" + first + "\n\n--- viewport 2 ---\n" + second + "\n"
        except KeyError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail={"error": {"code": "UPSTREAM_UNAVAILABLE", "message": str(error), "retryable": True}}) from error

    @app.get("/v1/pages/{page_id}/controls")
    async def page_controls(page_id: str, request: Request, q: str, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            return {"items": await request.app.state.session_service.controls(x_session_id, page_id, q)}
        except KeyError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/v1/pages/{page_id}/cai", response_class=PlainTextResponse)
    async def page_cai(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            record = await request.app.state.session_service.get(x_session_id)
            if record.page.id != page_id:
                raise ValueError("page is not current for this session")
            return record.page.markdown
        except KeyError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return app


app = create_app()
