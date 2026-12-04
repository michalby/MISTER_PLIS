"""Drawing the pages: the Jinja templates (``mister_plis/templates/``, plus each module's) and :func:`page`, which adds
what every page needs (the sidebar's tools, the lab's name, who is signed in…)."""

from __future__ import annotations

import json

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from .. import __version__, access, role, updater
from ..feedback import KINDS as FEEDBACK_KINDS
from ..i18n import LANGS, tn, tr, trc
from ..icons import ICONS, icon_svg
from ..prefs import from_cookies, hidden_pages, hidden_tools
from ..services import PKG, svc

templates = Jinja2Templates(directory=PKG / "templates")


def _search_text(t) -> str:
    """What the sidebar / home search matches: the tool in English and in the page's language, and its tags."""
    words = [t.name, t.category, t.description, tr(t.name), tr(t.category), tr(t.description), *t.tags]
    return " ".join(dict.fromkeys(words)).lower()


templates.env.globals.update(
    client_role=role.is_client(),  # a plain bool, as before; page() sets it again for each page
    standalone_role=role.is_standalone(),  # MISTER PLIS on its own (the app without a lab server)
    can=role.can, icon=icon_svg, tone=lambda cat: sum(map(ord, cat.lower())) % 6, _=tr, _n=tn, _c=trc,
    search_text=_search_text, langs=LANGS, unavailable=lambda tool: svc.unavailable(tool),
    runs_on_server=lambda tool: svc.runs_on_server(tool),
    module_panels=lambda where: svc.modules.panels(where), module_shell=lambda hide=False: svc.modules.shell(hide),
    module_scripts=lambda kind: svc.modules.scripts(str(kind).strip()),
    feedback_kinds=[(k, label, hint) for k, (label, hint) in FEEDBACK_KINDS.items()])
svc.templates = templates


def asset_version() -> str:
    return f"{updater.RUNNING['short']}-{int(updater.STARTED_AT)}"


def page(request: Request, name: str, **ctx) -> HTMLResponse:
    from .. import fileorigin

    templates.env.globals["client_role"] = role.is_client()  # the role (tests may build a client app in-process)
    templates.env.globals["standalone_role"] = role.is_standalone()
    running = updater.RUNNING
    prefs = from_cookies(request.cookies)
    base = {
        "prefs": prefs,
        "version": __version__,
        "running": running,
        "asset_v": asset_version(),
        "lab_name": svc.lab_name,
        "categories": svc.registry.by_category(),
        "hidden_tools": hidden_tools(prefs),  # left out of the sidebar and the home page by this person (Settings → You)
        "hidden_pages": hidden_pages(prefs),  # …and pages ("/jobs", a module's "/reagents"…), by their address
        "broken": svc.registry.broken,
        "path": request.url.path,
        "hide_side_panels": False,  # a full-page space (Time Machine, the inventory…): no side panels
        "feedback_open": svc.feedback.open_count() if role.can("feedback_store") else 0,
        "icons_json": json.dumps(ICONS),
        "module_nav": svc.modules.nav(),
        "module_styles": svc.modules.styles(),
        "dark": False,  # a page that is always dark (Time Machine)
        "shell_class": "",
        "person": access.current(request),  # who it is, and whether they may change Settings (access.py)
        "max_upload": svc.backups.max_upload_bytes(),  # the largest file one may upload (the browser checks first)
        "files_origin": fileorigin.origin_for(request),  # stored files' own address, "" for none (fileorigin.py)
        "client_role": role.is_client(),
        "standalone_role": role.is_standalone(),
    }
    return templates.TemplateResponse(request, name, {**base, **ctx})
