"""FastAPI entrypoint for the first Petite Browser v1 endpoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from .browser import Viewport
from .sessions import SessionExpiredError, SessionService
from .v2_service import V2ConfirmationRequiredError, V2SearchUnavailableError, V2SessionExpiredError, V2SessionService, V2_SESSION_TTL


class ViewportInput(BaseModel):
    width: int = 1440
    height: int = 1800


class CreateSessionInput(BaseModel):
    url: str = Field(min_length=1)
    mode: str = "outline"
    viewport: ViewportInput | None = None


class SectionQueryInput(BaseModel):
    ids: list[str] = Field(min_length=1)


class FormPatchInput(BaseModel):
    values: dict[str, object]


class FormSubmitInput(BaseModel):
    submit_action_id: str
    confirm: bool = False


class ItemQueryInput(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=20)


class ResolveQueryInput(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=20)


class SiteSearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=300)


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
    v2_service = V2SessionService()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.session_service = service
        app.state.v2_session_service = v2_service
        yield
        await service.close_all()
        await v2_service.close_all()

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

    def v2_headers(session) -> dict[str, str]:
        return {
            "X-Session-Id": session.id,
            "X-Page-Id": session.page.id,
            "X-Page-Revision": str(session.revision),
            "X-Session-Expires-At": (session.last_activity_at + V2_SESSION_TTL).isoformat(),
        }

    @app.post("/v2/sessions", response_class=PlainTextResponse, status_code=201)
    async def v2_create_session(payload: CreateSessionInput, request: Request):
        try:
            viewport = Viewport(**payload.viewport.model_dump()) if payload.viewport else None
            session, markdown = await request.app.state.v2_session_service.create(url=payload.url, viewport=viewport)
            return PlainTextResponse(markdown, media_type="text/markdown", status_code=201, headers=v2_headers(session))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail="[error:UPSTREAM_UNAVAILABLE]") from error

    @app.get("/v2/pages/{page_id}", response_class=PlainTextResponse)
    async def v2_get_page(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            return PlainTextResponse(request.app.state.v2_session_service._markdown(session), media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/source")
    async def v2_diagnostic_source(page_id: str, request: Request, format: str = "md", x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            content, media_type = await request.app.state.v2_session_service.diagnostic_source(
                x_session_id, page_id, format=format.casefold()
            )
            return Response(content=content, media_type=media_type, headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_SOURCE_FORMAT]") from error

    @app.get("/v2/pages/{page_id}/hierarchy", response_class=PlainTextResponse)
    async def v2_hierarchy(page_id: str, request: Request, viewport_only: bool = False, max_nodes: int = 2000, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.hierarchy(x_session_id, page_id, viewport_only=viewport_only, max_nodes=max_nodes)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/geometry", response_class=PlainTextResponse)
    async def v2_geometry(page_id: str, request: Request, viewport_only: bool = False, max_nodes: int = 2000, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.geometry(x_session_id, page_id, viewport_only=viewport_only, max_nodes=max_nodes)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/patterns", response_class=PlainTextResponse)
    async def v2_patterns(page_id: str, request: Request, viewport_only: bool = False, max_nodes: int = 2000, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.patterns(x_session_id, page_id, viewport_only=viewport_only, max_nodes=max_nodes)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/projection", response_class=PlainTextResponse)
    async def v2_projection(page_id: str, request: Request, max_items: int = 12, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.projection(x_session_id, page_id, max_items=max(1, min(max_items, 50)))
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/navigation/{navigation_id}", response_class=PlainTextResponse)
    async def v2_navigation(page_id: str, navigation_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.navigation(x_session_id, page_id, navigation_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v2/pages/{page_id}/expand/{handle_id}", response_class=PlainTextResponse)
    async def v2_expand(page_id: str, handle_id: str, request: Request, offset: int = 0, limit: int = 10, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.expand(x_session_id, page_id, handle_id, offset=offset, limit=limit)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v2/pages/{page_id}/items", response_class=PlainTextResponse)
    async def v2_items(page_id: str, payload: ItemQueryInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.items(x_session_id, page_id, payload.ids)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_ITEM_REQUEST]") from error

    @app.get("/v2/pages/{page_id}/text/{text_id}", response_class=PlainTextResponse)
    async def v2_text(page_id: str, text_id: str, request: Request, start_word: int = 0, word_count: int = 100, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.text_range(x_session_id, page_id, text_id, start_word=start_word, word_count=word_count)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v2/pages/{page_id}/resolve", response_class=PlainTextResponse)
    async def v2_resolve(page_id: str, payload: ResolveQueryInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.resolve(x_session_id, page_id, payload.ids)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_RESOLVE_REQUEST]") from error

    @app.post("/v2/pages/{page_id}/search/{search_id}", response_class=PlainTextResponse)
    async def v2_site_search(page_id: str, search_id: str, payload: SiteSearchInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v2_session_service.site_search(
                x_session_id, page_id, search_id, payload.query
            )
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except V2SearchUnavailableError as error:
            code = str(error.args[0]) if error.args else "SEARCH_UNAVAILABLE"
            status = 502 if code == "SEARCH_NO_RESULT_CHANGE" else 409
            raise HTTPException(status_code=status, detail=f"[error:{code}]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_SEARCH_QUERY]") from error

    @app.get("/v2/pages/{page_id}/search", response_class=PlainTextResponse)
    async def v2_text_search(page_id: str, query: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.text_search(x_session_id, page_id, query)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_SEARCH_QUERY]") from error

    @app.get("/v2/pages/{page_id}/media/{media_id}", response_class=PlainTextResponse)
    async def v2_media(page_id: str, media_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.media_detail(x_session_id, page_id, media_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v2/pages/{page_id}/controls/{control_id}/expand", response_class=PlainTextResponse)
    async def v2_expand_control(page_id: str, control_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v2_session_service.expand_control(x_session_id, page_id, control_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:UNAVAILABLE_ACTION]") from error

    @app.get("/v2/pages/{page_id}/forms/{form_id}", response_class=PlainTextResponse)
    async def v2_form(page_id: str, form_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.form_detail(x_session_id, page_id, form_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.patch("/v2/pages/{page_id}/forms/{form_id}", response_class=PlainTextResponse)
    async def v2_patch_form(page_id: str, form_id: str, payload: FormPatchInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.patch_form(x_session_id, page_id, form_id, payload.values)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v2/pages/{page_id}/forms/{form_id}/submit", response_class=PlainTextResponse)
    async def v2_submit_form(page_id: str, form_id: str, payload: FormSubmitInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v2_session_service.submit_form(x_session_id, page_id, form_id, payload.submit_action_id, confirm=payload.confirm)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2ConfirmationRequiredError as error:
            raise HTTPException(status_code=409, detail="[error:CONFIRMATION_REQUIRED]") from error
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v2/pages/{page_id}/links/{link_id}/follow", response_class=PlainTextResponse)
    async def v2_follow(page_id: str, link_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v2_session_service.follow(x_session_id, page_id, link_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.delete("/v2/sessions/{session_id}", response_class=PlainTextResponse)
    async def v2_delete(session_id: str, request: Request):
        await request.app.state.v2_session_service.delete(session_id)
        return PlainTextResponse(f"[session:{session_id}] closed\n", media_type="text/markdown")

    return app


app = create_app()
