"""Load the isolated workspace template and its frontend assets."""

from base64 import b64encode
from html import escape
import json
from pathlib import Path
import re

from src.core.config import settings
from src.legal.catalog import SWEDEN, Institution


FILES = Path(__file__).resolve().parent
COPY = json.loads((FILES / "workspace.json").read_text(encoding="utf-8"))
SCRIPTS = ("locale_menu.js", "research_client.js", "dictation.js", "workspace.js")


def _emblem(institution: Institution) -> str | None:
    if not settings.LEGAL_EMBLEMS_DIR:
        return None
    directory = Path(settings.LEGAL_EMBLEMS_DIR)
    for extension in ("png", "webp"):
        asset = directory / f"{institution.identifier}.{extension}"
        if not asset.is_file():
            continue
        try:
            with asset.open("rb") as source:
                data = source.read(512 * 1024 + 1)
        except OSError:
            continue
        if len(data) > 512 * 1024:
            continue
        valid = (data.startswith(b"\x89PNG\r\n\x1a\n") if extension == "png"
                 else data.startswith(b"RIFF") and data[8:12] == b"WEBP")
        if valid:
            return f'data:image/{extension};base64,{b64encode(data).decode("ascii")}'
    return None


def _institution_card(institution: Institution) -> str:
    if image := _emblem(institution):
        icon = f'<span class="source-symbol"><img src="{image}" alt="" width="30" height="30"></span>'
    else:
        icon = f'<span class="source-symbol" aria-hidden="true"><i class="symbol-{institution.symbol}"></i></span>'
    return (
        f'<a href="{escape(institution.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
        f'{icon}<span><strong data-copy="{institution.name_key}"></strong>'
        f'<small data-copy="{institution.summary_key}"></small></span><span aria-hidden="true">↗</span></a>'
    )


def workspace_script() -> str:
    config = json.dumps({
        "copy": COPY,
        "jurisdiction": SWEDEN.code,
        "operator": settings.SFS_OPERATOR_NAME,
        "privacyContact": settings.SFS_PRIVACY_EMAIL,
        "style": (FILES / "bench.css").read_text(encoding="utf-8"),
        "emblemPolicies": [
            {"nameKey": item.name_key, "url": item.emblem_policy} for item in SWEDEN.institutions
        ],
    }).replace("<", r"\u003c")
    scripts = "\n".join((FILES / name).read_text(encoding="utf-8") for name in SCRIPTS)
    return f"() => {{\nconst config = {config};\n{scripts}\n}}"


def initial_workspace() -> str:
    template = (FILES / "workspace.html").read_text(encoding="utf-8")
    template = template.replace("{{institutions}}", "\n".join(map(_institution_card, SWEDEN.institutions)))
    template = template.replace("{{jurisdiction}}", SWEDEN.code).replace("{{jurisdiction_name}}", SWEDEN.name_key)
    content = re.sub(
        r'(data-copy="(\w+)")></', lambda match: f"{match[1]}>{escape(COPY['en'][match[2]])}</", template
    )
    return f'<div id="bench-top"><template id="bench-template">{content}</template></div>'
