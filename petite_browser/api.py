"""FastAPI entrypoint for the V2 browser API."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
import os
import hmac
import json
import re
from time import time
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from .browser import Viewport
from .action_observer import LOAD_EVIDENCE, incomplete_reason, observe_action
from .control_groups import ACTION_PATTERN, FILTERS, REGIONS, filter_controls, filter_summary
from .cookie_consent import REJECT_COOKIE_CONTROL
from .draft_forms import BUTTON_ID, FORM_ID, FORMS, describe as describe_draft, label as draft_label
from .overlays import OVERLAY_ACTION_PATTERN, REACHABLE_SIZES, SCAN as OVERLAY_SCAN, size_summary, summary as overlay_summary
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


class DraftButtonApproval(BaseModel):
    review: str = Field(max_length=100)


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
    collection_preview = os.environ.get("PETITE_V3_COLLECTION_PREVIEW", "inline")
    v3_service = V2SessionService(
        graph_enabled=True, preserve_overlays=True,
        collection_preview=collection_preview in {"inline", "1"},
        collection_preview_defer=collection_preview == "1",
    )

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
        expose_headers=["X-Session-Id", "X-Page-Id", "X-Page-Revision", "X-Session-Expires-At", "X-Petite-Activity"],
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

    @app.get("/v3/pages/{page_id}/axtree/search", response_class=PlainTextResponse)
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
            service = (request.app.state.v3_session_service if request.url.path.startswith("/v3/")
                       else request.app.state.v2_session_service)
            session = await service.get(x_session_id, page_id)
            markdown = await service.axtree_search(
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
            session.watch_activity = f"Searching page for “{' '.join(query.split())[:100]}”"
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
    async def overlay_page_markdown(session, markdown):
        if session.page.access_block:
            return markdown
        page = getattr(session.browser, "page", None)
        if page is None:
            return markdown
        rows = await page.evaluate(OVERLAY_SCAN, None)
        drafts = await page.evaluate(FORMS, {})
        if drafts:
            markdown = "Draft forms (resolve_handles): " + " · ".join(
                f"{draft_label(form['label'])} [{form['id']}]" for form in drafts
            ) + "\n\n" + markdown
        sizes = await page.evaluate(REACHABLE_SIZES, True)
        if await filter_controls(session):
            markdown = "Filters & sort: resolve_handles [c1]\n\n" + markdown
        if sizes:
            markdown = "Sizes: resolve [v1]\n\n" + markdown
        if not rows:
            return markdown
        return "## Overlays (use overlay)\n\n" + overlay_summary(rows) + "\n\n" + markdown

    @app.post("/v3/sessions", response_class=PlainTextResponse, status_code=201)
    async def v3_create_session(payload: CreateSessionInput, request: Request):
        try:
            viewport = Viewport(**payload.viewport.model_dump()) if payload.viewport else None
            session, markdown = await request.app.state.v3_session_service.create(url=payload.url, viewport=viewport)
            markdown = await overlay_page_markdown(session, markdown)
            return PlainTextResponse(markdown, media_type="text/markdown", status_code=201, headers=v2_headers(session))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except Exception as error:
            raise HTTPException(status_code=503, detail="[error:UPSTREAM_UNAVAILABLE]") from error

    @app.get("/v3/pages/{page_id}", response_class=PlainTextResponse)
    async def v3_get_page(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            markdown = await overlay_page_markdown(session, request.app.state.v3_session_service._markdown(session))
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.get("/v3/pages/{page_id}/overlays", response_class=PlainTextResponse)
    @app.post("/v3/pages/{page_id}/overlays/{close_handle}/close", response_class=PlainTextResponse)
    async def v3_overlays(page_id: str, request: Request, close_handle: str = "",
                          x_session_id: str = Header(alias="X-Session-Id")):
        from playwright.async_api import Error as PlaywrightError

        service = request.app.state.v3_session_service
        try:
            session = await service.get(x_session_id, page_id)
        except V2SessionExpiredError as error:
            raise HTTPException(410, "[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(409, "[error:PAGE_NOT_CURRENT]") from error
        if session.page.access_block:
            return PlainTextResponse(service._markdown(session), headers=v2_headers(session))
        page = session.browser.page
        message = ""
        try:
            if close_handle:
                before = await page.evaluate(REACHABLE_SIZES)
                handle = await page.evaluate_handle(OVERLAY_SCAN, close_handle)
                try:
                    element = handle.as_element()
                    if element is None:
                        raise HTTPException(409, "[error:OVERLAY_CONTROL_UNAVAILABLE]")
                    await element.click(timeout=1500)
                finally:
                    await handle.dispose()
                panel_id = close_handle.split("-", 1)[0]
                await page.wait_for_function(
                    "(args) => !(" + OVERLAY_SCAN + ")(null).some(row => row.id === args)",
                    arg=panel_id, timeout=2500,
                )
                message = "Closed.\n"
                newly_reachable = await page.evaluate(REACHABLE_SIZES)
                groups = {}
                for size in newly_reachable:
                    if size in before:
                        continue
                    status = size["stock"] + (", disabled" if size["disabled"] else "")
                    groups.setdefault(status, {})
                    groups[status][size["name"]] = None
                for status, sizes in groups.items():
                    message += f"Sizes ({status}): {', '.join(list(sizes)[:20])}\n"
            rows = await page.evaluate(OVERLAY_SCAN, None)
        except PlaywrightError as error:
            raise HTTPException(409, "[error:OVERLAY_ACTION_NOT_VERIFIED]") from error
        return PlainTextResponse(message + overlay_summary(rows, detail=not close_handle) + "\n",
                                 media_type="text/markdown", headers=v2_headers(session))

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

    @app.get("/v3/pages/{page_id}/map")
    async def v3_page_map(page_id: str, request: Request, viewport_only: bool = False, max_nodes: int = 2000, format: str = "md", x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            map_format = format.casefold()
            if map_format in {"json", "application/json"}:
                graph = session.page.page_graph
                if graph is None:
                    content = json.dumps({"version": 1, "error": "PPM_UNAVAILABLE"})
                else:
                    payload = graph.to_dict()
                    nodes = payload.get("nodes", [])
                    if viewport_only:
                        nodes = [node for node in nodes if ((node.get("visibility") or {}).get("state") == "VISIBLE")]
                    nodes = nodes[:max(100, min(max_nodes, 10000))]
                    included = {node.get("id") for node in nodes}
                    payload["nodes"] = nodes
                    payload["returned_count"] = len(nodes)
                    payload["viewport_only"] = viewport_only
                    if viewport_only:
                        payload["roots"] = [root for root in payload.get("roots", []) if root in included]
                        payload["collections"] = [collection for collection in payload.get("collections", []) if any(member in included for member in collection.get("members", []))]
                    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                return Response(content=content, media_type="application/json", headers=v2_headers(session))
            if map_format not in {"md", "markdown", "text/markdown"}:
                raise ValueError("format must be md or json")
            markdown = await request.app.state.v3_session_service.page_map(
                x_session_id, page_id, viewport_only=viewport_only, max_nodes=max(100, min(max_nodes, 10000))
            )
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            if "format" in str(error):
                raise HTTPException(status_code=422, detail="[error:INVALID_MAP_FORMAT]") from error
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    async def capture_watch_frame(session):
        from playwright.async_api import Error as PlaywrightError

        headers = {"Cache-Control": "no-store"}
        if session.watch_capture_active:
            raise HTTPException(429, "[error:FRAME_BUSY]", headers=headers)
        session.watch_capture_active = True
        try:
            frame = await session.browser.screenshot(timeout=2500)
        except (PlaywrightError, RuntimeError) as error:
            raise HTTPException(503, "[error:FRAME_UNAVAILABLE]", headers=headers) from error
        finally:
            session.watch_capture_active = False
        headers["X-Petite-Activity"] = quote(" ".join(session.watch_activity.split()), safe="")
        return Response(frame, media_type="image/png", headers=headers)

    @app.get("/v2/watch/frame")
    @app.get("/v3/watch/frame")
    async def watch_frame(request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        service = (request.app.state.v3_session_service if request.url.path.endswith("/v3/watch/frame")
                   else request.app.state.v2_session_service)
        try:
            session = await service.get(x_session_id, touch=False)
        except V2SessionExpiredError as error:
            raise HTTPException(410, "[error:SESSION_EXPIRED]", headers={"Cache-Control": "no-store"}) from error
        return await capture_watch_frame(session)

    def watch_sessions(request, watch_key):
        key = os.environ.get("PETITE_WATCH_KEY", "").encode()
        headers = {"Cache-Control": "no-store"}
        if len(key) < 32:
            raise HTTPException(404, "[error:SESSION_DISCOVERY_DISABLED]", headers=headers)
        if not hmac.compare_digest(key, watch_key.encode()):
            raise HTTPException(403, "[error:WATCH_KEY_REQUIRED]", headers=headers)
        for version, service in (("V3", request.app.state.v3_session_service),
                                 ("V2", request.app.state.v2_session_service)):
            for session in service.active_sessions():
                viewer_id = hmac.digest(key, f"watch:{version}:{session.id}".encode(), "sha256").hex()[:32]
                yield viewer_id, version, session

    @app.get("/watch/sessions")
    async def list_watch_sessions(request: Request, response: Response,
                                  watch_key: str = Header(default="", alias="X-Petite-Watch-Key")):
        response.headers["Cache-Control"] = "no-store"
        sessions = sorted(watch_sessions(request, watch_key),
                          key=lambda row: row[2].started_at or row[2].last_activity_at, reverse=True)
        return [{"id": viewer_id, "version": version, "title": session.page.title[:100] or "Opening page…",
                 "activity": " ".join(session.watch_activity.split())}
                for viewer_id, version, session in sessions]

    @app.get("/watch/sessions/{viewer_id}/frame")
    async def discovered_watch_frame(viewer_id: str, request: Request,
                                     watch_key: str = Header(default="", alias="X-Petite-Watch-Key")):
        for candidate, _, session in watch_sessions(request, watch_key):
            if hmac.compare_digest(candidate.encode(), viewer_id.encode()):
                return await capture_watch_frame(session)
        raise HTTPException(410, "[error:SESSION_EXPIRED]", headers={"Cache-Control": "no-store"})

    @app.get("/v3/pages/{page_id}/screenshot")
    async def v3_screenshot(page_id: str, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            image = await request.app.state.v3_session_service.screenshot(x_session_id, page_id)
            return Response(content=image, media_type="image/png", headers=v2_headers(session))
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
        from playwright.async_api import Error as PlaywrightError

        service = request.app.state.v3_session_service
        try:
            session = await service.get(x_session_id, page_id)
            if "reload" in payload.ids:
                if payload.ids != ["reload"]:
                    raise ValueError("Resolve reload alone.")
                session.watch_activity = "Reloading page"
                browser = session.browser
                page = browser.page
                session.pending_filter_evidence = None
                before = await page.evaluate(LOAD_EVIDENCE)
                result = await page.reload(wait_until="domcontentloaded", timeout=15_000)
                await browser.wait_for_content_settle(timeout_ms=8_000, poll_ms=250, stable_polls=3)
                markdown = await service.refresh_after_action(session)
                after = await page.evaluate(LOAD_EVIDENCE)
                reason = incomplete_reason(before, after)
                if result is not None and result.status >= 400:
                    reason = f"Reload returned HTTP {result.status}."
                note = f"[incomplete] {reason}\n\n" if reason else ""
                return PlainTextResponse(note + await overlay_page_markdown(session, markdown),
                                         media_type="text/markdown", headers=v2_headers(session))
            ids = [handle for handle in payload.ids if handle not in {"v1", "c1"} and not FORM_ID.fullmatch(handle)]
            markdown = ""
            for handle in payload.ids:
                if FORM_ID.fullmatch(handle):
                    draft = await session.browser.page.evaluate(FORMS, {"formId": handle})
                    if draft is None:
                        raise KeyError(handle)
                    markdown += describe_draft(handle, draft) + "\n"
            if "c1" in payload.ids:
                service = request.app.state.v3_session_service
                markdown += filter_summary(await filter_controls(session),
                                           lambda href, label: service._register_link(session, href, label))
            if "v1" in payload.ids:
                rows = await session.browser.page.evaluate(REACHABLE_SIZES, True)
                markdown += (size_summary(rows) or "No size options detected.") + "\n"
            if ids:
                markdown += await request.app.state.v3_session_service.resolve(x_session_id, page_id, ids)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="[error:INVALID_RESOLVE_REQUEST]") from error
        except PlaywrightError as error:
            raise HTTPException(status_code=503, detail="[error:RELOAD_UNAVAILABLE]") from error

    @app.patch("/v3/pages/{page_id}/forms/{form_id}", response_class=PlainTextResponse)
    async def v3_fill_form(page_id: str, form_id: str, payload: FormPatchInput, request: Request,
                           x_session_id: str = Header(alias="X-Session-Id")):
        from playwright.async_api import Error as PlaywrightError

        values = payload.values
        if not FORM_ID.fullmatch(form_id) or not 1 <= len(values) <= 20 or any(
            not re.fullmatch(r"e[0-9a-f]{12}-\d+", field) or
            not (type(value) is bool or isinstance(value, str) and len(value) <= 4000)
            for field, value in values.items()
        ):
            raise HTTPException(422, "[error:INVALID_DRAFT_FIELDS]")
        try:
            session = await request.app.state.v3_session_service.get(x_session_id, page_id)
            page = session.browser.page
            if await page.evaluate(REJECT_COOKIE_CONTROL, "present"):
                raise HTTPException(409, "[error:COOKIE_CONSENT_UNRESOLVED]")
            session.watch_activity = "Editing draft fields"
            args = {"formId": form_id, "values": values}
            edits = await page.evaluate(FORMS, args)
            if edits is None:
                raise HTTPException(404, "[error:UNKNOWN_ELEMENT_ID]")
            verified = await page.evaluate(FORMS, {**args, "verify": True})
            checks = {row["handle"]: row["status"] for row in verified or []}
            lines = ["Draft only. No submit action invoked."]
            for row in edits:
                handle, status = row["handle"], row["status"]
                if status in {"edited", "unchanged"}:
                    status += "; " + checks.get(handle, "not verified")
                lines.append(f"- [{handle}] {status}")
            lines.append(f"Resolve [{form_id}] again if fields changed.")
            return PlainTextResponse("\n".join(lines) + "\n", media_type="text/markdown",
                                     headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(410, "[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(409, "[error:PAGE_NOT_CURRENT]") from error
        except PlaywrightError as error:
            raise HTTPException(409, "[error:DRAFT_STATE_UNVERIFIED]") from error

    @app.get("/v3/pages/{page_id}/forms/{form_id}/buttons/{button_id}")
    @app.post("/v3/pages/{page_id}/forms/{form_id}/buttons/{button_id}")
    async def v3_review_button(page_id: str, form_id: str, button_id: str, request: Request,
                               payload: DraftButtonApproval | None = None,
                               x_session_id: str = Header(alias="X-Session-Id"),
                               review_key: str = Header(default="", alias="X-Petite-Review-Key")):
        from playwright.async_api import Error as PlaywrightError

        key = os.environ.get("PETITE_DRAFT_REVIEW_KEY", "").encode()
        if len(key) < 32:
            raise HTTPException(404, "[error:BUTTON_REVIEW_DISABLED]")
        if request.method == "POST" and not hmac.compare_digest(review_key.encode(), key):
            raise HTTPException(403, "[error:OPERATOR_APPROVAL_REQUIRED]")
        if not FORM_ID.fullmatch(form_id) or not BUTTON_ID.fullmatch(button_id):
            raise HTTPException(404, "[error:UNKNOWN_ELEMENT_ID]")
        service = request.app.state.v3_session_service
        try:
            session = await service.get(x_session_id, page_id)
            page = session.browser.page
            args = {"formId": form_id, "buttonId": button_id}
            detail = await page.evaluate(FORMS, args)
            if detail is None:
                raise HTTPException(409, "[error:BUTTON_UNAVAILABLE]")

            def sign(deadline: str) -> str:
                data = json.dumps([session.id, page_id, session.revision, form_id, button_id, detail, deadline])
                return hmac.digest(key, data.encode(), "sha256").hex()

            if request.method == "GET":
                deadline = str(int(time()) + 90)
                return {**detail, "review": deadline + "." + sign(deadline)}
            deadline, _, signature = (payload.review if payload else "").partition(".")
            if not deadline.isascii() or not deadline.isdigit() or int(deadline) < time() or not hmac.compare_digest(
                signature.encode(), sign(deadline).encode()
            ):
                raise HTTPException(409, "[error:BUTTON_REVIEW_STALE]")
            async with observe_action(page) as observer:
                if await page.evaluate(FORMS, {**args, "approval": detail}) is None:
                    raise HTTPException(409, "[error:BUTTON_UNAVAILABLE]")
                session.watch_activity = "Clicked reviewed form button"
                await observer.wait()
            markdown = await service.refresh_after_action(session)
            return PlainTextResponse("Button clicked; verify the result.\n\n" +
                                     await overlay_page_markdown(session, markdown),
                                     media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(410, "[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(409, "[error:PAGE_NOT_CURRENT]") from error
        except PlaywrightError as error:
            raise HTTPException(409, "[error:BUTTON_STATE_UNVERIFIED]") from error

    @app.post("/v3/pages/{page_id}/search/{search_id}", response_class=PlainTextResponse)
    async def v3_site_search(page_id: str, search_id: str, payload: SiteSearchInput, request: Request, x_session_id: str = Header(alias="X-Session-Id")):
        try:
            session, markdown = await request.app.state.v3_session_service.site_search(x_session_id, page_id, search_id, payload.query)
            markdown = await overlay_page_markdown(session, markdown)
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
            service = request.app.state.v3_session_service
            session = await service.get(x_session_id, page_id)
            if not query.strip() or len(" ".join(query.split())) > 120:
                raise ValueError("invalid query")
            session.watch_activity = f"Searching page for “{' '.join(query.split())[:100]}”"
            if query.strip().casefold() in {
                "size", "sizes", "product size", "product sizes", "bottle size",
                "bottle sizes", "size options", "available sizes", "size availability",
                "size stock", "stock by size",
            }:
                sizes = size_summary(await session.browser.page.evaluate(REACHABLE_SIZES, True))
                if sizes:
                    return PlainTextResponse(sizes + "\n", media_type="text/markdown",
                                             headers=v2_headers(session))
            markdown = await service.section_search(session, query)
            if not markdown:
                markdown = await service.text_search(x_session_id, page_id, query)
            if markdown.rstrip().endswith("No matching page content."):
                matches = await request.app.state.v3_session_service.product_link_search(session, query)
                if matches:
                    markdown = matches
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
            markdown = await overlay_page_markdown(session, markdown)
            return PlainTextResponse(markdown, media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(status_code=410, detail="[error:SESSION_EXPIRED]") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="[error:UNKNOWN_ELEMENT_ID]") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail="[error:PAGE_NOT_CURRENT]") from error

    @app.post("/v3/pages/{page_id}/actions/{action}", response_class=PlainTextResponse)
    async def v3_action(page_id: str, action: str, request: Request,
                        x_session_id: str = Header(alias="X-Session-Id")):
        from playwright.async_api import Error as PlaywrightError

        service = request.app.state.v3_session_service
        stack = AsyncExitStack()
        try:
            session = await service.get(x_session_id, page_id)
            page = session.browser.page
            if session.page.access_block and action != "back":
                return PlainTextResponse(service._markdown(session), headers=v2_headers(session))
            before_load = None
            observer = await stack.enter_async_context(observe_action(page))
            if BUTTON_ID.fullmatch(action) or re.fullmatch(OVERLAY_ACTION_PATTERN, action):
                is_form = bool(BUTTON_ID.fullmatch(action))
                target = await page.evaluate_handle(
                    FORMS if is_form else OVERLAY_SCAN, {"actionId" if is_form else "click": action}
                )
                try:
                    element = target.as_element()
                    if element is None:
                        raise HTTPException(409, "[error:CONTROL_UNAVAILABLE]")
                    session.watch_activity = "Clicking page control"
                    await element.click(timeout=2500)
                finally:
                    await target.dispose()
                changed, _, _ = await observer.wait(timeout=6.0)
                markdown = await service.refresh_after_action(session)
                message = "Clicked.\n\n" if changed else "Clicked; no visible change detected.\n\n"
                return PlainTextResponse(message + await overlay_page_markdown(session, markdown),
                                         media_type="text/markdown", headers=v2_headers(session))
            if action == "back":
                session.watch_activity = "Going back"
                url = page.url
                response = await page.go_back(wait_until="domcontentloaded", timeout=15000)
                if response is None and page.url == url:
                    return PlainTextResponse("No previous page.\n", headers=v2_headers(session))
                message = "Back.\n\n"
            elif re.fullmatch(ACTION_PATTERN, action):
                handle = await page.evaluate_handle(FILTERS, action)
                try:
                    element = handle.as_element()
                    if element is None:
                        raise HTTPException(409, "[error:CONTROL_UNAVAILABLE]")
                    kind = action[0]
                    session.watch_activity = {
                        "a": "Applying filters or sort order",
                        "g": "Opening filters or sort options",
                        "d": "Opening choices",
                        "s": "Selecting a dropdown option",
                        "p": "Selecting an option",
                        "k": "Changing a filter or sort option",
                    }[kind]
                    if kind == "k" and (session.pending_filter_evidence is None
                                        or session.pending_filter_evidence[0] != page.url):
                        session.pending_filter_evidence = (page.url, await page.evaluate(LOAD_EVIDENCE))
                    elif kind == "a":
                        baseline = session.pending_filter_evidence
                        session.pending_filter_evidence = None
                        before_load = (baseline[1] if baseline and baseline[0] == page.url
                                       else await page.evaluate(LOAD_EVIDENCE))
                    if kind == "s":
                        select = await element.evaluate_handle("el => el.closest('select')")
                        try:
                            await select.as_element().select_option(element=element, timeout=1500)
                        finally:
                            await select.dispose()
                    else:
                        if kind == "g":
                            await page.evaluate(REGIONS, False)
                        await element.click(timeout=1500)
                    try:
                        verified = await element.evaluate("""(el, kind) => {
                            if (!el.isConnected) return false;
                            if (kind === 's') return el.selected;
                            if (kind === 'd' || kind === 'g') return el.getAttribute('aria-expanded') === 'true';
                            if (kind === 'p') return el.getAttribute('aria-selected') === 'true';
                            const field = el.control || el;
                            const checked = field.getAttribute('aria-checked') ?? String(!!field.checked);
                            return checked === kind;
                        }""", ("false" if action.endswith("-1") else "true") if kind == "k" else kind)
                    except PlaywrightError:
                        verified = False
                finally:
                    await handle.dispose()
                message = ("Apply clicked.\n\n" if kind == "a" else
                           "Control updated.\n\n" if verified else "Control state unverified.\n\n")
            else:
                raise HTTPException(422, "[error:INVALID_ACTION]")
            changed, added, removed = await observer.wait()
            markdown = await service.refresh_after_action(session)
            if before_load is not None:
                reason = incomplete_reason(before_load, await page.evaluate(LOAD_EVIDENCE))
                if reason:
                    hint = ""
                    url = page.url.split("#", 1)[0]
                    if url not in session.reload_suggested:
                        session.reload_suggested.add(url)
                        hint = " To retry, use resolve_handles [reload]."
                    message += f"[incomplete] {reason}{hint}\n\n"
            if not changed and action != "back":
                message += "No visible change detected.\n\n"
            if action.startswith("a") or (action != "back" and page.url != observer.url) or len(added) + len(removed) > 8 and not action.startswith("g"):
                return PlainTextResponse(message + await overlay_page_markdown(session, markdown),
                                         media_type="text/markdown", headers=v2_headers(session))
            if action != "back":
                if action.startswith("g"):
                    if not await page.evaluate(REGIONS, True) and not verified:
                        return PlainTextResponse(
                            "Panel open unverified.\n\n" + await overlay_page_markdown(session, markdown),
                            media_type="text/markdown", headers=v2_headers(session))
                    message = "Panel opened.\n\n"
                detail = filter_summary(await filter_controls(session),
                                        lambda href, label: service._register_link(session, href, label))
                if added and not action.startswith("g"):
                    detail += "\nNewly visible:\n" + "".join(
                        f"- {line.replace('[', '&#91;')}\n" for line in added[:5])
                return PlainTextResponse(f"[page:{session.page.id}]\n{message}{detail}",
                                         media_type="text/markdown", headers=v2_headers(session))
            return PlainTextResponse(message + await overlay_page_markdown(session, markdown),
                                     media_type="text/markdown", headers=v2_headers(session))
        except V2SessionExpiredError as error:
            raise HTTPException(410, "[error:SESSION_EXPIRED]") from error
        except ValueError as error:
            raise HTTPException(409, "[error:PAGE_NOT_CURRENT]") from error
        except PlaywrightError as error:
            raise HTTPException(409, "[error:ACTION_NOT_VERIFIED]") from error
        finally:
            await stack.aclose()

    @app.delete("/v3/sessions/{session_id}", response_class=PlainTextResponse)
    async def v3_delete(session_id: str, request: Request):
        await request.app.state.v3_session_service.delete(session_id)
        return PlainTextResponse(f"[session:{session_id}] closed\n", media_type="text/markdown")

    return app


app = create_app()
