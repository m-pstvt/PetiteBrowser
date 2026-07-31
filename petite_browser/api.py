"""FastAPI entrypoint for the first Petite Browser v1 endpoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .browser import Viewport
from .sessions import SessionExpiredError, SessionService


class ViewportInput(BaseModel):
    width: int = 1440
    height: int = 1800


class CreateSessionInput(BaseModel):
    url: str = Field(min_length=1)
    mode: str = "outline"
    viewport: ViewportInput | None = None


class SectionQueryInput(BaseModel):
    ids: list[str] = Field(min_length=1)


def outline_markdown(result: dict) -> str:
    """Format the compact API outline used by terminal clients."""
    lines = [f"# {result['title']}"]
    for section in result["sections"]:
        lines.extend(("", f"## {section['label']}"))
        if section.get("summary"):
            lines.append(section["summary"])
    if result["actions"]:
        lines.extend(("", "## Actions"))
        lines.extend(f"- {action['label']} [{action['id']}]" for action in result["actions"])
    return "\n".join(lines) + "\n"


def visible_markdown(result: dict) -> str:
    """Use OCR-backed compact output when available, otherwise the safe outline."""
    if content := result.get("content"):
        return f"# {result['title']}\n\n{content}"
    return outline_markdown(result)


def session_headers(result: dict) -> dict[str, str]:
    return {
        "X-Session-Id": result["session_id"],
        "X-Page-Id": result["page_id"],
        "X-Session-Expires-At": result["expires_at"],
    }


def normal_response(result: dict) -> dict:
    """Return outline metadata without the raw Markdown backing store."""
    return {key: value for key, value in result.items() if key != "markdown"}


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
                return result if payload.mode == "full" else normal_response(result)
            if payload.mode == "full":
                return PlainTextResponse(result["markdown"], media_type="text/markdown", status_code=201, headers=session_headers(result))
            return PlainTextResponse(visible_markdown(result), media_type="text/markdown", status_code=201, headers=session_headers(result))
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

    @app.post("/v1/pages/{page_id}/links/{link_id}/follow")
    async def follow_link(page_id: str, link_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            result = await request.app.state.session_service.follow(x_session_id, page_id, link_id)
            if "application/json" in request.headers.get("accept", ""):
                return normal_response(result)
            return PlainTextResponse(visible_markdown(result), media_type="text/markdown", headers=session_headers(result))
        except SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="UNKNOWN_ELEMENT_ID") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail={"error": {"code": "UPSTREAM_UNAVAILABLE", "message": str(error), "retryable": True}},
            ) from error

    @app.post("/v1/pages/{page_id}/sections")
    async def query_sections(page_id: str, payload: SectionQueryInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            sections = await request.app.state.session_service.section_text(x_session_id, page_id, payload.ids)
            if "application/json" in request.headers.get("accept", ""):
                return {"sections": sections}
            markdown = "\n\n".join(f"## {section['label']} [{section['id']}]\n\n{section['markdown']}" for section in sections)
            return PlainTextResponse(markdown + "\n", media_type="text/markdown")
        except SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="UNKNOWN_ELEMENT_ID") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail={"error": {"code": "UPSTREAM_UNAVAILABLE", "message": str(error), "retryable": True}}) from error

    @app.post("/v1/pages/{page_id}/controls/{control_id}/expand")
    async def expand_control(page_id: str, control_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            result = await request.app.state.session_service.expand(x_session_id, page_id, control_id)
            if "application/json" in request.headers.get("accept", ""):
                return normal_response(result)
            return PlainTextResponse(visible_markdown(result), media_type="text/markdown", headers=session_headers(result))
        except SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="UNKNOWN_ELEMENT_ID") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail={"error": {"code": "UPSTREAM_UNAVAILABLE", "message": str(error), "retryable": True}}) from error

    @app.post("/v1/pages/{page_id}/controls/{control_id}/select")
    async def select_tab(page_id: str, control_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            result = await request.app.state.session_service.select_tab(x_session_id, page_id, control_id)
            if "application/json" in request.headers.get("accept", ""):
                return normal_response(result)
            return PlainTextResponse(visible_markdown(result), media_type="text/markdown", headers=session_headers(result))
        except SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="SESSION_EXPIRED") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="UNKNOWN_ELEMENT_ID") from error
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
