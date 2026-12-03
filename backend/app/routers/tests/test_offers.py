"""/api/offers endpoints (`app/routers/offers.py`).

The API is flat like the `offer` table; `locations`, `target_groups` and
`sdgs` are the values of the join tables. Address and link are written nested
and belong to the offer (prototype.md D1).

The write tests run as `redaktion`; who may write is covered by
`test_permissions.py`.
"""

from uuid import UUID

import pytest
from sqlalchemy import select

from app.institutions import Address, Link, Offer, OfferLocation, OfferSdg, OfferTargetGroup
from app.routers.tests.helpers import (
    address_payload,
    offer_payload,
    seed_address,
    seed_agent,
    seed_institution,
    seed_offer,
    uid,
)

LINK = {"link_type": "instagram", "value": "https://instagram.com/test"}
AGENT_DETAIL = "Agent does not belong to the offer's institution"


@pytest.fixture
async def institution(api_session_factory):
    await seed_address(api_session_factory)
    return await seed_institution(api_session_factory)


@pytest.fixture
async def agents(api_session_factory, institution):
    """Institution 2 next to the `institution` fixture; agent 1 of institution 1, agent 2 of institution 2."""
    await seed_institution(api_session_factory, uid(2))
    await seed_agent(api_session_factory, uid(1), institution_id=uid(1), email="eins@example.org")
    await seed_agent(api_session_factory, uid(2), institution_id=uid(2), email="zwei@example.org")


async def seed_offer_with_lists(client, institution_id: str) -> str:
    response = await client.post("/api/offers/", json=offer_payload(
        institution_id, locations=["online", "bei_uns"], target_groups=["Lehrkräfte"], sdgs=[4, 13],
    ))
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def join_rows(session_factory, model, column):
    async with session_factory() as session:
        rows = (await session.execute(select(model.offer_id, column).order_by(column))).all()
    return [(str(offer_id), value) for offer_id, value in rows]


async def all_rows(session_factory, model):
    async with session_factory() as session:
        return (await session.execute(select(model))).scalars().all()


async def address_ids(session_factory) -> list[str]:
    """Ids of all addresses; the `institution` fixture's address is uid(1)."""
    return [str(address.id) for address in await all_rows(session_factory, Address)]


async def seed_offer_with_address_and_link(client) -> dict:
    response = await client.post("/api/offers/", json=offer_payload(uid(1), address=address_payload(), link=LINK))
    assert response.status_code == 201, response.text
    return response.json()


class TestListOffers:
    async def test_empty(self, client):
        response = await client.get("/api/offers/")

        assert response.status_code == 200, response.text
        assert response.json() == []

    @pytest.mark.usefixtures("institution")
    async def test_returns_seeded_offers(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1), name="Workshop A")
        await seed_offer(api_session_factory, uid(2), name="Workshop B")

        response = await client.get("/api/offers/")

        assert response.status_code == 200, response.text
        assert [o["name"] for o in response.json()] == ["Workshop A", "Workshop B"]

    @pytest.mark.usefixtures("institution")
    async def test_skip_and_limit(self, client, api_session_factory):
        for number in range(1, 5):
            await seed_offer(api_session_factory, uid(number))

        response = await client.get("/api/offers/", params={"skip": 2, "limit": 5})

        assert response.status_code == 200, response.text
        assert [o["id"] for o in response.json()] == [uid(3), uid(4)]

    async def test_negative_pagination_is_rejected(self, client):
        for params in ({"skip": -1}, {"limit": 0}):
            response = await client.get("/api/offers/", params=params)
            assert response.status_code == 422, response.text

    @pytest.mark.usefixtures("institution")
    async def test_filters_by_institution(self, client, api_session_factory):
        await seed_institution(api_session_factory, uid(2))
        await seed_offer(api_session_factory, uid(1), institution_id=uid(1))
        await seed_offer(api_session_factory, uid(2), institution_id=uid(2))
        await seed_offer(api_session_factory, uid(3), institution_id=uid(1))

        response = await client.get("/api/offers/", params={"institution_id": uid(1)})

        assert response.status_code == 200, response.text
        assert [o["id"] for o in response.json()] == [uid(1), uid(3)]


class TestGetOffer:
    async def test_returns_offer(self, client, api_session_factory, institution):
        await seed_offer(api_session_factory, uid(3))

        response = await client.get(f"/api/offers/{uid(3)}")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] == uid(3)
        assert body["institution_id"] == institution
        assert body["offer_type"] == "workshop"
        assert body["cost_currency"] == "EUR"
        assert body["timeframe_recurrence_unit"] is None
        assert body["locations"] == []
        assert body["target_groups"] == []
        assert body["sdgs"] == []
        assert (body["image_url"], body["address_id"], body["address"], body["link_id"], body["link"]) == (
            None, None, None, None, None,
        )

    async def test_unknown_id_returns_404(self, client):
        response = await client.get(f"/api/offers/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Offer not found"

    async def test_malformed_id_returns_422(self, client):
        response = await client.get("/api/offers/not-a-uuid")

        assert response.status_code == 422


@pytest.mark.usefixtures("as_redaktion")
class TestCreateOffer:
    async def test_generates_a_uuid(self, client, institution):
        first = await client.post("/api/offers/", json=offer_payload(institution))
        second = await client.post("/api/offers/", json=offer_payload(institution))

        assert first.status_code == second.status_code == 201
        assert UUID(first.json()["id"]).version == 4
        assert first.json()["id"] != second.json()["id"]

    async def test_ignores_a_given_id(self, client, institution):
        response = await client.post("/api/offers/", json=offer_payload(institution, id=uid(7)))

        assert response.status_code == 201, response.text
        assert response.json()["id"] != uid(7)

    async def test_creates_offer(self, client, api_session_factory, institution):
        response = await client.post("/api/offers/", json=offer_payload(institution))

        assert response.status_code == 201, response.text
        async with api_session_factory() as session:
            assert (await session.get(Offer, response.json()["id"])).name == "Testworkshop"

    async def test_creates_join_rows(self, client, api_session_factory, institution):
        offer_id = await seed_offer_with_lists(client, institution)

        response = await client.get(f"/api/offers/{offer_id}")
        assert response.json()["locations"] == ["bei_uns", "online"]
        assert response.json()["target_groups"] == ["Lehrkräfte"]
        assert response.json()["sdgs"] == [4, 13]
        assert await join_rows(api_session_factory, OfferSdg, OfferSdg.sdg) == [(offer_id, 4), (offer_id, 13)]

    async def test_duplicate_values_are_stored_once(self, client, institution):
        response = await client.post("/api/offers/", json=offer_payload(institution, sdgs=[4, 4]))

        assert response.status_code == 201, response.text
        assert response.json()["sdgs"] == [4]

    @pytest.mark.usefixtures("institution")
    async def test_creates_address_and_link(self, client, api_session_factory):
        body = await seed_offer_with_address_and_link(client)

        [link] = await all_rows(api_session_factory, Link)
        assert await address_ids(api_session_factory) == [uid(1), body["address_id"]]
        assert body["address"]["address_street"] == "Neue Straße 5"
        assert body["link"] == {"id": str(link.id), **LINK}

    @pytest.mark.usefixtures("agents")
    async def test_contact_agent_of_the_institution(self, client):
        response = await client.post("/api/offers/", json=offer_payload(uid(1), agent_id=uid(1)))

        assert response.status_code == 201, response.text
        assert response.json()["agent_id"] == uid(1)

    @pytest.mark.usefixtures("agents")
    @pytest.mark.parametrize("agent_id", [uid(2), uid(999)], ids=["of another institution", "unknown"])
    async def test_other_contact_agent_returns_400(self, client, api_session_factory, agent_id):
        response = await client.post("/api/offers/", json=offer_payload(uid(1), agent_id=agent_id))

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == AGENT_DETAIL
        assert await all_rows(api_session_factory, Offer) == []

    async def test_image_url_cannot_be_set(self, client, institution):
        response = await client.post("/api/offers/", json=offer_payload(institution, image_url="/public/x.png"))

        assert response.status_code == 201, response.text
        assert response.json()["image_url"] is None

    async def test_invalid_location_returns_400_and_creates_nothing(self, client, api_session_factory, institution):
        response = await client.post(
            "/api/offers/", json=offer_payload(institution, locations=["mond"], address=address_payload()),
        )

        assert response.status_code == 400, response.text
        assert await all_rows(api_session_factory, Offer) == []
        assert await address_ids(api_session_factory) == [uid(1)]

    async def test_target_group_of_varchar_length_is_accepted(self, client, institution):
        response = await client.post("/api/offers/", json=offer_payload(institution, target_groups=["x" * 64]))

        assert response.status_code == 201, response.text

    @pytest.mark.parametrize("field, value", [("target_groups", "x" * 65), ("locations", "x" * 33)])
    async def test_value_longer_than_varchar_returns_422(self, client, field, value):
        response = await client.post("/api/offers/", json=offer_payload(**{field: [value]}))

        assert response.status_code == 422, response.text

    async def test_missing_field_returns_422(self, client):
        payload = offer_payload()
        del payload["name"]

        response = await client.post("/api/offers/", json=payload)

        assert response.status_code == 422


@pytest.mark.usefixtures("as_redaktion")
class TestUpdateOffer:
    @pytest.mark.usefixtures("institution")
    async def test_updates_given_fields_only(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1), name="Alter Name")

        response = await client.put(f"/api/offers/{uid(1)}", json={"name": "Neuer Name"})

        assert response.status_code == 200, response.text
        assert response.json()["name"] == "Neuer Name"
        assert response.json()["offer_type"] == "workshop"

    async def test_keeps_lists_that_are_not_given(self, client, institution):
        offer_id = await seed_offer_with_lists(client, institution)

        response = await client.put(f"/api/offers/{offer_id}", json={"name": "Neuer Name"})

        assert response.status_code == 200, response.text
        assert response.json()["locations"] == ["bei_uns", "online"]
        assert response.json()["sdgs"] == [4, 13]

    async def test_replaces_given_lists(self, client, api_session_factory, institution):
        offer_id = await seed_offer_with_lists(client, institution)

        response = await client.put(
            f"/api/offers/{offer_id}",
            json={"locations": ["online", "dritter_ort"], "target_groups": [], "sdgs": [13, 15]},
        )

        assert response.status_code == 200, response.text
        assert response.json()["locations"] == ["dritter_ort", "online"]
        assert response.json()["target_groups"] == []
        assert response.json()["sdgs"] == [13, 15]
        assert await join_rows(api_session_factory, OfferLocation, OfferLocation.location) == [
            (offer_id, "dritter_ort"), (offer_id, "online"),
        ]
        assert await join_rows(api_session_factory, OfferTargetGroup, OfferTargetGroup.target_group) == []

    async def test_invalid_sdg_returns_400_and_changes_nothing(self, client, institution):
        offer_id = await seed_offer_with_lists(client, institution)

        response = await client.put(f"/api/offers/{offer_id}", json={"name": "Neu", "sdgs": [18]})

        assert response.status_code == 400, response.text
        body = (await client.get(f"/api/offers/{offer_id}")).json()
        assert body["name"] == "Testworkshop"
        assert body["sdgs"] == [4, 13]

    @pytest.mark.usefixtures("agents")
    async def test_sets_and_clears_the_contact_agent(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1))

        assert (await client.put(f"/api/offers/{uid(1)}", json={"agent_id": uid(1)})).json()["agent_id"] == uid(1)
        assert (await client.put(f"/api/offers/{uid(1)}", json={"name": "Neu"})).json()["agent_id"] == uid(1)
        assert (await client.put(f"/api/offers/{uid(1)}", json={"agent_id": None})).json()["agent_id"] is None

    @pytest.mark.usefixtures("agents")
    @pytest.mark.parametrize("body", [
        {"agent_id": uid(2)},
        {"agent_id": uid(999)},
        {"institution_id": uid(2)},
    ], ids=["agent of another institution", "unknown agent", "moving keeps the old agent"])
    async def test_contact_agent_must_match_the_institution(self, client, api_session_factory, body):
        await seed_offer(api_session_factory, uid(1))
        assert (await client.put(f"/api/offers/{uid(1)}", json={"agent_id": uid(1)})).status_code == 200

        response = await client.put(f"/api/offers/{uid(1)}", json=body)

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == AGENT_DETAIL
        async with api_session_factory() as session:
            stored = await session.get(Offer, uid(1))
            assert (str(stored.institution_id), str(stored.agent_id)) == (uid(1), uid(1))

    @pytest.mark.usefixtures("agents")
    async def test_moves_offer_with_a_new_contact_agent(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1))
        await client.put(f"/api/offers/{uid(1)}", json={"agent_id": uid(1)})

        response = await client.put(f"/api/offers/{uid(1)}", json={"institution_id": uid(2), "agent_id": uid(2)})

        assert response.status_code == 200, response.text
        assert (response.json()["institution_id"], response.json()["agent_id"]) == (uid(2), uid(2))

    @pytest.mark.usefixtures("institution")
    async def test_updates_address_in_place_and_removes_link(self, client, api_session_factory):
        offer = await seed_offer_with_address_and_link(client)

        response = await client.put(
            f"/api/offers/{offer['id']}",
            json={"address": address_payload(address_zip_code="39108"), "link": None},
        )

        assert response.status_code == 200, response.text
        assert response.json()["address_id"] == offer["address_id"]
        assert response.json()["address"]["address_zip_code"] == "39108"
        assert response.json()["link"] is None
        assert await all_rows(api_session_factory, Link) == []

    @pytest.mark.usefixtures("institution")
    async def test_removes_address(self, client, api_session_factory):
        offer = await seed_offer_with_address_and_link(client)

        response = await client.put(f"/api/offers/{offer['id']}", json={"address": None})

        assert response.status_code == 200, response.text
        assert (response.json()["address_id"], response.json()["link_id"]) == (None, offer["link_id"])
        assert await address_ids(api_session_factory) == [uid(1)]

    async def test_target_group_longer_than_varchar_returns_422(self, client):
        response = await client.put(f"/api/offers/{uid(1)}", json={"target_groups": ["x" * 65]})

        assert response.status_code == 422, response.text

    async def test_unknown_id_returns_404(self, client):
        response = await client.put(f"/api/offers/{uid(999)}", json={"name": "Egal"})

        assert response.status_code == 404
        assert response.json()["detail"] == "Offer not found"


@pytest.mark.usefixtures("as_redaktion")
class TestDeleteOffer:
    @pytest.mark.usefixtures("institution")
    async def test_deletes_offer(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1))

        response = await client.delete(f"/api/offers/{uid(1)}")

        assert response.status_code == 204, response.text
        async with api_session_factory() as session:
            assert await session.get(Offer, uid(1)) is None

    async def test_deletes_join_rows(self, client, api_session_factory, institution):
        offer_id = await seed_offer_with_lists(client, institution)

        response = await client.delete(f"/api/offers/{offer_id}")

        assert response.status_code == 204, response.text
        assert await join_rows(api_session_factory, OfferLocation, OfferLocation.location) == []
        assert await join_rows(api_session_factory, OfferSdg, OfferSdg.sdg) == []

    @pytest.mark.usefixtures("institution")
    async def test_deletes_address_and_link(self, client, api_session_factory):
        offer = await seed_offer_with_address_and_link(client)

        assert (await client.delete(f"/api/offers/{offer['id']}")).status_code == 204

        assert await address_ids(api_session_factory) == [uid(1)]
        assert await all_rows(api_session_factory, Link) == []

    async def test_unknown_id_returns_404(self, client):
        response = await client.delete(f"/api/offers/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Offer not found"
