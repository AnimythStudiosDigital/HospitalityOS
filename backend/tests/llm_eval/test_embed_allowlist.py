"""
A hotel chooses which websites may show its guest chat.

The list ends up inside a Content-Security-Policy header, so the tests
care as much about what is refused as about what is accepted: anything
that could end or widen the directive must never get through.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.platform.schemas import HotelIn, normalise_embed_domain

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    _staff_of,
    client,
    tenants,
)


@pytest.mark.parametrize(
    "pasted, stored",
    [
        ("rupakot.com", "rupakot.com"),
        ("WWW.Rupakot.com", "www.rupakot.com"),
        ("https://www.rupakot.com/rooms/?ref=x", "https://www.rupakot.com"),
        ("*.rupakot.com", "*.rupakot.com"),
        ("http://localhost.example:8080", "http://localhost.example:8080"),
    ],
)
def test_what_an_owner_pastes_is_kept_as_scheme_and_host(pasted, stored):
    assert normalise_embed_domain(pasted) == stored


@pytest.mark.parametrize(
    "hostile",
    [
        "*",                                  # every site
        "rupakot.com; script-src *",          # ends the directive
        "'unsafe-inline'",
        "rupakot.com evil.com",               # two sources in one entry
        "javascript://rupakot.com",
        "data:text/html,x",
        "localhost",                          # no dot: not a public site
        "*.com",                              # a whole TLD
        "rupa kot.com",
    ],
)
def test_anything_that_could_bend_the_header_is_refused(hostile):
    with pytest.raises(ValueError):
        normalise_embed_domain(hostile)


def test_duplicates_and_blanks_are_dropped():
    hotel = HotelIn(name="x", embed_domains=["a.com", "", "  ", "A.com", "b.com"])
    assert hotel.embed_domains == ["a.com", "b.com"]


def test_the_list_is_capped():
    with pytest.raises(ValidationError):
        HotelIn(name="x", embed_domains=[f"s{i}.com" for i in range(21)])


def _policy(client, hotel_id):
    res = client.get(f"/api/receptionist/embed-policy/{hotel_id}")
    assert res.status_code == 200
    return res.json()["frame_ancestors"]


def test_no_list_means_any_site_as_before(client, tenants):
    assert _policy(client, tenants["a"]) == "*"


def test_a_saved_list_becomes_the_policy(client, tenants):
    a = tenants["a"]
    hotel = client.get(f"/api/platform/hotels/{a}", headers=_staff_of(a)).json()
    hotel["embed_domains"] = ["https://www.rupakot.com/", "*.rupakot.com"]
    saved = client.put(
        f"/api/platform/hotels/{a}", headers=_staff_of(a),
        json={k: v for k, v in hotel.items() if k not in ("id", "created_at")},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["embed_domains"] == ["https://www.rupakot.com", "*.rupakot.com"]
    assert _policy(client, a) == "'self' https://www.rupakot.com *.rupakot.com"
    # The other hotel is unaffected.
    assert _policy(client, tenants["b"]) == "*"


def test_a_hostile_entry_is_refused_at_save(client, tenants):
    a = tenants["a"]
    hotel = client.get(f"/api/platform/hotels/{a}", headers=_staff_of(a)).json()
    hotel["embed_domains"] = ["rupakot.com; script-src *"]
    res = client.put(
        f"/api/platform/hotels/{a}", headers=_staff_of(a),
        json={k: v for k, v in hotel.items() if k not in ("id", "created_at")},
    )
    assert res.status_code == 422
    assert _policy(client, a) == "*", "nothing was saved"


def test_an_unknown_hotel_cannot_be_framed_anywhere(client):
    assert _policy(client, 987654321) == "'none'"



def test_the_widget_can_learn_the_hotel_name_and_nothing_more(client, tenants):
    res = client.get(f"/api/receptionist/hotels/{tenants['a']}/public")
    assert res.status_code == 200
    assert set(res.json()) == {"id", "name"}, "no rates, policies or contacts"
    assert res.json()["name"].startswith("Isolation A")
    assert client.get("/api/receptionist/hotels/987654321/public").status_code == 404
