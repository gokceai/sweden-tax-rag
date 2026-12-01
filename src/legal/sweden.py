"""Display names for Swedish tax legislation and its references."""

import re


LAW_TITLES = {
    "1970:624": ("Dividend Withholding Tax Act", "Temettü Stopaj Vergisi Kanunu"),
    "1984:1052": ("State Property Tax Act", "Devlet Emlak Vergisi Kanunu"),
    "1991:586": ("Special Income Tax Act for Non-residents", "Yurt Dışında Yaşayanlar İçin Özel Gelir Vergisi Kanunu"),
    "1991:591": ("Special Income Tax Act for Non-resident Artists", "Yurt Dışında Yaşayan Sanatçılar İçin Özel Gelir Vergisi Kanunu"),
    "1994:1776": ("Energy Tax Act", "Enerji Vergisi Kanunu"),
    "1999:1229": ("Income Tax Act", "Gelir Vergisi Kanunu"),
    "2000:980": ("Social Contributions Act", "Sosyal Güvenlik Primleri Kanunu"),
    "2007:1398": ("Municipal Property Charge Act", "Belediye Emlak Harcı Kanunu"),
    "2009:194": ("Household Services Tax Reduction Act", "Ev Hizmetleri Vergi İndirimi Kanunu"),
    "2011:1244": ("Tax Procedure Act", "Vergi Usul Kanunu"),
    "2011:1261": ("Tax Procedure Regulation", "Vergi Usul Yönetmeliği"),
    "2022:155": ("Tobacco Tax Act", "Tütün Vergisi Kanunu"),
    "2022:156": ("Alcohol Tax Act", "Alkol Vergisi Kanunu"),
    "2023:200": ("Value Added Tax Act", "Katma Değer Vergisi Kanunu"),
    "2023:875": ("Top-up Tax Act", "Tamamlayıcı Vergi Kanunu"),
}


def format_citation(chunk, locale):
    number = chunk.get("sfs_number")
    title = chunk.get("title") or chunk.get("source") or ""
    provision = chunk.get("provision") or ""
    if locale == "sv":
        return title, provision
    if titles := LAW_TITLES.get(number):
        title = f"{titles[1 if locale == 'tr' else 0]} ({number})"
    chapter, section = ("Bölüm", "Madde") if locale == "tr" else ("Chapter", "Section")
    if chunk.get("source_kind") == "transition":
        prefix = "Geçiş hükümleri" if locale == "tr" else "Transitional provisions"
        return title, f"{prefix} {chunk.get('provision_amendment') or ''}".strip()
    if chunk.get("source_kind") == "annex":
        prefix = "Ek" if locale == "tr" else "Annex"
        return title, f"{prefix} {provision.removeprefix('Bilaga ').strip()}"
    match = re.fullmatch(r"(?:(.+?)\s+kap\.\s+)?(.+?)\s*§", provision)
    if match:
        label = f"{section} {match[2]}"
        return title, f"{chapter} {match[1]} · {label}" if match[1] else label
    return title, provision
