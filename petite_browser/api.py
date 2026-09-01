"""FastAPI entrypoint for the V2 browser API."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from .browser import Viewport
from .v2_service import (
    V2ConfirmationRequiredError,
    V2SearchUnavailableError,
    V2SessionExpiredError,
    V2SessionService,
    V2_SESSION_TTL,
)


class ViewportInput(BaseModel):
    width: int = 1440
    height: int = 1800


class CreateSessionInput(BaseModel):
    url: str = Field(min_length=1)
    viewport: ViewportInput | None = None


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


def create_app() -> FastAPI:
    # Keep V2 as a clean subtree-rendering baseline. V3 uses the same
    # browser/session machinery with the bounded PPG enabled.
    v2_service = V2SessionService(graph_enabled=False)
    v3_service = V2SessionService(graph_enabled=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.v2_session_service = v2_service
        app.state.v3_session_service = v3_service
        yield
        await v2_service.close_all()
        await v3_service.close_all()

    app = FastAPI(title="Petite Browser", version="0.2.0", lifespan=lifespan)
    # The optional local dashboard runs on a different port (normally 8090).
    # Keep the browser API usable from that debugger page; deployments can
    # restrict origins with PETITE_CORS_ORIGINS.
    cors_origins = [origin.strip() for origin in os.environ.get("PETITE_CORS_ORIGINS", "*").split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Session-Id", "X-Page-Id", "X-Page-Revision", "X-Session-Expires-At"],
    )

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

    @app.get("/v2/pages/{page_id}/screenshot")
    async def v2_screenshot(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            image = await request.app.state.v2_session_service.screenshot(x_session_id, page_id)
            return Response(content=image, media_type="image/png", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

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

    @app.get("/v2/pages/{page_id}/axtree/search", response_class=PlainTextResponse)
    async def v2_axtree_search(
        page_id: str,
        query: str,
        request: Request,
        role: str = "",
        limit: int = 20,
        x_session_id: str = Header(alias="X-Session-Id"),
    ):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.axtree_search(
                x_session_id, page_id, query, role=role,
                limit=max(1, min(limit, 50)),
            )
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_AX_SEARCH]") from error

    @app.get("/v2/pages/{page_id}/axtree", response_class=PlainTextResponse)
    async def v2_axtree(
        page_id: str,
        request: Request,
        max_nodes: int = 2000,
        include_ignored: bool = False,
        x_session_id: str = Header(alias="X-Session-Id"),
    ):
        try:
            session = await request.app.state.v2_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v2_session_service.axtree(
                x_session_id,
                page_id,
                max_nodes=max(100, min(max_nodes, 10000)),
                include_ignored=include_ignored,
            )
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


    # Experimental V3 façade. It deliberately reuses the V2 Markdown/action
    # protocol so clients can compare engines without learning new handles.
    @app.post("/v3/sessions", response_class=PlainTextResponse, status_code=201)
    async def v3_create_session(payload: CreateSessionInput, request: Request):
        try:
            viewport = Viewport(**payload.viewport.model_dump()) if payload.viewport else None
            session, markdown = await request.app.state.v3_session_service.create(url=payload.url, viewport=viewport)
            return PlainTextResponse(markdown, media_type="text/markdown", status_code=201, headers=v2_headers(session))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail="[error:UPSTREAM_UNAVAILABLE]") from error

    @app.get("/v3/pages/{page_id}", response_class=PlainTextResponse)
    async def v3_get_page(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            return PlainTextResponse(request.app.state.v3_session_service._markdown(session), media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v3/pages/{page_id}/projection", response_class=PlainTextResponse)
    async def v3_projection(page_id: str, request: Request, max_items: int = 12, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.projection(x_session_id, page_id, max_items=max(1, min(max_items, 50)))
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v3/pages/{page_id}/source")
    async def v3_source(page_id: str, request: Request, format: str = "md", x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            content, media_type = await request.app.state.v3_session_service.diagnostic_source(
                x_session_id, page_id, format=format.casefold()
            )
            return Response(content=content, media_type=media_type, headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_SOURCE_FORMAT]") from error

    @app.get("/v3/pages/{page_id}/navigation/{navigation_id}", response_class=PlainTextResponse)
    async def v3_navigation(page_id: str, navigation_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.navigation(x_session_id, page_id, navigation_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.get("/v3/pages/{page_id}/expand/{handle_id}", response_class=PlainTextResponse)
    async def v3_expand(page_id: str, handle_id: str, request: Request, offset: int = 0, limit: int = 10, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.expand(x_session_id, page_id, handle_id, offset=offset, limit=limit)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v3/pages/{page_id}/items", response_class=PlainTextResponse)
    async def v3_items(page_id: str, payload: ItemQueryInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.items(x_session_id, page_id, payload.ids)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_ITEM_REQUEST]") from error

    @app.get("/v3/pages/{page_id}/text/{text_id}", response_class=PlainTextResponse)
    async def v3_text(page_id: str, text_id: str, request: Request, start_word: int = 0, word_count: int = 100, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.text_range(x_session_id, page_id, text_id, start_word=start_word, word_count=word_count)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v3/pages/{page_id}/resolve", response_class=PlainTextResponse)
    async def v3_resolve(page_id: str, payload: ResolveQueryInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.resolve(x_session_id, page_id, payload.ids)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_RESOLVE_REQUEST]") from error

    @app.post("/v3/pages/{page_id}/search/{search_id}", response_class=PlainTextResponse)
    async def v3_site_search(page_id: str, search_id: str, payload: SiteSearchInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v3_session_service.site_search(x_session_id, page_id, search_id, payload.query)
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

    @app.get("/v3/pages/{page_id}/search", response_class=PlainTextResponse)
    async def v3_text_search(page_id: str, query: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.text_search(x_session_id, page_id, query)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_SEARCH_QUERY]") from error

    @app.get("/v3/pages/{page_id}/media/{media_id}", response_class=PlainTextResponse)
    async def v3_media(page_id: str, media_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await request.app.state.v3_session_service.media_detail(x_session_id, page_id, media_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error

    @app.post("/v3/pages/{page_id}/controls/{control_id}/expand", response_class=PlainTextResponse)
    async def v3_expand_control(page_id: str, control_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v3_session_service.expand_control(x_session_id, page_id, control_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:UNAVAILABLE_ACTION]") from error

    @app.post("/v3/pages/{page_id}/links/{link_id}/follow", response_class=PlainTextResponse)
    async def v3_follow(page_id: str, link_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v3_session_service.follow(x_session_id, page_id, link_id)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.delete("/v3/sessions/{session_id}", response_class=PlainTextResponse)
    async def v3_delete(session_id: str, request: Request):
        await request.app.state.v3_session_service.delete(session_id)
        return PlainTextResponse(f"[session:{session_id}] closed\n", media_type="text/markdown")

    return app


app = create_app()
