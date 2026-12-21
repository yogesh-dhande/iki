"""Ask for an activity CSV, check its page and follow the temporary storage link."""

from urllib.parse import urlencode

import requests
from browser import Browser
from org_world import post

PATH = "/admin/audit/export.csv"


def ask(auditor: Browser, **filters: str) -> str:
    response = post(auditor, PATH + "?" + urlencode(filters))
    assert response.status_code == 302, response.content
    assert "no-store" in response["Cache-Control"]
    return response["Location"]


def download(auditor: Browser, url: str) -> bytes:
    status = auditor.get(url)
    assert status.status_code == 200
    made = status.context["activity_export"]
    assert made.state == "ready", made.error
    link = auditor.get(url + "download/")
    assert link.status_code == 302, link.content
    assert "no-store" in link["Cache-Control"]
    result = requests.get(link["Location"], timeout=30)
    assert result.status_code == 200
    return result.content


def exported_csv(auditor: Browser, filters: dict[str, str] | None = None) -> bytes:
    return download(auditor, ask(auditor, **(filters or {})))
