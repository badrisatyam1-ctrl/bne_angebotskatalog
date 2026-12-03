"""/api/agents endpoints (`app/routers/agents.py`).

Reads are public; editors of the agent's institution also see the phone
number (prototype.md D2). One login = one agent, so emails are unique and
stored lower-cased (D9). Who may write is covered by `test_permissions.py`,
except the D2 / D8 rules that depend on the data.
"""

import pytest
from sqlalchemy import select

from app.institutions import Agent, Link, Offer
from app.routers.tests.helpers import (
    agent_payload,
    seed_address,
    seed_agent,
    seed_institution,
    seed_offer,
    uid,
)
from conftest import AGENT_USER, OUTSIDER_USER, REDAKTION_USER

LINK = {"link_type": "mastodon", "value": "https://mastodon.social/@berta"}
PUBLIC_KEYS = {"id", "institution_id", "first_name", "last_name", "email", "image_url", "link_id", "link"}


@pytest.fixture
async def catalog(api_session_factory):
    """Agent 1 (AGENT_USER) and agent 2 of institution 1, agent 3 of institution 2."""
    await seed_address(api_session_factory, uid(1))
    await seed_address(api_session_factory, uid(2))
    await seed_institution(api_session_factory, uid(1), address_id=uid(1))
    await seed_institution(api_session_factory, uid(2), address_id=uid(2))
    await seed_agent(api_session_factory, uid(1), institution_id=uid(1), email=AGENT_USER.email)
    await seed_agent(api_session_factory, uid(2), institution_id=uid(1), email="kollegin@example.org")
    await seed_agent(api_session_factory, uid(3), institution_id=uid(2), email="andere@example.org")


async def stored_agent(session_factory, agent_id: str) -> Agent | None:
    async with session_factory() as session:
        return await session.get(Agent, agent_id)


async def all_rows(session_factory, model):
    async with session_factory() as session:
        return (await session.execute(select(model))).scalars().all()


@pytest.mark.usefixtures("catalog")
class TestRead:
    async def test_list_is_public_without_phone(self, client):
        response = await client.get("/api/agents/")

        assert response.status_code == 200, response.text
        assert [a["id"] for a in response.json()] == [uid(1), uid(2), uid(3)]
        assert all(set(a) == PUBLIC_KEYS for a in response.json())

    async def test_filters_by_institution(self, client):
        response = await client.get("/api/agents/", params={"institution_id": uid(1)})

        assert [a["id"] for a in response.json()] == [uid(1), uid(2)]

    async def test_skip_and_limit(self, client):
        response = await client.get("/api/agents/", params={"skip": 1, "limit": 1})

        assert [a["id"] for a in response.json()] == [uid(2)]

    async def test_negative_pagination_is_rejected(self, client):
        for params in ({"skip": -1}, {"limit": 0}):
            response = await client.get("/api/agents/", params=params)
            assert response.status_code == 422, response.text

    async def test_list_is_sorted_by_name(self, client, api_session_factory):
        async with api_session_factory() as session:
            (await session.get(Agent, uid(1))).last_name = "Zander"
            (await session.get(Agent, uid(3))).last_name = "Bauer"
            await session.commit()

        response = await client.get("/api/agents/")

        assert [a["id"] for a in response.json()] == [uid(2), uid(3), uid(1)]

    @pytest.mark.parametrize("user, phones", [
        (AGENT_USER, {uid(1): "0391 4711", uid(2): "0391 4711", uid(3): None}),
        (REDAKTION_USER, {uid(1): "0391 4711", uid(2): "0391 4711", uid(3): "0391 4711"}),
        (OUTSIDER_USER, {uid(1): None, uid(2): None, uid(3): None}),
    ], ids=["agent", "redaktion", "outsider"])
    async def test_editors_of_the_institution_see_the_phone(self, client, as_user, user, phones):
        as_user(user)

        response = await client.get("/api/agents/")

        assert {a["id"]: a.get("phone") for a in response.json()} == phones

    async def test_get_one(self, client, as_user):
        public = await client.get(f"/api/agents/{uid(3)}")
        as_user(REDAKTION_USER)
        editor = await client.get(f"/api/agents/{uid(3)}")

        assert public.status_code == 200, public.text
        assert set(public.json()) == PUBLIC_KEYS
        assert public.json()["email"] == "andere@example.org"
        assert editor.json()["phone"] == "0391 4711"

    async def test_unknown_id_returns_404(self, client):
        response = await client.get(f"/api/agents/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Agent not found"

    async def test_without_authentik_a_token_is_ignored(self, client):
        response = await client.get(f"/api/agents/{uid(1)}", headers={"Authorization": "Bearer whatever"})

        assert response.status_code == 200, response.text
        assert "phone" not in response.json()

    async def test_an_invalid_token_is_ignored(self, client, fake_authentik):
        response = await client.get(f"/api/agents/{uid(1)}", headers={"Authorization": "Bearer nope"})

        assert response.status_code == 200, response.text
        assert "phone" not in response.json()

    async def test_a_real_token_of_the_agent_shows_the_phone(self, client, fake_authentik):
        token = fake_authentik.token(email=AGENT_USER.email, groups=[])

        response = await client.get(f"/api/agents/{uid(2)}", headers={"Authorization": f"Bearer {token}"})

        assert response.json()["phone"] == "0391 4711"


@pytest.mark.usefixtures("catalog", "as_redaktion")
class TestCreate:
    async def test_creates_agent_with_link(self, client, api_session_factory):
        response = await client.post("/api/agents/", json=agent_payload(uid(2), email=" Berta@Example.ORG ", link=LINK))

        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["institution_id"], body["email"], body["phone"]) == (uid(2), "berta@example.org", "0391 123")
        assert body["link"] == {"id": body["link_id"], **LINK}
        stored = await stored_agent(api_session_factory, body["id"])
        assert (stored.email, str(stored.link_id)) == ("berta@example.org", body["link_id"])

    async def test_image_url_cannot_be_set(self, client):
        response = await client.post("/api/agents/", json=agent_payload(image_url="/public/x.png"))

        assert response.status_code == 201, response.text
        assert response.json()["image_url"] is None

    async def test_duplicate_email_returns_409(self, client, api_session_factory):
        response = await client.post("/api/agents/", json=agent_payload(uid(2), email="KOLLEGIN@example.org"))

        assert response.status_code == 409
        assert response.json()["detail"] == "Email already used by another agent"
        assert len(await all_rows(api_session_factory, Agent)) == 3

    async def test_missing_field_returns_422(self, client):
        payload = agent_payload()
        del payload["email"]

        assert (await client.post("/api/agents/", json=payload)).status_code == 422

    async def test_too_long_email_returns_422(self, client):
        response = await client.post("/api/agents/", json=agent_payload(email="x" * 250 + "@example.org"))

        assert response.status_code == 422

    async def test_check_constraint_violation_returns_400(self, client, api_session_factory):
        response = await client.post("/api/agents/", json=agent_payload(first_name="  ", link=LINK))

        assert response.status_code == 400
        assert response.json()["detail"] == "Constraint violation"
        assert await all_rows(api_session_factory, Link) == []


@pytest.mark.usefixtures("catalog")
class TestUpdate:
    async def test_agent_updates_own_profile(self, client, as_user, api_session_factory):
        as_user(AGENT_USER)

        response = await client.put(
            f"/api/agents/{uid(1)}",
            json={"first_name": "Annika", "phone": None, "link": LINK, "email": "AGENT@example.org",
                  "institution_id": uid(1)},
        )

        assert response.status_code == 200, response.text
        stored = await stored_agent(api_session_factory, uid(1))
        assert (stored.first_name, stored.phone, stored.email) == ("Annika", None, AGENT_USER.email)
        assert response.json()["link"] == {"id": str(stored.link_id), **LINK}

    @pytest.mark.parametrize("body", [
        {"email": "neu@example.org"},
        {"institution_id": uid(2)},
    ], ids=["email", "institution"])
    async def test_agent_may_not_change_own_email_or_institution(self, client, as_user, api_session_factory, body):
        as_user(AGENT_USER)

        response = await client.put(f"/api/agents/{uid(1)}", json={"first_name": "Annika", **body})

        assert response.status_code == 403
        assert response.json()["detail"] == "Only the redaktion may change an agent's email or institution"
        stored = await stored_agent(api_session_factory, uid(1))
        assert (stored.first_name, str(stored.institution_id), stored.email) == ("Anna", uid(1), AGENT_USER.email)

    async def test_redaktion_changes_email(self, client, as_user, api_session_factory):
        as_user(REDAKTION_USER)

        response = await client.put(f"/api/agents/{uid(2)}", json={"email": " Neu@Example.org"})

        assert response.status_code == 200, response.text
        assert (await stored_agent(api_session_factory, uid(2))).email == "neu@example.org"

    async def test_email_of_another_agent_returns_409(self, client, as_user, api_session_factory):
        as_user(REDAKTION_USER)

        response = await client.put(f"/api/agents/{uid(2)}", json={"email": "Andere@example.org"})

        assert response.status_code == 409
        assert response.json()["detail"] == "Email already used by another agent"
        assert (await stored_agent(api_session_factory, uid(2))).email == "kollegin@example.org"

    async def test_moving_an_agent_clears_their_offers(self, client, as_user, api_session_factory):
        as_user(REDAKTION_USER)
        await seed_offer(api_session_factory, uid(1), institution_id=uid(1))
        async with api_session_factory() as session:
            (await session.get(Offer, uid(1))).agent_id = uid(2)
            await session.commit()

        response = await client.put(f"/api/agents/{uid(2)}", json={"institution_id": uid(2)})

        assert response.status_code == 200, response.text
        assert response.json()["institution_id"] == uid(2)
        async with api_session_factory() as session:
            assert (await session.get(Offer, uid(1))).agent_id is None

    async def test_null_for_a_required_field_returns_422(self, client, as_user):
        as_user(REDAKTION_USER)

        assert (await client.put(f"/api/agents/{uid(2)}", json={"last_name": None})).status_code == 422

    async def test_check_constraint_violation_returns_400(self, client, as_user):
        as_user(REDAKTION_USER)

        response = await client.put(f"/api/agents/{uid(2)}", json={"last_name": " "})

        assert response.status_code == 400
        assert response.json()["detail"] == "Constraint violation"

    async def test_unknown_id_returns_404(self, client, as_user):
        as_user(REDAKTION_USER)

        response = await client.put(f"/api/agents/{uid(999)}", json={"first_name": "Egal"})

        assert response.status_code == 404
        assert response.json()["detail"] == "Agent not found"


@pytest.mark.usefixtures("catalog", "as_redaktion")
class TestDelete:
    async def test_deletes_agent_link_and_contact(self, client, api_session_factory):
        await seed_offer(api_session_factory, uid(1), institution_id=uid(1))
        async with api_session_factory() as session:
            (await session.get(Offer, uid(1))).agent_id = uid(2)
            (await session.get(Agent, uid(2))).link = Link(**LINK)
            await session.commit()

        response = await client.delete(f"/api/agents/{uid(2)}")

        assert response.status_code == 204, response.text
        assert await stored_agent(api_session_factory, uid(2)) is None
        assert await all_rows(api_session_factory, Link) == []
        async with api_session_factory() as session:
            assert (await session.get(Offer, uid(1))).agent_id is None

    async def test_unknown_id_returns_404(self, client):
        response = await client.delete(f"/api/agents/{uid(999)}")

        assert response.status_code == 404
        assert response.json()["detail"] == "Agent not found"
