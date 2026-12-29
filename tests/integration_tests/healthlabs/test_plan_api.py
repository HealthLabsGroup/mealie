from collections.abc import Callable
from uuid import uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient

from mealie.db.models.recipe.recipe import RecipeModel
from mealie.schema.group.group_migration import SupportedMigrations
from mealie.schema.healthlabs.identity import HealthLabsCapability
from tests import data as test_data
from tests.utils import TestUser, api_routes


def test_editor_publishes_and_reads_subject_plan_while_subject_reads_only_own(
    api_client: TestClient,
    healthlabs_provision: Callable,
    healthlabs_set_capabilities: Callable,
    healthlabs_plan_payload: Callable,
) -> None:
    subject, subject_headers = healthlabs_provision()
    other, other_headers = healthlabs_provision()
    editor, editor_headers = healthlabs_provision()
    healthlabs_set_capabilities(editor["userId"], HealthLabsCapability.PLANS_WRITE_ALL)

    published = api_client.post(
        f"/api/healthlabs/v1/subjects/{subject['externalSubjectId']}/plan-publications",
        json=healthlabs_plan_payload(),
        headers={
            **editor_headers,
            "Idempotency-Key": f"publish-{uuid4()}",
            "X-HealthLabs-Access-Reason": "Nutrition care plan",
        },
    )
    assert published.status_code == 201
    assert api_client.get("/api/healthlabs/v1/plans/current", headers=subject_headers).json() == published.json()
    plan = published.json()
    entry = plan["entries"][0]
    assert (
        api_client.patch(
            f"/api/healthlabs/v1/plans/{plan['id']}/entries/{entry['id']}",
            json={"version": 1, "cooked": True},
            headers={**other_headers, "Idempotency-Key": f"other-cooked-{uuid4()}"},
        ).status_code
        == 404
    )
    assert (
        api_client.get(
            f"/api/healthlabs/v1/subjects/{subject['externalSubjectId']}/plans/current",
            headers={**editor_headers, "X-HealthLabs-Access-Reason": "Nutrition care plan"},
        ).json()
        == published.json()
    )
    assert (
        api_client.get(
            f"/api/healthlabs/v1/subjects/{other['externalSubjectId']}/plans/current",
            headers={**subject_headers, "X-HealthLabs-Access-Reason": "Not permitted"},
        ).status_code
        == 403
    )
    assert (
        api_client.get(
            "/api/healthlabs/v1/subjects/missing-subject/plans/current",
            headers={**editor_headers, "X-HealthLabs-Access-Reason": "Nutrition care plan"},
        ).status_code
        == 404
    )


def test_recipe_owner_metadata_is_only_resolved_for_cross_subject_reader(
    api_client: TestClient,
    healthlabs_provision: Callable,
    healthlabs_set_capabilities: Callable,
) -> None:
    owner, owner_headers = healthlabs_provision()
    editor, editor_headers = healthlabs_provision()
    recipe_name = f"Owner recipe {uuid4()}"
    recipe = api_client.post(
        "/api/healthlabs/v1/recipes",
        json={"name": recipe_name, "ingredients": [], "instructions": []},
        headers={**owner_headers, "Idempotency-Key": f"recipe-{uuid4()}"},
    )
    assert recipe.status_code == 201
    healthlabs_set_capabilities(editor["userId"], HealthLabsCapability.RECIPES_READ_ALL)

    own_item = api_client.get("/api/healthlabs/v1/recipes", headers=owner_headers).json()["items"][0]
    assert own_item.get("ownerExternalSubjectId") is None
    response = api_client.get(
        "/api/healthlabs/v1/recipes",
        params={"q": recipe_name},
        headers={**editor_headers, "X-HealthLabs-Access-Reason": "Build meal plan"},
    )
    assert response.status_code == 200
    item = next(item for item in response.json()["items"] if item["id"] == recipe.json()["id"])
    assert item["ownerExternalSubjectId"] == owner["externalSubjectId"]


def test_deleting_published_recipe_preserves_plan_title(
    api_client: TestClient,
    healthlabs_provision: Callable,
    healthlabs_set_capabilities: Callable,
    healthlabs_plan_payload: Callable,
) -> None:
    subject, _ = healthlabs_provision()
    owner, owner_headers = healthlabs_provision()
    editor, editor_headers = healthlabs_provision()
    healthlabs_set_capabilities(
        editor["userId"],
        HealthLabsCapability.PLANS_WRITE_ALL,
        HealthLabsCapability.RECIPES_READ_ALL,
    )
    recipe_name = f"Published recipe {uuid4()}"
    recipe = api_client.post(
        "/api/healthlabs/v1/recipes",
        json={"name": recipe_name, "ingredients": [], "instructions": []},
        headers={**owner_headers, "Idempotency-Key": f"recipe-{uuid4()}"},
    )
    assert recipe.status_code == 201

    publication = api_client.post(
        f"/api/healthlabs/v1/subjects/{subject['externalSubjectId']}/plan-publications",
        json=healthlabs_plan_payload(
            title=recipe_name,
            recipe_id=recipe.json()["id"],
            recipe_revision_id=recipe.json()["revisionId"],
        ),
        headers={
            **editor_headers,
            "Idempotency-Key": f"publish-{uuid4()}",
            "X-HealthLabs-Access-Reason": "Nutrition care plan",
        },
    )
    assert publication.status_code == 201

    deleted = api_client.delete(
        f"/api/healthlabs/v1/recipes/{recipe.json()['id']}",
        headers={**owner_headers, "Idempotency-Key": f"delete-{uuid4()}"},
    )
    assert deleted.status_code == 200
    current = api_client.get(
        f"/api/healthlabs/v1/subjects/{subject['externalSubjectId']}/plans/current",
        headers={**editor_headers, "X-HealthLabs-Access-Reason": "Nutrition care plan"},
    )
    assert current.status_code == 200
    entry = current.json()["entries"][0]
    assert entry["title"] == recipe_name
    assert entry["recipeId"] is None
    assert entry["recipeRevisionId"] is None
    assert entry["recipeSnapshot"] is None


def test_nut_08_26_an_imported_recipe_that_nobody_edited_can_be_put_in_a_plan(
    api_client: TestClient,
    unique_user_fn_scoped: TestUser,
    healthlabs_provision: Callable,
    healthlabs_set_capabilities: Callable,
    healthlabs_plan_payload: Callable,
) -> None:
    imported = api_client.post(
        api_routes.groups_migrations,
        data={"migration_type": SupportedMigrations.recipekeeper.value},
        files={"archive": test_data.migrations_recipekeeper.read_bytes()},
        headers=unique_user_fn_scoped.token,
    )
    assert imported.status_code == 200
    session = unique_user_fn_scoped.repos.session
    mine = RecipeModel.user_id == unique_user_fn_scoped.user_id
    recipe_ids = [str(recipe_id) for recipe_id in session.scalars(sa.select(RecipeModel.id).where(mine))]
    assert recipe_ids
    # The library was shared in the database: the scope of a recipe cannot be edited.
    session.execute(sa.update(RecipeModel).where(mine).values(healthlabs_scope="catalogue"))
    session.commit()

    subject, subject_headers = healthlabs_provision()
    healthlabs_set_capabilities(
        subject["userId"], HealthLabsCapability.PLANS_READ_OWN, HealthLabsCapability.CATALOGUE_READ
    )
    editor, editor_headers = healthlabs_provision()
    healthlabs_set_capabilities(
        editor["userId"], HealthLabsCapability.PLANS_WRITE_ALL, HealthLabsCapability.CATALOGUE_READ
    )
    for recipe_id in recipe_ids:
        shared = api_client.get(f"/api/healthlabs/v1/recipes/{recipe_id}", headers=subject_headers)
        assert shared.status_code == 200, shared.text
        assert shared.json()["revisionNumber"] == 1
        current = api_client.get("/api/healthlabs/v1/plans/current", headers=subject_headers)
        published = api_client.post(
            f"/api/healthlabs/v1/subjects/{subject['externalSubjectId']}/plan-publications",
            json=healthlabs_plan_payload(
                recipe_id=recipe_id,
                recipe_revision_id=shared.json()["revisionId"],
                expected_publication_id=current.json() and current.json()["id"],
            ),
            headers={
                **editor_headers,
                "Idempotency-Key": f"publish-{uuid4()}",
                "X-HealthLabs-Access-Reason": "Nutrition care plan",
            },
        )
        assert published.status_code == 201, published.text
        saved = api_client.get("/api/healthlabs/v1/plans/current", headers=subject_headers).json()
        assert [entry["recipeId"] for entry in saved["entries"]] == [recipe_id]
