"""Labels (a Brother P-touch): what a result's label says, its preview, printing, and the printer's settings. A client
prints through the lab's server, on the lab's printer (C3); the printer's settings are the server's."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse, Response

from .. import role
from ..errors import ToolError
from ..i18n import tr
from ..labels import Label
from ..services import svc
from . import SETTINGS, WORK

router = APIRouter()


@router.post("/api/tools/{tool_id}/label", dependencies=WORK)
async def api_tool_label(tool_id: str, body: dict = Body(default={})):
    """What a result's label says by default (the person can edit it before printing)."""
    tool = svc.registry.get(tool_id)
    if not tool or not tool.labeler:
        raise HTTPException(404, tr("This tool has no labels"))
    try:
        params = tool.parse(body.get("params") or {}, svc.uploads.get)
        fields = await asyncio.to_thread(tool.labeler, params)  # to_thread keeps the settings (decimal comma)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"fields": Label.from_dict(fields or {}).__dict__, "printer": svc.printer.info()}


@router.post("/api/label/preview.png", dependencies=WORK)
async def api_label_preview(body: dict = Body(default={})):
    """The strip of labels as it will print (one label or a whole protocol)."""
    try:
        png = await asyncio.to_thread(svc.printer.preview, svc.labels_from(body), svc.label_options(body))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/label/print", dependencies=WORK)
async def api_label_print(body: dict = Body(default={})):
    if not role.can("printer"):  # a client: the lab's server prints, on the lab's printer (C3)
        try:
            message = await asyncio.to_thread(svc.sync_client.print_labels, body)
        except ToolError as e:
            return JSONResponse({"error": tr(str(e))}, status_code=422)
        return {"message": tr(message)}
    try:
        message = await asyncio.to_thread(svc.printer.print, svc.labels_from(body), svc.label_options(body))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"message": tr(message)}


@router.get("/api/label/printer")
def api_label_printer():
    return svc.printer.info()


@router.post("/api/label/printer", dependencies=SETTINGS)
def api_label_printer_save(body: dict = Body(default={})):
    try:
        svc.printer.update(body)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return svc.printer.info()


@router.get("/api/label/logo.png")
def api_label_logo():
    """The lab's logo, as Settings → Exports & printing shows it."""
    png = svc.printer.logo_png()
    if not png:
        raise HTTPException(404, tr("This lab has no logo for its labels."))
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/label/printer/check", dependencies=SETTINGS)
async def api_label_printer_check():
    try:
        return {"message": tr(await asyncio.to_thread(svc.printer.check))}
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
