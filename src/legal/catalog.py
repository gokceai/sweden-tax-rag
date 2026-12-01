"""Jurisdictions and sources available in the legal research workspace."""

from collections.abc import Callable
from dataclasses import dataclass

from src.legal.sweden import format_citation


@dataclass(frozen=True)
class Institution:
    identifier: str
    url: str
    name_key: str
    summary_key: str
    symbol: str
    emblem_policy: str


@dataclass(frozen=True)
class Jurisdiction:
    code: str
    domain: str
    name_key: str
    institutions: tuple[Institution, ...]
    format_citation: Callable[[dict, str], tuple[str, str]]


SWEDEN = Jurisdiction(
    code="SE",
    domain="tax",
    name_key="sweden",
    format_citation=format_citation,
    institutions=(
        Institution(
            "se-riksdag",
            "https://www.riksdagen.se/sv/dokument-och-lagar/",
            "parliament", "parliamentAbout", "legislation",
            "https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/anvandarstod/anvandningsvillkor/",
        ),
        Institution(
            "se-hfd",
            "https://www.domstol.se/hogsta-forvaltningsdomstolen/avgoranden/sok-rattspraxis/",
            "court", "courtAbout", "court",
            "https://www.domstol.se/domstolsverket/om-webbplatsen-och-digitala-kanaler/",
        ),
        Institution(
            "se-skatteverket",
            "https://www.skatteverket.se/servicelankar/otherlanguages/englishengelska/contactus.4.4c5def2714bbf25766d2d6f.html",
            "taxAgency", "taxAgencyAbout", "guidance",
            "https://www.skatteverket.se/omoss/pressochmedia/logotyper.4.18e1b10334ebe8bc80005771.html",
        ),
        Institution(
            "se-justice",
            "https://www.government.se/government-of-sweden/ministry-of-justice/",
            "ministry", "ministryAbout", "ministry",
            "https://riksarkivet.se/arkivera-och-forvalta/heraldik-och-statssymboler/lilla-riksvapnet",
        ),
    ),
)

JURISDICTIONS = {SWEDEN.code: SWEDEN}
