"""/api/institutions endpoints (`app/routers/institution.py`).

Address and link are written nested and belong to the institution
(prototype.md D1).

The write tests run as `redaktion`; who may write is covered by
`test_permissions.py`.
"""

import pytest
from sqlalchemy import select

from app.institutions import Address, Agent, Institution, Link, Offer, OfferLocation
from app.routers.tests.helpers import (
    address_payload,
    institution_payload,
    offer_payload,
    seed_address,
    seed_agent,
    seed_institution,
    uid,
)

LINK = {"link_type": "website", "value": "https://example.org"}


async def all_rows(session_factory, model):
    async with session_factory() as session:
        return (await session.execute(select(model))).scalars().all()


class TestListInstitutions:
    async def test_empty(self, client):
        response = await client.get("/api/institutions/")

        assert response.status_code == 200, response.text
        assert response.json() == []

    async def test_returns_seeded_institutions(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1), name="Erster Verein")
        await seed_institution(api_session_factory, uid(2), name="Zweiter Verein")

        response = await client.get("/api/institutions/")

        assert response.status_code == 200, response.text
        assert [i["name"] for i in response.json()] == ["Erster Verein", "Zweiter Verein"]

    async def test_sorted_by_name(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1), name="Zoo")
        await seed_institution(api_session_factory, uid(2), name="Archiv")

        response = await client.get("/api/institutions/")

        assert [i["name"] for i in response.json()] == ["Archiv", "Zoo"]

    async def test_skip_and_limit(self, client, api_session_factory):
        await seed_address(api_session_factory)
        for number in range(1, 5):
            await seed_institution(api_session_factory, uid(number), name=f"Verein {number}")

        response = await client.get("/api/institutions/", params={"skip": 1, "limit": 2})

        assert response.status_code == 200, response.text
        assert [i["id"] for i in response.json()] == [uid(2), uid(3)]

    async def test_negative_pagination_is_rejected(self, client):
        for params in ({"skip": -1}, {"limit": 0}):
            response = await client.get("/api/institutions/", params=params)
            assert response.status_code == 422, response.text


class TestGetInstitution:
    async def test_returns_institution(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(7), name="Testverein")

        response = await client.get(f"/api/institutions/{uid(7)}")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] == uid(7)
        assert body["name"] == "Testverein"
        assert body["institution_type"] == "verein"
        assert body["address_id"] == uid(1)
        assert body["logo_url"] is None
        assert body["link_id"] is None
        assert body["address"]["id"] == uid(1)
        assert body["address"]["address_street"] == "Teststraße 1"
        assert body["link"] is None

    async def test_unknown_id_returns_404(self, client):
        response = await client.get(f"/api/institutions/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Institution not found"

    async def test_malformed_id_returns_422(self, client):
        response = await client.get("/api/institutions/not-a-uuid")

        assert response.status_code == 422


@pytest.mark.usefixtures("as_redaktion")
class TestCreateInstitution:
    async def test_creates_institution(self, client, api_session_factory):
        response = await client.post("/api/institutions/", json=institution_payload())

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["name"] == "Testschule"
        async with api_session_factory() as session:
            stored = await session.get(Institution, body["id"])
            assert stored.institution_type == "schule"

    async def test_creates_address_and_link(self, client, api_session_factory):
        response = await client.post("/api/institutions/", json=institution_payload(link=LINK))

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["address"] == {"id": body["address_id"], **address_payload(),
                                   "address_recipient": None, "address_recipient_addition": None}
        assert body["link"] == {"id": body["link_id"], **LINK}
        [address] = await all_rows(api_session_factory, Address)
        [link] = await all_rows(api_session_factory, Link)
        assert (str(address.id), address.address_street) == (body["address_id"], "Neue Straße 5")
        assert (str(link.id), link.value) == (body["link_id"], "https://example.org")

    async def test_logo_url_cannot_be_set(self, client):
        response = await client.post("/api/institutions/", json=institution_payload(logo_url="/public/x.png"))

        assert response.status_code == 201, response.text
        assert response.json()["logo_url"] is None

    async def test_missing_field_returns_422(self, client):
        payload = institution_payload()
        del payload["name"]

        response = await client.post("/api/institutions/", json=payload)

        assert response.status_code == 422

    async def test_missing_address_returns_422(self, client):
        payload = institution_payload()
        del payload["address"]

        assert (await client.post("/api/institutions/", json=payload)).status_code == 422

    async def test_check_constraint_violation_returns_400(self, client, api_session_factory):
        response = await client.post(
            "/api/institutions/", json=institution_payload(institution_type="raumstation", link=LINK)
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "Constraint violation"
        for model in (Institution, Address, Link):
            assert await all_rows(api_session_factory, model) == []


@pytest.mark.usefixtures("as_redaktion")
class TestUpdateInstitution:
    async def test_updates_given_fields_only(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1), name="Alter Name")

        response = await client.put(f"/api/institutions/{uid(1)}", json={"name": "Neuer Name"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["name"] == "Neuer Name"
        assert body["institution_type"] == "verein"
        async with api_session_factory() as session:
            assert (await session.get(Institution, uid(1))).name == "Neuer Name"

    async def test_null_for_a_required_field_returns_422(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1))

        for body in ({"name": None}, {"address": None}):
            response = await client.put(f"/api/institutions/{uid(1)}", json=body)
            assert response.status_code == 422, body

    async def test_updates_address_in_place(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1))

        response = await client.put(f"/api/institutions/{uid(1)}", json={"address": address_payload(address_city="Halle")})

        assert response.status_code == 200, response.text
        assert response.json()["address_id"] == uid(1)
        assert response.json()["address"]["address_city"] == "Halle"
        [address] = await all_rows(api_session_factory, Address)
        assert (str(address.id), address.address_city) == (uid(1), "Halle")

    async def test_adds_changes_and_removes_the_link(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1))

        added = await client.put(f"/api/institutions/{uid(1)}", json={"link": LINK})
        changed = await client.put(f"/api/institutions/{uid(1)}", json={"link": {**LINK, "value": "https://example.com"}})
        [link] = await all_rows(api_session_factory, Link)
        kept = await client.put(f"/api/institutions/{uid(1)}", json={"name": "Neu"})
        removed = await client.put(f"/api/institutions/{uid(1)}", json={"link": None})

        assert added.json()["link"] == {"id": str(link.id), **LINK}
        assert changed.json()["link_id"] == str(link.id)
        assert link.value == "https://example.com"
        assert kept.json()["link_id"] == str(link.id)
        assert (removed.json()["link_id"], removed.json()["link"]) == (None, None)
        assert await all_rows(api_session_factory, Link) == []

    async def test_redaktion_changes_the_type(self, client, api_session_factory):
        await seed_address(api_session_factory)
        await seed_institution(api_session_factory, uid(1))

        response = await client.put(f"/api/institutions/{uid(1)}", json={"institution_type": "stiftung"})

        assert response.status_code == 200, response.text
        assert response.json()["institution_type"] == "stiftung"

    async def test_unknown_id_returns_404(self, client):
        response = await client.put(f"/api/institutions/{uid(999)}", json={"name": "Egal"})

        assert response.status_code == 404
        assert response.json()["detail"] == "Institution not found"


@pytest.mark.usefixtures("as_redaktion")
class TestDeleteInstitution:
    async def create_catalog(self, client, api_session_factory) -> tuple[str, str]:
        """Two institutions, each with an offer and an agent; the first with links and an offer address."""
        first = (await client.post("/api/institutions/", json=institution_payload(link=LINK))).json()["id"]
        second = (await client.post("/api/institutions/", json=institution_payload(name="Andere"))).json()["id"]
        for institution_id, extra in ((first, {"address": address_payload(), "link": LINK}), (second, {})):
            response = await client.post(
                "/api/offers/", json=offer_payload(institution_id, locations=["online"], **extra),
            )
            assert response.status_code == 201, response.text
        await seed_agent(api_session_factory, uid(1), institution_id=first)
        await seed_agent(api_session_factory, uid(2), institution_id=second, email="andere@example.org")
        async with api_session_factory() as session:
            (await session.get(Agent, uid(1))).link = Link(**LINK)
            await session.commit()
        return first, second

    async def test_deletes_institution_with_offers_agents_and_their_rows(self, client, api_session_factory):
        first, second = await self.create_catalog(client, api_session_factory)
        address_of_second = (await client.get(f"/api/institutions/{second}")).json()["address_id"]

        response = await client.delete(f"/api/institutions/{first}")

        assert response.status_code == 204, response.text
        assert [str(i.id) for i in await all_rows(api_session_factory, Institution)] == [second]
        assert {str(o.institution_id) for o in await all_rows(api_session_factory, Offer)} == {second}
        assert [str(a.id) for a in await all_rows(api_session_factory, Agent)] == [uid(2)]
        assert [str(a.id) for a in await all_rows(api_session_factory, Address)] == [address_of_second]
        assert await all_rows(api_session_factory, Link) == []
        assert len(await all_rows(api_session_factory, OfferLocation)) == 1
        assert (await client.get(f"/api/institutions/{first}")).status_code == 404

    async def test_unknown_id_returns_404(self, client):
        response = await client.delete(f"/api/institutions/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Institution not found"
